"""H3 USDU Joint Refine: the timeline's second upscale mode.

The normal refine (H3 Context Windowing -> sampler -> H3 Joint VAE Decode and
Save) resamples the WHOLE joint latent as one piece under per-clip
conditioning. This node is the other method: it refines the timeline in
TEMPORAL WINDOWS in pixel space, through the vendored Ultimate SD Upscale
tile engine (see obvpm_usdu/), each window under the conditioning of the clip
that owns it -- so every window anchors on the prompt and references its own
stretch was generated with, while the temporal windows keep the motion
continuous.

THE ROUTE.

    base joint AV latent (H3 Join Latents)          <- 24 fps, base resolution
      + layout (steps, owners, keep_frames)
      + per-clip .cond files (condload.load_for_clip)
    for each temporal window [s, e):
        decode only the frames this window adds (5-step run-in + lookahead,
          the exact rule H3 Joint VAE Decode and Save uses)
        upscale them to the target (RTX Video Super Resolution by default;
          Lanczos below 1x; nothing at 1x)
        batch = [previous window's already-refined overlap frames] + [new]
        sample that batch tile-by-tile with the owner clip's guider
          (Ultimate SD Upscale, No Upscale + Guider, H3 tile V2V: audio
           locked, frames padded to the 17k+5 ladder, tiles feathered back)
        stream [blended overlap + new] to the encoder, holding the tail for
          the next window's overlap
    -> one MP4 + .mctx sidecar + .cond

WHY WINDOWS OVERLAP (motion context). A window's first frames are the
PREVIOUS window's refined pixels, not the raw upscale: the tile engine sees
real motion leading into the window and continues it, and the overlap is
crossfaded in pixels on the way out, so the seam is a ramp rather than a
step. `overlap_seconds` is that context+blend length; `window_seconds` is the
window. Both are RESOLUTION-FREE, exactly like H3 Context Windowing's knobs:
`clip_shaped` snaps the window to H3's 5j+2 step grid, so the frame count is
always a valid clip length (17k+5) and the tile engine never has to pad with
an empty template.

VRAM IS BOUNDED TO ONE TILE. The tile engine samples one tile at a time; this
node holds one window's frames, not the timeline's. `_window_activation_mb`
(the pack's measured formula, 122 KB/token) is logged for the configured
window/tile before sampling starts, with the free VRAM, so a 16 GB card is
tuned by the same two numbers as the normal refine: `window_seconds` and
`tile_width`/`tile_height`. Lower `window_seconds` first.

WHAT IS SAVED BESIDE THE MP4. The delivered pixels were never a latent, so
the sidecar stores the SOURCE (base-resolution) joint latent with its own
width/height -- self-consistent for a later joint refine -- and records the
delivered resolution in `user_meta`. The `.cond` is the joint conditioning,
written when it is wired, exactly like H3 Joint VAE Decode and Save.
"""

import json
import logging
import os
import time

import folder_paths

from . import avpack
from . import condload
from . import frames as fr
from . import mctx
from . import nodes_joint
from . import nodes_render
from . import nodes_save
from . import rtx_vsr
from . import usdu_tile
from . import wiretypes as wt

_LOG = logging.getLogger("obvpm.h3")

# the decoder's own chunk and lookahead, in latent steps (see nodes_render)
CHUNK = nodes_render.CHUNK
LOOKAHEAD = nodes_render.LOOKAHEAD

# H3 patchifies 1x2x2 latent cells into one token; the activation estimate
# wants the video channels back in their own dim (24 for MiniMax H3).
_H3_CHANNELS = 24


def _free_vram_mb():
    """Free VRAM on the device ComfyUI samples on, in MB, or None."""
    try:
        import comfy.model_management
        return comfy.model_management.get_free_memory() / (1024.0 * 1024.0)
    except Exception:  # pragma: no cover - headless/probe runs
        return None


