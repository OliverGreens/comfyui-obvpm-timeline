"""The USDU run mode: emit semantics, the gate, and the window machinery.

Runs against the real modules with ComfyUI on sys.path (folder_paths, torch,
comfy and the vendored engine import for real), but every expensive part --
the VAE, the tile engine, the encoder, the sidecar -- is patched, so the whole
of H3USDUJointRefine's window schedule, frame arithmetic, crossfade and
delivery is exercised on a CPU-only machine with no model.

Run from the pack folder with the Python that runs ComfyUI:
  python -m unittest discover -s tests -v
"""
import contextlib
import importlib
import io
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import torch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMFY = os.path.abspath(os.path.join(ROOT, "..", ".."))
if os.path.isdir(os.path.join(COMFY, "comfy")) and COMFY not in sys.path:
    sys.path.insert(0, COMFY)

pack = types.ModuleType("obvpm_usdu_test")
pack.__path__ = [ROOT]
sys.modules[pack.__name__] = pack
na = importlib.import_module("obvpm_usdu_test.nodes_assemble")
nu = importlib.import_module("obvpm_usdu_test.nodes_usdu")
ng = importlib.import_module("obvpm_usdu_test.nodes_gate")
nj = importlib.import_module("obvpm_usdu_test.nodes_joint")
fr = importlib.import_module("obvpm_usdu_test.frames")
ut = importlib.import_module("obvpm_usdu_test.usdu_tile")
rv = importlib.import_module("obvpm_usdu_test.rtx_vsr")


# ---------------------------------------------------------------------------
# timeline emit: the third run mode's outputs
# ---------------------------------------------------------------------------

class TimelineUsduMode(unittest.TestCase):
    def test_usdu_mode_claims_the_refine_half(self):
        out = na.H3Timeline().emit(usdu=True)
        # upscaling stays true in BOTH refine modes, so the generation gate
        # does not have to learn a third state; usdu says which refine it is
        self.assertIs(out[3], True)
        self.assertIs(out[7], True)
        self.assertIsNone(out[4])          # no chunk audio in a refine run
        self.assertEqual(out[6], "")       # no plan status
        self.assertIs(out[5], True)        # refine runs are root-like

    def test_usdu_wins_a_disagreement(self):
        out = na.H3Timeline().emit(upscaling=True, usdu=True)
        self.assertIs(out[3], True)
        self.assertIs(out[7], True)

    def test_usdu_ignores_the_chunk_plan(self):
        out = na.H3Timeline().emit(usdu=True, chunk_plan=True,
                                   bridge_window="39")
        self.assertIs(out[7], True)
        self.assertEqual(out[6], "")

    def test_plain_run_reports_no_usdu(self):
        out = na.H3Timeline().emit()
        self.assertIs(out[3], False)
        self.assertIs(out[7], False)

    def test_run_mode_is_part_of_the_cache_signature(self):
        a = na.H3Timeline.IS_CHANGED(upscaling=False, usdu=False)
        b = na.H3Timeline.IS_CHANGED(upscaling=True, usdu=False)
        c = na.H3Timeline.IS_CHANGED(upscaling=True, usdu=True)
        self.assertNotEqual(a, b)
        self.assertNotEqual(b, c)


# ---------------------------------------------------------------------------
# the branch gate
# ---------------------------------------------------------------------------

class RefineModeGate(unittest.TestCase):
    def test_run_mode_table(self):
        self.assertEqual(ng.run_mode(False, False), "generate")
        self.assertEqual(ng.run_mode(True, False), "refine")
        self.assertEqual(ng.run_mode(False, True), "usdu")
        self.assertEqual(ng.run_mode(True, True), "usdu")

    def test_closed_gate_is_lazy_and_blocks(self):
        from comfy_execution.graph_utils import ExecutionBlocker
        gate = ng.H3RefineModeGate()
        self.assertEqual(gate.check_lazy_status(False, False, "refine"), [])
        self.assertEqual(gate.check_lazy_status(True, True, "refine"), [])
        out = gate.gate(False, False, "refine")
        self.assertIsInstance(out[0], ExecutionBlocker)

    def test_open_gate_passes_the_value_through(self):
        gate = ng.H3RefineModeGate()
        sentinel = object()
        self.assertEqual(gate.check_lazy_status(True, False, "refine",
                                                value=sentinel), [])
        self.assertIs(gate.gate(True, False, "refine", value=sentinel)[0],
                      sentinel)
        # an open gate with nothing wired asks for it (check_lazy_status
        # raises only when the graph really has no link)
        self.assertEqual(gate.check_lazy_status(True, False, "refine"),
                         ["value"])


