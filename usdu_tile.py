"""The USDU tile engine, driven one temporal window at a time.

``obvpm_usdu`` is the vendored Ultimate-SD-Upscale guider fork (see that
package). This module is the only thing in the pack that touches it: it
resolves the node class lazily, validates what the H3 path needs, and runs
one window's frame batch through the engine. Keeping the call in one place
means the vendored code can be re-synced without touching the node.

WHAT THE ENGINE DOES WITH AN IMAGE BATCH. ``UltimateSDUpscaleNoUpscaleGuider``
treats a batch as frames and (because the guider's model is MiniMax H3) takes
the fork's H3 path: each spatial tile is VAE-encoded into a native nested AV
latent with the audio locked at mask 0, time padded/trimmed onto the 17k+5
frame ladder, sampled through the guider, decoded and feathered back into the
frames. In other words one call = "refine these frames, tiled, spatially
consistent through the tile overlaps, temporally coherent inside the window".

The node supplies the per-window guider built from the owning clip's own
``.cond``, so each window samples under the prompt and references of the clip
that owns it; this module does not decide conditioning.
"""

import logging

_LOG = logging.getLogger("obvpm.h3")

MODE_TYPES = ("Linear", "Chess")
SEAM_FIX_MODES = ("None", "Band Pass", "Half Tile", "Half Tile + Intersections")
TILE_OVERLAP_MODES = ("Ignore Overlap", "Reprocess Overlap", "Context Only Overlap")

# H3's latent grid is 16 px per latent cell and the tile path wants whole
# 32-px tiles: below that the tile latent is not clip-shaped.
TILE_STEP = 32
MIN_FRAMES = 5  # the vendored H3 path refuses fewer than a base clip

_CLASS = None


def node_class():
    """The vendored node class, imported once."""
    global _CLASS
    if _CLASS is None:
        try:
            from .obvpm_usdu.usdu_nodes import NODE_CLASS_MAPPINGS
        except Exception as exc:  # pragma: no cover - a broken install
            raise RuntimeError(
                "H3 USDU Joint Refine: the vendored Ultimate SD Upscale engine "
                "did not import (%s). Reinstall comfyui-obvpm-timeline; this is "
                "pack code, not a missing dependency." % (exc,)
            ) from exc
        _CLASS = NODE_CLASS_MAPPINGS["UltimateSDUpscaleNoUpscaleGuider"]
    return _CLASS


def validate(frames, tile_width, tile_height, batch_size):
    """The H3 tile path's hard requirements, refused by name."""
    if frames is None or getattr(frames, "ndim", 0) != 4:
        raise ValueError("H3 USDU Joint Refine: expected a [T, H, W, 3] frame "
                         "batch, got %r" % (None if frames is None
                                           else tuple(frames.shape),))
    if int(frames.shape[0]) < MIN_FRAMES:
        raise ValueError(
            "H3 USDU Joint Refine: this window has %d frames; the H3 tile path "
            "needs at least %d. Raise window_seconds (or lower it only as far "
            "as %d frames)." % (int(frames.shape[0]), MIN_FRAMES, MIN_FRAMES))
    for name, value in (("tile_width", tile_width), ("tile_height", tile_height)):
        if int(value) % TILE_STEP:
            raise ValueError(
                "H3 USDU Joint Refine: %s=%d is not a multiple of %d, which the "
                "H3 tile latent needs." % (name, int(value), TILE_STEP))
        if int(value) < TILE_STEP:
            raise ValueError("H3 USDU Joint Refine: %s=%d is too small."
                             % (name, int(value)))
    if int(batch_size) != 1:
        raise ValueError(
            "H3 USDU Joint Refine: batch_size must be 1 for the H3 tile path "
            "(the vendored engine only implements the single-tile H3 branch). "
            "Raise tile_width/tile_height to go faster instead.")


def refine(frames, guider, sampler, sigmas, vae, seed, *,
           mode_type="Chess", tile_width=1280, tile_height=736,
           mask_blur=16, tile_padding=32,
           seam_fix_mode="None", seam_fix_denoise=1.0,
           seam_fix_mask_blur=8, seam_fix_width=64, seam_fix_padding=16,
           tile_overlap_mode="Reprocess Overlap", tiled_decode=False,
           batch_size=1, audio=None):
    """Refine one window's frames through the vendored engine.

    ``audio`` is the window's REAL audio latent ([1, 32, 2, ticks]). Passing it
    is what keeps lip sync: H3 conditions picture on the audio latent, and the
    engine's default empty template makes the model re-render mouths as if the
    clip were silent. The tile path still locks the audio (mask 0), so it is
    never re-sampled -- it only conditions.
    """
    validate(frames, tile_width, tile_height, batch_size)
    if mode_type not in MODE_TYPES:
        raise ValueError("H3 USDU Joint Refine: unknown mode_type %r (known: %s)"
                         % (mode_type, ", ".join(MODE_TYPES)))
    if seam_fix_mode not in SEAM_FIX_MODES:
        raise ValueError("H3 USDU Joint Refine: unknown seam_fix_mode %r"
                         % (seam_fix_mode,))
    if tile_overlap_mode not in TILE_OVERLAP_MODES:
        raise ValueError("H3 USDU Joint Refine: unknown tile_overlap_mode %r"
                         % (tile_overlap_mode,))
    node = node_class()
    from .obvpm_usdu.modules import processing as engine
    previous_audio = engine.H3_TILE_AUDIO
    engine.H3_TILE_AUDIO = audio
    try:
        result = node().upscale(
            upscaled_image=frames,
            guider=guider,
            sampler=sampler,
            sigmas=sigmas,
            vae=vae,
            seed=int(seed),
            mode_type=mode_type,
            tile_width=int(tile_width),
            tile_height=int(tile_height),
            mask_blur=int(mask_blur),
            tile_padding=int(tile_padding),
            seam_fix_mode=seam_fix_mode,
            seam_fix_denoise=float(seam_fix_denoise),
            seam_fix_mask_blur=int(seam_fix_mask_blur),
            seam_fix_width=int(seam_fix_width),
            seam_fix_padding=int(seam_fix_padding),
            tile_overlap_mode=tile_overlap_mode,
            tiled_decode=bool(tiled_decode),
            batch_size=int(batch_size),
        )
    finally:
        engine.H3_TILE_AUDIO = previous_audio
    out = result[0]
    if int(out.shape[0]) != int(frames.shape[0]):
        raise RuntimeError(
            "H3 USDU Joint Refine: the tile engine returned %d frames for a "
            "%d-frame window; the H3 path must return the window unchanged."
            % (int(out.shape[0]), int(frames.shape[0])))
    return out