def _available_ram_mb():
    """System RAM available to allocate, in MB, or None when unknowable."""
    try:
        import psutil
        return psutil.virtual_memory().available / (1024.0 * 1024.0)
    except Exception:
        pass
    try:  # Windows fallback when psutil is absent
        import ctypes

        class _MemStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemStatus()
        status.dwLength = ctypes.sizeof(_MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.ullAvailPhys / (1024.0 * 1024.0)
    except Exception:
        pass
    return None


def _window_ram_mb(frames, base_w, base_h, target_w, target_h):
    """System RAM one window needs end-to-end, in MB (measured-shape model).

    Peak while a window is in flight: the decoded base frames, the upscaled
    frames, the window batch handed to the tile engine, the engine's PIL copy
    of that batch, and the engine's returned batch. Float32 is 12 bytes a
    pixel; the engine's PIL batch is 3. The batch copies dominate, which is
    why `upscale_by` and `window_seconds` are the two knobs that fix it.
    """
    mib = 1024.0 * 1024.0
    base_px = (base_w * base_h) / mib
    target_px = (target_w * target_h) / mib
    return frames * (12.0 * base_px + 12.0 * target_px * 3.0
                     + 3.0 * target_px)


def _release_models(reason):
    """Unload cached models so their RAM is available to this pass.

    ComfyUI reloads whatever is actually needed on demand (the tile engine's
    sampler and the VAEs), so this only evicts things that are merely cached
    -- typically the text encoder a generation branch left behind. That is
    what makes a 2x pass fit on a box that is otherwise full.
    """
    try:
        import comfy.model_management as mm
        mm.unload_all_models()
        mm.soft_empty_cache(force=True)
        _LOG.info("obvpm.h3 USDU: released cached models before the pass (%s)",
                  reason)
        return True
    except Exception:
        _LOG.debug("obvpm.h3 USDU: could not release models", exc_info=True)
        return False


# Models that (re)load DURING the pass, counted by the RAM guard because they
# arrive AFTER the free-RAM reading: the H3 video VAE (~2677 MB), the audio
# VAE (~576 MB) and slack for the sampler's working set. frame buffers alone
# under-report the need badly enough to turn "tight" into an allocator fault.
_PASS_MODEL_MB = 3600.0


def _activation_mb(tile_width, tile_height, frames):
    """Estimated activation VRAM of ONE tile of a window, in MB."""
    latents = fr.frames_to_latents(fr.snap_frames_up(max(usdu_tile.MIN_FRAMES,
                                                        int(frames))))
    shape = [1, _H3_CHANNELS, max(1, int(latents)),
             max(1, int(tile_height) // 16), max(1, int(tile_width) // 16)]
    return nodes_joint._window_activation_mb(shape)


def _decode_span(vae, video, step_start, step_end):
    """Decode frames for latent steps [step_start, step_end), exactly.

    The same rule as nodes_render.decode_windows: start on a 5-step chunk
    boundary with one chunk of run-in and the decoder's lookahead after, then
    drop the run-in frames. That reproduces the whole-latent decode bit for
    bit without decoding the frames before the span.
    """
    total = int(video.shape[2])
    s = max(0, min(int(step_start), total))
    e = max(0, min(int(step_end), total))
    if e <= s:
        raise ValueError("H3 USDU Joint Refine: empty decode span %d..%d"
                         % (s, e))
    s0 = (s // CHUNK) * CHUNK
    e1 = min(total, max(e + LOOKAHEAD, s0 + CHUNK))
    part = vae.decode(video[:, :, s0:e1])
    # [B, F, H, W, 3] from a video VAE; core's own decode node flattens the
    # batch the same way
    part = part.reshape(-1, *part.shape[-3:])
    skip = fr.frame_at_latent(s) - fr.frame_at_latent(s0)
    want = fr.frame_at_latent(e) - fr.frame_at_latent(s)
    block = part[skip:skip + want]
    if int(block.shape[0]) != want:
        raise RuntimeError(
            "H3 USDU Joint Refine: decoding steps %d..%d gave %d frames, "
            "expected %d -- that is not an H3 video VAE, or the latent grid "
            "moved." % (s0, e1, int(part.shape[0]), skip + want))
    return block


def _upscale_frames(block, factor, target_w, target_h, quality):
    """Upscale one window's new frames to the target resolution."""
    if abs(factor - 1.0) < 1e-9:
        return block
    if factor > 1.0:
        return rtx_vsr.upscale(block, target_w, target_h, quality)
    import comfy.utils
    moved = block.movedim(-1, 1).float()
    out = comfy.utils.common_upscale(moved, int(target_w), int(target_h),
                                     "lanczos", "disabled")
    return out.movedim(1, -1)


def _owner_cond(table, owner):
    """The CONDITIONING of the clip that owns a window.

    Built from the clip's saved `.cond` (spliced tables included, via
    build_table). Only the first entry is used, matching what the joint
    refine's window handler samples a window under. Keyframes are dropped:
    they are anchors in the SOURCE clip's frame/resolution, and this pass
    re-encodes each window as a fresh tile-video latent at the target
    resolution, where those anchors no longer apply.
    """
    conds = table.get("conds") or []
    if not conds:
        raise ValueError("H3 USDU Joint Refine: the timeline has no clip "
                         "conditioning rows; is the layout from H3 Join "
                         "Latents?")
    if owner is None or int(owner) < 0 or int(owner) >= len(conds):
        raise ValueError("H3 USDU Joint Refine: the window schedule named "
                         "owner %r, which has no conditioning row (the layout "
                         "describes %d)." % (owner, len(conds)))
    rows = conds[int(owner)]
    if not rows or rows[0] is None:
        raise ValueError("H3 USDU Joint Refine: clip %r has an empty "
                         "conditioning" % (table.get("clips") or ["?"])[int(owner)])
    if len(rows) > 1:
        _LOG.info("obvpm.h3 USDU: clip %r has %d conditioning entries; the "
                  "window samples under the first, like the joint refine",
                  (table.get("clips") or ["?"])[int(owner)], len(rows))
    cross, extras = rows[0]
    extras = dict(extras or {})
    if extras.pop("minimax_keyframes", None) is not None:
        _LOG.info("obvpm.h3 USDU: dropping the source-resolution keyframes of "
                  "clip %r -- this pass re-encodes each window at the target "
                  "resolution", (table.get("clips") or ["?"])[int(owner)])
    return [[cross, extras]]


def _guider(model, conditioning):
    """A BasicGuider carrying one window's conditioning (H3 is cfg-1)."""
    from comfy_extras.nodes_custom_sampler import Guider_Basic
    guider = Guider_Basic(model)
    guider.set_conds(conditioning)
    return guider


class H3USDUJointRefine:
    """USDU refine of the timeline: temporal windows, tile V2V, per-clip conds."""

    CATEGORY = "obvpm/h3"
    FUNCTION = "render"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("path",)
    DESCRIPTION = (
        "The timeline's USDU upscale mode: refines the upscaled timeline in "
        "temporal windows through Ultimate SD Upscale (No Upscale + Guider, "
        "H3 tile V2V), each window under the owning clip's own conditioning, "
        "with the previous window's output as motion context and a pixel "
        "crossfade over the overlap. Upscales first with RTX Video Super "
        "Resolution (or Lanczos below 1x). Writes one MP4 plus its sidecar "
        "and .cond, so the result is a take that can go back on a timeline."
    )
    OUTPUT_TOOLTIPS = ("Path of the written MP4; the sidecar and .cond sit "
                       "next to it.",)

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "latent": ("LATENT", {
                    "tooltip": "The joint AV latent from H3 Join Latents -- "
                               "the TIMELINE's own resolution (NOT the "
                               "upscaled one: this node does the upscale "
                               "itself). Its audio is carried through."}),
                "layout": (wt.JOINT, {
                    "tooltip": "H3 Join Latents' layout output: where each "
                               "clip sits, who owns each window, and a "
                               "looping cut's keep range. It is also the "
                               "source of each window's conditioning."}),
                "model": ("MODEL", {
                    "tooltip": "The H3 model for the tile pass. Use the "
                               "OPTIMIZED model with MiniMax H3 Sigma Shift "
                               "and WITHOUT H3 Context Windowing -- that patch "
                               "is for the joint latent refine and would "
                               "misapply here."}),
                "vae": ("VAE", {"tooltip": "The H3 video VAE (decodes the "
                                            "joint latent and encodes tiles)."}),
                "audio_vae": ("VAE", {"tooltip": "The H3 audio VAE."}),
                "sampler": ("SAMPLER", {
                    "tooltip": "From KSamplerSelect. The tile pass runs this "
                               "sampler on every tile."}),
                "sigmas": ("SIGMAS", {
                    "tooltip": "From BasicScheduler. Its denoise is the "
                               "refine strength; 8 steps at ~0.2-0.3 is the "
                               "working range on the upscaled prior."}),
                "seed": ("INT", {"default": 0, "min": 0,
                                 "max": 0xffffffffffffffff,
                                 "tooltip": "Noise seed for the tile pass; the "
                                            "same seed is used for every "
                                            "window."}),
                "upscale_by": ("FLOAT", {
                    "default": 2.0, "min": 0.25, "max": 4.0, "step": 0.05,
                    "tooltip": "Target = timeline resolution x this. Above 1 "
                               "the new frames go through RTX Video Super "
                               "Resolution first. 1 = no upscale (pure USDU "
                               "refine at the timeline's own size). Below 1 the "
                               "frames are Lanczos-downscaled first (VSR only "
                               "upscales)."}),
                "quality": (list(rtx_vsr.QUALITIES), {
                    "default": rtx_vsr.DEFAULT_QUALITY,
                    "tooltip": "RTX Video Super Resolution quality level. "
                               "MEDIUM is the working default; raise it when "
                               "the upscale step is the bottleneck."}),
                "window_seconds": ("FLOAT", {
                    "default": 5.0, "min": 0.5, "max": 60.0, "step": 0.25,
                    "tooltip": "Picture a USDU window covers. THE VRAM KNOB, "
                               "like H3 Context Windowing's window: it is "
                               "snapped to H3's 5j+2 step grid (5 s -> 124 "
                               "frames) and caps one tile's activations. "
                               "Lower it first on a 16 GB card."}),
                "overlap_seconds": ("FLOAT", {
                    "default": 1.25, "min": 0.0, "max": 30.0, "step": 0.25,
                    "tooltip": "Motion context: how much of the previous "
                               "window's already-refined frames each window "
                               "starts from. Context frames are pinned (not "
                               "re-diffused), so more is safer, not ghostier. "
                               "0 = each window starts from the raw upscale."}),
                "tile_width": ("INT", {
                    "default": 1280, "min": 64, "max": 4096, "step": 32,
                    "tooltip": "Spatial tile width. Must be a multiple of 32 "
                               "(H3's tile latent). The other VRAM knob."}),
                "tile_height": ("INT", {
                    "default": 736, "min": 64, "max": 4096, "step": 32,
                    "tooltip": "Spatial tile height. Must be a multiple of "
                               "32."}),
                "mask_blur": ("INT", {
                    "default": 16, "min": 0, "max": 64,
                    "tooltip": "Feather radius where a tile is composited "
                               "back into the frame."}),
                "tile_padding": ("INT", {
                    "default": 32, "min": 0, "max": 4096, "step": 8,
                    "tooltip": "Padding around each tile (more context per "
                               "tile, slower)."}),
                "mode_type": (list(usdu_tile.MODE_TYPES), {
                    "default": "Chess",
                    "tooltip": "Tile order: Linear row by row, Chess "
                               "alternating. Chess hides ordering artefacts "
                               "better on patterns."}),
                "seam_fix_mode": (list(usdu_tile.SEAM_FIX_MODES), {
                    "default": "None",
                    "tooltip": "Ultimate SD Upscale's seam-fix pass over tile "
                               "edges. None is the recommended start."}),
                "seam_fix_denoise": ("FLOAT", {
                    "default": 1.0, "min": 0.0, "max": 1.0, "step": 0.01,
                    "tooltip": "Denoise strength of the seam-fix pass."}),
                "seam_fix_mask_blur": ("INT", {
                    "default": 8, "min": 0, "max": 64,
                    "tooltip": "Blur radius for the seam-fix mask."}),
                "seam_fix_width": ("INT", {
                    "default": 64, "min": 0, "max": 4096, "step": 8,
                    "tooltip": "Width of the bands the Band Pass seam fix "
                               "re-samples."}),
                "seam_fix_padding": ("INT", {
                    "default": 16, "min": 0, "max": 4096, "step": 8,
                    "tooltip": "Padding around the seam-fix tiles."}),
                "tile_overlap_mode": (list(usdu_tile.TILE_OVERLAP_MODES), {
                    "default": "Reprocess Overlap",
                    "tooltip": "How tile overlap is handled: Ignore Overlap "
                               "(minimal tiles), Reprocess Overlap (uniform "
                               "tiles, overlap re-diffused), Context Only "
                               "Overlap (uniform tiles, overlap frozen from "
                               "the previous tile)."}),
                "tiled_decode": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Decode tiles with the tiled decoder (saves "
                               "VRAM on very large tiles)."}),
                "batch_size": ("INT", {
                    "default": 1, "min": 1, "max": 8,
                    "tooltip": "Tiles per denoise call. The H3 tile path "
                               "implements the single-tile branch only, so "
                               "this must stay 1; raise tile size instead."}),
                "base_folder": ("STRING", {
                    "default": "",
                    "tooltip": "Output-relative folder to save into (same "
                               "meaning as the Timeline's base_folder). Empty "
                               "= the output root."}),
                "filename_prefix": ("STRING", {
                    "default": "upscale_usdu",
                    "tooltip": "Filename prefix within base_folder; numbering "
                               "is appended automatically."}),
                "crf": ("INT", {
                    "default": 19, "min": 0, "max": 51,
                    "tooltip": "H.264 quality (lower = better, bigger)."}),
                # APPENDED LAST, deliberately: widgets_values is positional,
                # so a widget added in the middle shifts every value after it
                # in any workflow (or restored browser draft) saved before the
                # addition -- a stale draft then feeds e.g. 'Chess' to
                # tile_padding and the prompt fails validation. New widgets go
                # on the end, and older saves pick up their default.
                "crossfade_seconds": ("FLOAT", {
                    "default": 0.25, "min": 0.0, "max": 5.0, "step": 0.05,
                    "tooltip": "How long the two windows' renderings are "
                               "blended at a seam. Keep it SHORT: a long "
                               "blend of two independent renderings reads as "
                               "a double image (the old mouth showing through "
                               "the new one). 0 = a hard cut."}),
                "free_memory_before": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "Unload cached models before the pass so their "
                               "system RAM is available to the window buffers. "
                               "A generation branch leaves the text encoder "
                               "resident; on a 2x pass that is the difference "
                               "between fitting and an allocator OOM. "
                               "ComfyUI reloads what it needs on demand."}),
            },
            "optional": {
                "conditioning": ("CONDITIONING", {
                    "tooltip": "The joint CONDITIONING (H3 Joint Conditioning) "
                               "to store beside the render as .cond, so the "
                               "rendered take can be refined again. Unwired = "
                               "saves normally, cannot be refined further."}),
                "source_audio": ("LATENT", {
                    "tooltip": "Optional: a latent whose AUDIO is rendered "
                               "instead of the input's (same override as H3 "
                               "Joint VAE Decode and Save's source_audio)."}),
            },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    def render(self, latent, layout, model, vae, audio_vae, sampler, sigmas,
               seed, upscale_by=2.0, quality=rtx_vsr.DEFAULT_QUALITY,
               window_seconds=5.0, overlap_seconds=1.25,
               tile_width=1280, tile_height=736, mask_blur=16, tile_padding=32,
               mode_type="Chess", seam_fix_mode="None", seam_fix_denoise=1.0,
               seam_fix_mask_blur=8, seam_fix_width=64, seam_fix_padding=16,
               tile_overlap_mode="Reprocess Overlap", tiled_decode=False,
               batch_size=1, base_folder="", filename_prefix="upscale_usdu",
               crf=19, crossfade_seconds=0.25, free_memory_before=True,
               conditioning=None, source_audio=None,
               prompt=None, extra_pnginfo=None):
        started = time.time()
        video, audio = avpack.unpack_av(latent, name="latent")
        if source_audio is not None:
            src = nodes_render._audio_of(source_audio)
            if src is None or tuple(src.shape) != tuple(audio.shape):
                raise ValueError(
                    "H3 USDU Joint Refine: source_audio's audio latent is %s "
                    "but the input's is %s; wire the latent of THIS timeline."
                    % (None if src is None else tuple(src.shape),
                       tuple(audio.shape)))
            audio = src
            _LOG.info("obvpm.h3 USDU: rendering the source soundtrack, not "
                      "the input's")
        if layout is None:
            raise ValueError(
                "H3 USDU Joint Refine: wire H3 Join Latents' layout output; "
                "the window schedule, the per-window conditioning and a "
                "looping cut's crop all come from it.")
        total_steps = int(video.shape[2])
        if int(layout.get("total_steps", total_steps)) != total_steps:
            raise ValueError(
                "H3 USDU Joint Refine: the latent has %d steps but the joint "
                "layout describes %d. Wire the H3 Join Latents that built "
                "THIS latent." % (total_steps, int(layout["total_steps"])))
        frames_total = fr.pixel_frames(total_steps)
        base_w = int(video.shape[4]) * 16
        base_h = int(video.shape[3]) * 16
        factor = float(upscale_by)
        if not (0.0 < factor <= 8.0):
            raise ValueError("H3 USDU Joint Refine: upscale_by must be between "
                             "0 and 8, got %r" % (upscale_by,))
        target_w, target_h = rtx_vsr.target_size(base_w, base_h, factor)
        if abs(factor - 1.0) < 1e-9:
            target_w, target_h = base_w, base_h

        # A generation branch leaves the text encoder and other models cached
        # in system RAM; this pass's window buffers are big, so hand that RAM
        # back first. ComfyUI lazily reloads the sampler/VAEs it needs.
        if free_memory_before:
            _release_models("free_memory_before")

        table = nodes_joint.build_table(layout, condload.load_for_clip)

        # The same schedule H3 Context Windowing would build over this
        # latent: windows on the 5-step cycle, anchored per clip so the
        # conditioning changes hands only over a held head.
        length_steps = nodes_joint.clip_shaped(
            max(1, fr.steps_for_seconds(window_seconds)))
        overlap_steps = max(0, min(length_steps - 1,
                                   fr.steps_for_seconds(overlap_seconds)))
        windows = nodes_joint.layout_windows(total_steps, length_steps,
                                             overlap_steps, table)
        windows = sorted(((int(s), int(e), owner)
                          for s, e, owner in windows), key=lambda w: w[0])
        if not windows:
            raise ValueError("H3 USDU Joint Refine: the window schedule is "
                             "empty")
        if windows[0][0] != 0 or windows[-1][1] != total_steps:
            raise ValueError(
                "H3 USDU Joint Refine: the window schedule does not cover the "
                "timeline (windows start at step %d and end at step %d of %d)."
                % (windows[0][0], windows[-1][1], total_steps))
        frame_spans = [(fr.frame_at_latent(s), fr.frame_at_latent(e))
                       for s, e, _owner in windows]

        keep = (layout or {}).get("keep_frames")
        lo, hi = (int(keep[0]), int(keep[1])) if keep else (0, frames_total)
        lo = max(0, min(int(lo), frames_total))
        hi = max(lo, min(int(hi), frames_total))
        delivered = hi - lo
        if delivered <= 0:
            raise ValueError("H3 USDU Joint Refine: the kept frame range is "
                             "empty (%d..%d of %d)" % (lo, hi, frames_total))

        # The schedule must tile the timeline exactly once; a gap or an
        # overlap the windows do not agree on would duplicate or drop frames.
        # Each window delivers from its start up to the NEXT window's start
        # (the next one re-samples the rest, blended over the overlap).
        pos = 0
        for idx, (s, e, _owner) in enumerate(windows):
            a, b = frame_spans[idx]
            if a != pos:
                raise ValueError(
                    "H3 USDU Joint Refine: window %d starts at frame %d but "
                    "frame %d is due -- the layout's spans do not tile the "
                    "timeline." % (idx + 1, a, pos))
            emit_end = (min(b, frame_spans[idx + 1][0])
                        if idx + 1 < len(windows) else b)
            if emit_end < a:
                raise ValueError(
                    "H3 USDU Joint Refine: window %d would deliver frames "
                    "%d..%d, which is backwards." % (idx + 1, a, emit_end))
            pos = emit_end
        if pos != frames_total:
            raise ValueError(
                "H3 USDU Joint Refine: the windows deliver %d of %d frames."
                % (pos, frames_total))

        window_frames_max = max(b - a for a, b in frame_spans)
        est_mb = _activation_mb(tile_width, tile_height, window_frames_max)
        free_mb = _free_vram_mb()
        _LOG.info(
            "obvpm.h3 USDU: %d steps (%d frames, %dx%d -> %dx%d, x%.2f via %s), "
            "%d window(s) of <= %d steps (%d frames), overlap %d steps, tiles "
            "%dx%d, ~%.0f MB activations per tile%s",
            total_steps, frames_total, base_w, base_h, target_w, target_h,
            factor, "RTX VSR" if factor > 1.0 else ("Lanczos" if factor < 1.0
                                                    else "no upscale"),
            len(windows), length_steps, fr.frame_at_latent(length_steps),
            overlap_steps, int(tile_width), int(tile_height), est_mb,
            "" if free_mb is None else ", %.0f MB free" % free_mb)
        if free_mb is not None and est_mb > free_mb * 0.9:
            _LOG.warning(
                "obvpm.h3 USDU: one tile is estimated at %.0f MB of "
                "activations but only %.0f MB is free -- this will spill into "
                "system RAM and crawl. Lower window_seconds (currently %.2f) "
                "or tile_width/tile_height first.", est_mb, free_mb,
                float(window_seconds))

        # System-RAM guard. The window buffers (base frames, upscaled frames,
        # the batch handed to the tile engine, its PIL copy and its returned
        # batch) dwarf one tile's activations, and an allocator OOM deep
        # inside the VAE or the engine is useless to debug. Refuse up front
        # with the knob that actually fixes it.
        ram_est_mb = (_window_ram_mb(window_frames_max, base_w, base_h,
                                     target_w, target_h) + _PASS_MODEL_MB)
        ram_free_mb = _available_ram_mb()
        if ram_free_mb is not None:
            _LOG.info(
                "obvpm.h3 USDU: ~%.0f MB system RAM needed per window (frames "
                "+ %.0f MB of models that load during the pass), %.0f MB free",
                ram_est_mb, _PASS_MODEL_MB, ram_free_mb)
            if ram_est_mb > ram_free_mb * 0.85:
                fit_frames = max(usdu_tile.MIN_FRAMES,
                                 int(window_frames_max
                                     * (0.75 * ram_free_mb) / ram_est_mb))
                fit_seconds = max(0.5,
                                  round(fit_frames / fr.FPS / 0.25) * 0.25)
                raise RuntimeError(
                    "H3 USDU Joint Refine: this pass needs about %.0f MB of "
                    "system RAM for its largest window (%d frames at %dx%d, "
                    "including ~%.0f MB of models that load during the pass), "
                    "but only %.0f MB is free. Close other RAM-heavy "
                    "applications (an LLM server counts), set window_seconds "
                    "to about %.2f s (it is %.2f), or lower upscale_by "
                    "(currently %.2f) towards 1.0, then run again. "
                    "free_memory_before is %s."
                    % (ram_est_mb, window_frames_max, target_w, target_h,
                       _PASS_MODEL_MB, ram_free_mb, fit_seconds,
                       float(window_seconds), factor,
                       "on" if free_memory_before
                       else "off -- switch it on to release cached models"))

        full_folder, filename, counter, _subfolder, _ = \
            folder_paths.get_save_image_path(
                nodes_save._save_prefix(base_folder, filename_prefix),
                folder_paths.get_output_directory(), target_w, target_h)
        video_path = os.path.join(full_folder, "%s_%05d.mp4" % (filename, counter))

        sound = nodes_render.decode_audio(audio_vae, audio)
        sr = int(sound["sample_rate"])
        wf = sound["waveform"]
        sound = {"waveform": wf[..., round(lo / fr.FPS * sr):round(hi / fr.FPS * sr)],
                 "sample_rate": sr}

        # A short crossfade is all a seam needs; blending two independently
        # sampled renderings for seconds is what reads as a double mouth.
        blend_frames = max(0, int(round(float(crossfade_seconds) * fr.FPS)))

        def window_audio(a, b):
            """The window's REAL audio, for the tile latent's conditioning.

            H3 conditions picture on the audio latent; the engine's default
            empty template makes the model re-render mouths as if the clip
            were silent, which is what desyncs lips at refine denoise. The
            audio is still locked in the sampler (mask 0) -- it only conditions.
            """
            total = int(audio.shape[-1])
            a0 = max(0, min(fr.audio_total(int(a)), total))
            a1 = max(a0, min(fr.audio_total(int(b)), total))
            return audio[..., a0:a1]

        def blocks():
            """Yield the delivered frames, one window at a time."""
            import torch
            held = None            # previous window's sampled tail
            for idx, (s, e, owner) in enumerate(windows):
                a, b = frame_spans[idx]
                if idx == 0:
                    overlap = 0
                    new_from = s
                else:
                    prev_end = windows[idx - 1][1]
                    overlap = max(0, fr.frame_at_latent(prev_end) - a)
                    new_from = prev_end
                new_frames = _decode_span(vae, video, new_from, e)
                # The encoder and the vendored tile engine both work on CPU
                # IMAGE tensors; moving here also frees the decode slice.
                new_frames = new_frames.detach().float().cpu()
                want = fr.frame_at_latent(e) - fr.frame_at_latent(new_from)
                if int(new_frames.shape[0]) != want:
                    raise RuntimeError(
                        "H3 USDU Joint Refine: window %d decoded %d frames, "
                        "expected %d" % (idx + 1, int(new_frames.shape[0]), want))
                new_up = _upscale_frames(new_frames, factor, target_w,
                                         target_h, quality)
                if new_up is not new_frames:  # factor 1 returns its input
                    del new_frames  # the base frames are dead weight now
                if idx == 0:
                    batch = new_up
                else:
                    if held is None or int(held.shape[0]) != overlap:
                        raise RuntimeError(
                            "H3 USDU Joint Refine: window %d needs %d overlap "
                            "frames but the previous window held %r"
                            % (idx + 1, overlap,
                               None if held is None else int(held.shape[0])))
                    batch = torch.cat([held, new_up], dim=0)
                if int(batch.shape[0]) != b - a:
                    raise RuntimeError(
                        "H3 USDU Joint Refine: window %d built %d frames, "
                        "expected %d" % (idx + 1, int(batch.shape[0]), b - a))

                guider = _guider(model, _owner_cond(table, owner))
                sampled = usdu_tile.refine(
                    batch, guider, sampler, sigmas, vae, seed,
                    mode_type=mode_type, tile_width=tile_width,
                    tile_height=tile_height, mask_blur=mask_blur,
                    tile_padding=tile_padding, seam_fix_mode=seam_fix_mode,
                    seam_fix_denoise=seam_fix_denoise,
                    seam_fix_mask_blur=seam_fix_mask_blur,
                    seam_fix_width=seam_fix_width,
                    seam_fix_padding=seam_fix_padding,
                    tile_overlap_mode=tile_overlap_mode,
                    tiled_decode=tiled_decode, batch_size=batch_size,
                    audio=window_audio(a, b))

                hold = 0
                if idx + 1 < len(windows):
                    next_a = frame_spans[idx + 1][0]
                    emit_end = min(b, next_a)
                    hold = b - emit_end
                else:
                    emit_end = b

                emitted = []
                span = max(0, emit_end - a)
                # The schedule's overlap can be much longer than the requested
                # context (the last window is stretched to the timeline's
                # end), so it is split: context frames are delivered from the
                # window that rendered them first, and only a SHORT crossfade
                # at the seam is blended from both renderings.
                blend = min(blend_frames, overlap, span) if overlap else 0
                keep = min(overlap, span) - blend if overlap else 0
                if keep > 0:
                    emitted.append((a, held[:keep]))
                if blend > 0:
                    t = torch.linspace(0.0, 1.0, steps=blend + 1,
                                       dtype=torch.float32)[1:]
                    weight = t.view(-1, 1, 1, 1)
                    emitted.append((a + keep,
                                    held[keep:keep + blend] * (1.0 - weight)
                                    + sampled[keep:keep + blend] * weight))
                start = a + keep + blend
                if emit_end > start:
                    emitted.append((start, sampled[start - a:emit_end - a]))
                for frame_start, block in emitted:
                    s0 = max(int(frame_start), lo)
                    s1 = min(int(frame_start) + int(block.shape[0]), hi)
                    if s1 > s0:
                        yield block[s0 - int(frame_start):s1 - int(frame_start)]
                held = (sampled[emit_end - a:]
                        if emit_end < b else None)

        blobs = nodes_save._workflow_blobs(prompt, extra_pnginfo)
        nodes_save.encode_mp4_stream(
            video_path, blocks(), delivered, target_h, target_w, sound,
            int(crf), metadata=nodes_save._workflow_tags(blobs))

        self_id = mctx.hash_file(video_path)
        relation, parent_id, join = mctx.summarize_pins([])
        user_meta = {
            "render": "usdu",
            "upscale_by": factor,
            "quality": str(quality),
            "output_width": target_w,
            "output_height": target_h,
            "window_seconds": float(window_seconds),
            "overlap_seconds": float(overlap_seconds),
            "tile": [int(tile_width), int(tile_height)],
        }
        if layout:
            user_meta["source_clips"] = list(layout.get("clips") or [])
            user_meta["source_lines"] = list(layout.get("lines") or [])
        if keep:
            user_meta["loop"] = True
            user_meta["keep_frames"] = [lo, hi]
        meta = {
            "format": mctx.FORMAT,
            "self_id": self_id,
            "parent_id": parent_id,
            "relation": relation,
            "parent_join_frame": str(join),
            # The sidecar's latent is the SOURCE (base-resolution) joint
            # latent, so width/height describe it, not the delivered pixels;
            # the output resolution is in user_meta.
            "width": str(base_w),
            "height": str(base_h),
            "fps": str(fr.FPS),
            "raw_frames": str(frames_total),
            "pinned_head_frames": str(lo),
            "pinned_tail_frames": str(frames_total - hi),
            "delivered_frames": str(hi - lo),
            "parent_grade": mctx.lineage_grade([]),
            "pins": mctx.serialize_pins([]),
            "user_meta": json.dumps(user_meta, ensure_ascii=False),
            "overlap_frames": "0",
            "overlap_tail_frames": "0",
        }
        sidecar = mctx.write_sidecar(mctx.sidecar_path(video_path), video, audio,
                                     meta, blobs=blobs)
        nodes_save._save_conditioning(video_path, conditioning, self_id, True)
        _LOG.info("obvpm.h3 USDU: wrote %s (+ sidecar %s): %d frames, %dx%d, "
                  "%.1f MB in %.1f s%s",
                  video_path, os.path.basename(sidecar), hi - lo, target_w,
                  target_h, os.path.getsize(video_path) / 1e6,
                  time.time() - started,
                  "" if conditioning else " -- no conditioning wired, so this "
                  "take cannot be refined again")
        return (video_path,)