# ---------------------------------------------------------------------------
# the window machinery
# ---------------------------------------------------------------------------

def make_latent(total_steps, base_w=64, base_h=64):
    """A fake joint AV latent: tiny spatial dims, real step/audio counts."""
    video = torch.zeros(1, 24, total_steps, base_h // 16, base_w // 16)
    ticks = fr.audio_total(fr.pixel_frames(total_steps))
    audio = torch.arange(ticks, dtype=torch.float32).view(1, 1, 1, -1)
    audio = audio.expand(1, 32, 2, ticks).clone()
    return {"samples": (video, audio)}, video, audio


def make_layout(total_steps, keep=None):
    total_frames = fr.pixel_frames(total_steps)
    layout = {
        "clips": ["A.mp4", "B.mp4"],
        "lines": ["A.mp4", "B.mp4"],
        "steps": [[0, total_steps // 2], [total_steps // 2, total_steps // 2]],
        "spans": [[0, total_steps // 2], [total_steps // 2, total_steps // 2]],
        "starts": [0, total_frames // 2],
        "total_steps": total_steps,
        "total_frames": total_frames,
        "total_ticks": fr.audio_total(total_frames),
        "owner_steps": ([0] * (total_steps // 2) + [1] * (total_steps // 2)),
    }
    if keep is not None:
        layout["keep_frames"] = list(keep)
    return layout


def fake_table(layout, load):
    """The per-clip conditioning rows build_table would return."""
    cross = [torch.full((1, 1, 1), float(i))
             for i in range(len(layout["clips"]))]
    return {
        "clips": list(layout["clips"]),
        "spans": [list(s) for s in layout["spans"]],
        "conds": [[[cross[i], {"minimax_refs": [], "minimax_keyframes":
                               [{"idx": i}]}]] for i in range(len(cross))],
        "owners": list(layout["owner_steps"]),
        "wrap_tie": None,
    }


def frames_of(start, count):
    """Stand-in decoder output: channel 0 carries the absolute frame index."""
    t = torch.arange(start, start + count, dtype=torch.float32)
    base = t.view(count, 1, 1).expand(count, 2, 2)
    return torch.stack([base, torch.zeros_like(base),
                        torch.zeros_like(base)], dim=-1).clone()


class NodeHarness:
    """Run H3USDUJointRefine with every heavy part replaced by a fake."""

    def __init__(self, total_steps=90, keep=None, upscale_by=1.0,
                 quality="MEDIUM", window_seconds=5.0, overlap_seconds=1.25,
                 crossfade_seconds=0.25, free_memory_before=True):
        self.latent, self.video, self.audio = make_latent(total_steps)
        self.layout = make_layout(total_steps, keep=keep)
        self.upscale_by = upscale_by
        self.quality = quality
        self.window_seconds = window_seconds
        self.overlap_seconds = overlap_seconds
        self.crossfade_seconds = crossfade_seconds
        self.free_memory_before = free_memory_before
        self.blocks = []
        self.refine_calls = []
        self.upscale_calls = []
        self.sidecar = None
        self.saved = []
        self.encoded = None
        self.path = None

    # -- fakes ---------------------------------------------------------
    def _fake_decode(self, vae, video, step_start, step_end):
        return frames_of(fr.frame_at_latent(step_start),
                         fr.frame_at_latent(step_end)
                         - fr.frame_at_latent(step_start))

    def _fake_guider(self, model, conditioning):
        cross = float(conditioning[0][0].reshape(-1)[0])
        return ("g", cross)

    def _fake_refine(self, batch, guider, sampler, sigmas, vae, seed, **kw):
        self.refine_calls.append({"frames": int(batch.shape[0]),
                                  "guider": guider, "params": kw})
        # Channel 0 keeps the frame identity (the "content"); channel 1 is
        # stamped with this window's index, so a blended overlap shows two
        # windows' stamps mixed while the frame index stays exact.
        k = len(self.refine_calls) - 1
        out = batch.clone()
        out[..., 1] = float(k)
        return out

    def _fake_upscale(self, frames, width, height, quality):
        self.upscale_calls.append((int(frames.shape[0]), int(width),
                                   int(height), quality))
        return frames

    def _fake_audio(self, audio_vae, audio):
        return {"waveform": torch.arange(4800, dtype=torch.float32)
                .view(1, 1, -1), "sample_rate": 24000}

    def _fake_encode(self, path, blocks, frames, height, width, audio, crf,
                     metadata=None):
        for block in blocks:
            self.blocks.append(block)
        self.encoded = {"frames": int(frames), "height": int(height),
                        "width": int(width), "crf": int(crf)}
        with open(path, "wb") as f:      # a file to hash / size
            f.write(b"mp4")
        return path

    def _record_sidecar(self, path, video, audio, meta, blobs=None):
        self.sidecar = (path, dict(meta))
        return path

    # -- run -----------------------------------------------------------
    def run(self):
        tmp = tempfile.mkdtemp(prefix="usdu-test-")
        node = nu.H3USDUJointRefine()
        patches = [
            patch.object(nu.nodes_joint, "build_table", side_effect=fake_table),
            patch.object(nu, "_decode_span", side_effect=self._fake_decode),
            patch.object(nu, "_guider", side_effect=self._fake_guider),
            patch.object(nu.usdu_tile, "refine", side_effect=self._fake_refine),
            patch.object(nu.rtx_vsr, "upscale", side_effect=self._fake_upscale),
            patch.object(nu.nodes_render, "decode_audio",
                         side_effect=self._fake_audio),
            patch.object(nu.nodes_save, "encode_mp4_stream",
                         side_effect=self._fake_encode),
            patch.object(nu.nodes_save, "_workflow_blobs", return_value={}),
            patch.object(nu.nodes_save, "_workflow_tags", return_value={}),
            patch.object(nu.nodes_save, "_save_conditioning",
                         side_effect=lambda *a, **k: self.saved.append(a)),
            patch.object(nu.mctx, "hash_file", return_value="deadbeef"),
            patch.object(nu.mctx, "summarize_pins", return_value=("", "", 0)),
            patch.object(nu.mctx, "lineage_grade", return_value=""),
            patch.object(nu.mctx, "serialize_pins", return_value="[]"),
            patch.object(nu.mctx, "write_sidecar", side_effect=self._record_sidecar),
            patch.object(nu.folder_paths, "get_output_directory",
                         return_value=tmp),
            patch.object(nu.folder_paths, "get_save_image_path",
                         return_value=(tmp, "upscale_usdu", 1, "", "")),
            patch.object(nu, "_free_vram_mb", return_value=16000.0),
        ]
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            self.path = node.render(
                self.latent, self.layout, model="model", vae="vae",
                audio_vae="audio_vae", sampler="sampler", sigmas="sigmas",
                seed=7, upscale_by=self.upscale_by, quality=self.quality,
                window_seconds=self.window_seconds,
                overlap_seconds=self.overlap_seconds,
                crossfade_seconds=self.crossfade_seconds,
                free_memory_before=self.free_memory_before,
                tile_width=1280, tile_height=736)
        return self

    def delivered(self):
        return torch.cat(self.blocks, dim=0) if self.blocks else torch.zeros(0)


class WindowedRefine(unittest.TestCase):
    def test_frames_are_delivered_once_in_order(self):
        h = NodeHarness().run()
        frames = h.delivered()
        total = fr.pixel_frames(h.layout["total_steps"])
        self.assertEqual(int(frames.shape[0]), total)
        # integer part = absolute frame index, in order, exactly once (the
        # blend is float32, so an all-integer frame can land a hair off)
        values = frames[:, 0, 0, 0]
        self.assertLess(float((values - torch.round(values)).abs().max()), 1e-3)
        indices = torch.round(values).to(torch.int64).tolist()
        self.assertEqual(indices, list(range(total)))
        # the windows are the schedule's, not one pass over everything
        self.assertGreaterEqual(len(h.refine_calls), 2)
        # windows overlap, so the sampled frame count exceeds what is kept
        self.assertGreater(sum(c["frames"] for c in h.refine_calls), total)

    def test_each_window_samples_under_its_owner_clip(self):
        h = NodeHarness().run()
        guiders = [call["guider"] for call in h.refine_calls]
        self.assertTrue(all(g[0] == "g" for g in guiders))
        # two clips, so at least one window ran under each conditioning
        self.assertEqual(sorted(set(g[1] for g in guiders)), [0.0, 1.0])
        # keyframes are dropped, refs kept
        table = fake_table(h.layout, None)
        cond = nu._owner_cond(table, 0)
        self.assertIn("minimax_refs", cond[0][1])
        self.assertNotIn("minimax_keyframes", cond[0][1])

    def test_overlap_is_blended_not_cut(self):
        h = NodeHarness().run()
        stamps = h.delivered()[:, 0, 0, 1]
        frac = stamps - torch.floor(stamps)
        # some frames are genuinely fractional: they sit in an overlap and
        # were mixed from two windows' renderings
        self.assertGreater(int((frac > 0.01).sum()), 0)
        # ...and the stamp moves at most one window per frame (no seam
        # jumps past a whole window)
        diffs = (stamps[1:] - stamps[:-1]).abs()
        self.assertLess(float(diffs.max()), 1.01)

    def test_looping_cut_keeps_its_crop(self):
        h = NodeHarness(total_steps=90, keep=(10, 300)).run()
        frames = h.delivered()
        self.assertEqual(int(frames.shape[0]), 290)
        self.assertEqual(int(torch.floor(frames[0, 0, 0, 0])), 10)
        self.assertEqual(int(torch.floor(frames[-1, 0, 0, 0])), 299)
        self.assertEqual(h.encoded["frames"], 290)

    def test_rtx_vsr_runs_once_per_new_frame(self):
        h = NodeHarness(upscale_by=2.0, quality="MEDIUM").run()
        total = fr.pixel_frames(h.layout["total_steps"])
        # overlap frames come from the previous window and are never
        # re-upscaled, so VSR sees exactly the timeline's frames once
        self.assertEqual(sum(c[0] for c in h.upscale_calls), total)
        _, width, height, quality = h.upscale_calls[0]
        self.assertEqual((width, height), (128, 128))   # 64 px base, 2x
        self.assertEqual(quality, "MEDIUM")

    def test_sidecar_keeps_the_source_latent_geometry(self):
        h = NodeHarness().run()
        meta = h.sidecar[1]
        self.assertEqual(meta["width"], "64")     # latent geometry
        self.assertEqual(meta["height"], "64")
        self.assertIn("\"render\": \"usdu\"", meta["user_meta"])
        self.assertIn("\"output_width\": 64", meta["user_meta"])
        self.assertEqual(len(h.saved), 1)         # .cond write attempted
        self.assertTrue(h.path[0].endswith(".mp4"))

    def test_decode_span_slices_from_a_chunk_boundary(self):
        class FakeVAE:
            calls = []

            def decode(self, video):
                steps = int(video.shape[2])
                FakeVAE.calls.append(steps)
                return frames_of(0, fr.frame_at_latent(steps)).unsqueeze(0)

        # s=7 is not a chunk boundary: the decode starts at 5 and drops the
        # run-in frames, then takes exactly frame_at_latent(7)..(10)
        block = nu._decode_span(FakeVAE(), torch.zeros(1, 24, 40, 2, 2), 7, 10)
        self.assertEqual(int(block.shape[0]),
                         fr.frame_at_latent(10) - fr.frame_at_latent(7))
        self.assertEqual(FakeVAE.calls[0],
                         min(40, max(10 + 2, 5 + 5)) - 5)
        self.assertEqual(float(block[0, 0, 0, 0]),
                         float(fr.frame_at_latent(7) - fr.frame_at_latent(5)))

    def test_each_window_is_given_its_real_audio_slice(self):
        # The tile pass conditions on the audio latent; an empty template
        # makes the model re-render mouths as if the clip were silent, which
        # is what desyncs lips. Each window must get ITS slice of the
        # timeline audio, aligned to the window's frames.
        h = NodeHarness().run()
        table = fake_table(h.layout, None)
        length = nj.clip_shaped(max(1, fr.steps_for_seconds(h.window_seconds)))
        overlap = max(0, min(length - 1, fr.steps_for_seconds(h.overlap_seconds)))
        windows = sorted(nj.layout_windows(h.layout["total_steps"], length,
                                           overlap, table), key=lambda w: w[0])
        self.assertEqual(len(windows), len(h.refine_calls))
        for (s, e, _owner), call in zip(windows, h.refine_calls):
            a, b = fr.frame_at_latent(s), fr.frame_at_latent(e)
            got = call["params"].get("audio")
            self.assertIsNotNone(got, "window got no audio (empty template)")
            want = h.audio[..., fr.audio_total(a):fr.audio_total(b)]
            self.assertEqual(tuple(got.shape), tuple(want.shape))
            torch.testing.assert_close(got, want)

    def test_crossfade_is_capped_to_crossfade_seconds(self):
        h = NodeHarness(crossfade_seconds=0.25).run()
        stamps = h.delivered()[:, 0, 0, 1]
        frac = stamps - torch.floor(stamps)
        blend_cap = int(round(0.25 * fr.FPS))
        blended = int((frac > 0.01).sum())
        self.assertGreater(blended, 0)
        self.assertLessEqual(blended, blend_cap * (len(h.refine_calls) - 1))

    def test_zero_crossfade_is_a_hard_cut(self):
        h = NodeHarness(crossfade_seconds=0.0).run()
        stamps = h.delivered()[:, 0, 0, 1]
        frac = stamps - torch.floor(stamps)
        self.assertEqual(int((frac > 0.01).sum()), 0)
        indices = torch.round(h.delivered()[:, 0, 0, 0]).to(torch.int64).tolist()
        self.assertEqual(indices, list(range(len(indices))))

    def test_activation_estimate_scales_with_the_tile(self):
        small = nu._activation_mb(320, 320, 56)
        big = nu._activation_mb(1280, 736, 124)
        self.assertGreater(big, small)
        self.assertGreater(small, 0.0)

    def test_owner_cond_refuses_a_bad_owner(self):
        table = fake_table(make_layout(40), None)
        with self.assertRaisesRegex(ValueError, "owner"):
            nu._owner_cond(table, 9)


# ---------------------------------------------------------------------------
# tile-engine validation
# ---------------------------------------------------------------------------

class TileEngineContract(unittest.TestCase):
    def test_too_few_frames_is_refused_by_name(self):
        with self.assertRaisesRegex(ValueError, "at least 5"):
            ut.validate(torch.zeros(4, 64, 64, 3), 64, 64, 1)

    def test_tile_sizes_must_be_multiples_of_32(self):
        with self.assertRaisesRegex(ValueError, "multiple of 32"):
            ut.validate(torch.zeros(8, 64, 64, 3), 100, 64, 1)
        with self.assertRaisesRegex(ValueError, "multiple of 32"):
            ut.validate(torch.zeros(8, 64, 64, 3), 64, 68, 1)

    def test_h3_path_refuses_batched_tiles(self):
        with self.assertRaisesRegex(ValueError, "batch_size must be 1"):
            ut.validate(torch.zeros(8, 64, 64, 3), 64, 64, 2)


# ---------------------------------------------------------------------------
# RTX VSR: the loud missing-dependency path
# ---------------------------------------------------------------------------

class RtxVsrDependency(unittest.TestCase):
    def test_missing_nvidia_vfx_prints_install_instructions(self):
        def boom(name):
            raise ImportError("No module named 'nvvfx'")

        err = io.StringIO()
        with patch.object(rv.importlib, "import_module", side_effect=boom), \
             contextlib.redirect_stderr(err):
            with self.assertRaisesRegex(RuntimeError, "nvidia-vfx"):
                rv.upscale(torch.zeros(2, 64, 64, 3), 128, 128)
        text = err.getvalue()
        self.assertIn("pip install nvidia-vfx", text)
        self.assertIn("python_embeded", text)
        self.assertIn("upscale_by to 1.0", text)

    def test_startup_warning_fires_once_when_missing(self):
        with patch.object(rv, "available", return_value=False), \
             patch.object(rv, "_WARNED", False):
            with self.assertLogs("obvpm.h3", level="WARNING") as logs:
                rv.startup_warning()
                rv.startup_warning()
        self.assertEqual(len([r for r in logs.output if "nvidia-vfx" in r]), 1)

    def test_target_size_rounds_to_the_vsr_grid(self):
        self.assertEqual(rv.target_size(1344, 768, 2.0), (2688, 1536))
        self.assertEqual(rv.target_size(100, 100, 2.0), (200, 200))
        self.assertEqual(rv.target_size(1344, 768, 1.0), (1344, 768))

    def test_unknown_quality_falls_back_to_medium(self):
        class FakeEngine:
            class effects:
                class QualityLevel:
                    LOW = 1
                    MEDIUM = 2
                    HIGH = 3
                    ULTRA = 4
        self.assertEqual(rv._quality(FakeEngine, "nope"), 2)


# ---------------------------------------------------------------------------
# the vendored engine's shim modules: one object, one shared state
# ---------------------------------------------------------------------------

class VendoredEngineShims(unittest.TestCase):
    def test_the_a1111_script_sees_the_same_shim_modules(self):
        # Importing the engine executes the vendored A1111 script, whose
        # imports cannot be relative and so name the shims
        # `obvpm_usdu.modules...`. That alias must point at the SAME modules
        # the node uses: otherwise the script reads a second `shared` whose
        # sd_upscalers is [None], and USDUpscaler.upscale dies with
        # "'NoneType' object has no attribute 'name'".
        importlib.import_module("obvpm_usdu_test.obvpm_usdu.usdu_nodes")
        real = importlib.import_module("obvpm_usdu_test.obvpm_usdu.modules.shared")
        self.assertIs(sys.modules.get("obvpm_usdu.modules.shared"), real)
        self.assertIs(sys.modules.get("obvpm_usdu.modules"),
                      importlib.import_module("obvpm_usdu_test.obvpm_usdu.modules"))
        real.sd_upscalers[0] = "sentinel"
        script = next((v for k, v in list(sys.modules.items())
                       if "ultimate-upscale" in k), None)
        self.assertIsNotNone(script, "the vendored A1111 script did not load")
        self.assertIs(getattr(script, "shared", None), real)
        self.assertEqual(script.shared.sd_upscalers, ["sentinel"])


class RamGuard(unittest.TestCase):
    def test_low_system_ram_is_refused_before_any_work(self):
        # An allocator OOM deep inside the VAE/engine says nothing useful;
        # the node must refuse up front and name the knob that fixes it.
        with patch.object(nu, "_available_ram_mb", lambda: 1000.0), \
             patch.object(nu, "_window_ram_mb", lambda *a, **k: 9000.0):
            with self.assertRaises(RuntimeError) as cm:
                NodeHarness().run()
        message = str(cm.exception)
        self.assertIn("system RAM", message)
        self.assertIn("window_seconds", message)
        self.assertIn("upscale_by", message)

    def test_ram_guard_counts_models_loaded_during_the_pass(self):
        # 5000 MB of frames against 9000 MB free looks fine until the VAEs
        # that load during the pass are counted; under-reporting that is what
        # turns "tight" into an allocator fault.
        with patch.object(nu, "_available_ram_mb", lambda: 9000.0), \
             patch.object(nu, "_window_ram_mb", lambda *a, **k: 5000.0):
            with self.assertRaises(RuntimeError) as cm:
                NodeHarness().run()
        self.assertIn("models that load during the pass", str(cm.exception))

    def test_free_memory_before_releases_cached_models(self):
        with patch.object(nu, "_release_models") as rel:
            NodeHarness().run()
        rel.assert_called_once()
        with patch.object(nu, "_release_models") as rel:
            NodeHarness(free_memory_before=False).run()
        rel.assert_not_called()

    def test_ram_estimate_scales_with_target_resolution(self):
        small = nu._window_ram_mb(56, 768, 1376, 768, 1376)
        big = nu._window_ram_mb(56, 768, 1376, 1536, 2752)
        self.assertGreater(small, 0)
        self.assertGreater(big, small * 2)

    def test_available_ram_is_positive_or_unknown(self):
        value = nu._available_ram_mb()
        self.assertTrue(value is None or value > 0)


if __name__ == "__main__":
    unittest.main()
