"""Odd-first chunk planning: geometry, slots, fill detection, next chunk.

Every frame is sampled exactly once: roots are independent first-pass
generations, bridges are single passes pinned by both neighbours, and
when the soundtrack ends inside the last bridge the plan closes on that
even chunk with a one-pin extend instead of generating a final root over
silence. These tests pin the arithmetic that makes all three true --
AV-grid legality, the stride, coverage, the closing rule, and the
timeline-reading that decides what is next.
"""
import importlib
import json
import os
import sys
import types
import unittest
from unittest.mock import patch

import torch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pack = sys.modules.setdefault("obvpm_tl_test", types.ModuleType("obvpm_tl_test"))
pack.__path__ = [ROOT]
cp = importlib.import_module("obvpm_tl_test.chunkplan")
ta = importlib.import_module("obvpm_tl_test.timeline_audio")
fr = importlib.import_module("obvpm_tl_test.frames")
av = importlib.import_module("obvpm_tl_test.avpack")


def track(**changes):
    return {"file": "voice.wav", "start_frame": 0, "source_start": 0,
            "duration": 60.0, "denoise": .5, **changes}


def entry(name, at=0, anchor=None, frames=192):
    header = {"self_id": name, "pinned_head_frames": 0,
              "delivered_frames": frames}
    if anchor is not None:
        header[ta.MARKER] = json.dumps({"id": "track", "raw_start": anchor})
    return dict(clip=name, timeline_start=at, enter=0, header=header)


def whole_plan(g, base=0, without=()):
    """Anchors for every slot of the plan, minus the ones in `without`."""
    return [entry("S%d" % s["index"], anchor=s["raw_start"] + base)
            for s in cp.slots(0, g) if s["index"] not in without]


class Geometry(unittest.TestCase):
    def test_default_eight_second_chunk_over_sixty_seconds_closes_even(self):
        # 60 s, 8 s chunks, 39-frame window: the audio ends at raw 1440,
        # inside the final bridge's head window (the final root slot at
        # 1530 is past the end), so the plan drops that root and closes
        # on the even chunk: 5 roots + 5 bridges = 10 runs.
        g = cp.geometry(1440, 8 * 24, 39)
        self.assertEqual(g["chunk_frames"], 192)
        self.assertEqual(g["bridge_frames"], 192)
        self.assertEqual(g["stride"], 306)          # 2*(192-39)
        self.assertTrue(g["closing"])
        self.assertEqual((g["n_roots"], g["n_bridges"]), (5, 5))
        self.assertEqual(g["n_runs"], 10)           # even: no silent final root
        self.assertEqual(g["end_frames"], 90)       # 3.75 s generation
        self.assertEqual(g["end_raw_start"], 1377)
        self.assertGreaterEqual(g["coverage"], 1440)
        self.assertEqual(g["coverage"], 1467)

    def test_short_audio_is_a_single_root(self):
        for length in (1, 100, 192):
            g = cp.geometry(length, 192, 39)
            self.assertEqual((g["n_roots"], g["n_runs"]), (1, 1), length)
            self.assertFalse(g["closing"], length)

    def test_one_frame_past_the_chunk_closes_on_the_even_chunk(self):
        # 193 frames: root 1 covers 192, the last bridge's head window
        # already covers the remaining frame, so there is nothing for a
        # final root: the plan is root 1 + the closing extend.
        g = cp.geometry(193, 192, 39)
        self.assertTrue(g["closing"])
        self.assertEqual((g["n_roots"], g["n_bridges"]), (1, 1))
        self.assertEqual(g["n_runs"], 2)
        self.assertEqual(g["end_raw_start"], 153)
        self.assertEqual(g["end_frames"], 90)
        self.assertGreaterEqual(g["coverage"], 193)

    def test_chunk_length_snaps_to_the_shared_av_grid(self):
        self.assertEqual(cp.geometry(1440, 100, 39)["chunk_frames"], 90)

    def test_everything_stays_on_the_av_grids(self):
        g = cp.geometry(1440, 192, 39)
        self.assertEqual(g["chunk_frames"] % 17, 5)   # 17k+5 raw ladder
        self.assertEqual(g["stride"] % 51, 0)         # roots stay AV-aligned
        self.assertEqual((g["chunk_frames"] - 39) % 51, 0)  # masked-legal
        self.assertEqual((g["end_frames"] - 39) % 51, 0)
        self.assertGreater(g["end_frames"], g["window"])

    def test_off_grid_bridge_window_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "AV grid"):
            cp.geometry(1440, 192, 22)

    def test_chunk_must_exceed_twice_the_window(self):
        with self.assertRaisesRegex(ValueError, "twice"):
            cp.geometry(1440, 39, 39)

    def test_audio_frames_reads_the_row_duration(self):
        self.assertEqual(cp.audio_frames(track(duration=2.5)), 60)


class Closing(unittest.TestCase):
    """A soundtrack that ends inside the last bridge's head window closes
    the plan on the even chunk: a one-pin extend, no final root."""

    def test_exact_close_uses_the_full_chunk(self):
        # 65.375 s: the audio ends exactly where the last bridge's raw
        # window ends (needed == window), so the closing extend is a
        # normal chunk and coverage is exact.
        g = cp.geometry(1569, 192, 39)
        self.assertTrue(g["closing"])
        self.assertEqual(g["end_frames"], 192)
        self.assertEqual(g["end_raw_start"], 1377)
        self.assertEqual(g["coverage"], 1569)
        self.assertEqual((g["n_roots"], g["n_runs"]), (5, 10))

    def test_one_frame_more_needs_the_final_root(self):
        # 65.4167 s -> needed 40 > 39: the audio ends inside the final
        # root, which is therefore real and shortened, and the plan keeps
        # its odd total.
        g = cp.geometry(1570, 192, 39)
        self.assertFalse(g["closing"])
        self.assertEqual((g["n_roots"], g["n_bridges"], g["n_runs"]),
                         (6, 5, 11))
        self.assertEqual(g["last_root_frames"], 141)
        self.assertGreaterEqual(g["coverage"], 1570)
        self.assertEqual(g["coverage"], 1671)

    def test_closing_extend_is_the_smallest_run_that_covers(self):
        # wanted = C-W+needed = 63 -> the smallest legal masked run above
        # the window is 90; it delivers 51 frames after the window.
        g = cp.geometry(1440, 192, 39)
        self.assertEqual(g["end_frames"], 90)
        self.assertEqual(g["end_frames"] - g["window"], 51)
        # 193 frames: wanted 40 -> still the 90 floor, and it covers the
        # soundtrack.
        g = cp.geometry(193, 192, 39)
        self.assertEqual(g["end_frames"], 90)
        self.assertGreaterEqual(g["end_raw_start"] + g["end_frames"], 193)

    def test_a_single_short_root_never_closes(self):
        # A closing extend needs a previous root to extend; a soundtrack
        # that fits one root is one root, even when shorter than the
        # window would suggest.
        for length in (1, 39, 100):
            g = cp.geometry(length, 192, 39)
            self.assertFalse(g["closing"], length)
            self.assertEqual(g["n_runs"], 1, length)

    def test_closing_with_the_ninety_frame_window(self):
        # C=192, W=90: stride 204, 620 frames -> needed 8 <= 90.
        g = cp.geometry(620, 192, 90)
        self.assertTrue(g["closing"])
        self.assertEqual((g["n_roots"], g["n_runs"]), (3, 6))
        self.assertEqual(g["end_raw_start"], 510)
        self.assertEqual(g["end_frames"], 141)      # > window (90)
        self.assertGreaterEqual(g["coverage"], 620)

    def test_closing_geometry_properties(self):
        for window in (39, 90):
            for C in (90, 192, 243):
                if C <= 2 * window:
                    continue
                for audio in range(1, 1501):
                    g = cp.geometry(audio, C, window)
                    where = (audio, C, window)
                    self.assertGreaterEqual(g["coverage"], audio, where)
                    self.assertEqual(g["n_runs"],
                                     2 * g["n_roots"] if g["closing"]
                                     else 2 * g["n_roots"] - 1, where)
                    if g["closing"]:
                        self.assertEqual(g["n_bridges"], g["n_roots"], where)
                        end = g["end_frames"]
                        self.assertEqual(g["end_raw_start"],
                                         (g["n_roots"] - 1) * g["stride"]
                                         + C - window, where)
                        self.assertGreater(end, window, where)
                        self.assertLessEqual(end, C, where)
                        self.assertEqual((end - 39) % 51, 0, where)
                        self.assertGreaterEqual(g["end_raw_start"] + end,
                                                audio, where)
                        self.assertEqual(g["last_root_frames"], C, where)
                    else:
                        self.assertEqual(g["n_bridges"], g["n_roots"] - 1,
                                         where)
                        self.assertEqual(g["last_root_frames"],
                                         cp.last_root_frames(
                                             audio - (g["n_roots"] - 1)
                                             * g["stride"], C, window), where)

    def test_closing_slots_match_the_geometry(self):
        for audio in (193, 620, 1440, 1569):
            for window in (39, 90):
                C = cp.geometry(audio, 192, window)["chunk_frames"]
                g = cp.geometry(audio, C, window)
                if not g["closing"]:
                    continue
                sl = cp.slots(0, g)
                self.assertEqual(len(sl), g["n_runs"])
                last = sl[-1]
                self.assertEqual(last["role"], "end", (audio, window))
                self.assertEqual(last["raw_start"], g["end_raw_start"])
                self.assertEqual(last["frames"], g["end_frames"])
                self.assertEqual(last["kept"], g["end_frames"] - window)
                self.assertEqual(last["left"],
                                 last["raw_start"] - (C - window))
                self.assertNotIn("right", last)
                self.assertEqual([s["raw_start"] for s in sl],
                                 sorted(s["raw_start"] for s in sl))


class LastRoot(unittest.TestCase):
    """When the audio does end inside the final root (needed > window),
    that root is cut to the audio it still has to cover: <5 s left -> 5 s;
    5-9 s -> needed+1; >=9 s -> the normal chunk."""

    def test_little_audio_left_generates_a_short_clip(self):
        # 10 s chunks (C=243, S=408): 2.5 s of audio left past the
        # previous coverage -> the 5 s floor, snapped to 141 frames.
        g = cp.geometry(5 * 408 + 60, 243, 39)
        self.assertFalse(g["closing"])
        self.assertEqual(g["n_roots"], 6)
        self.assertEqual(g["last_root_frames"], 141)
        roots = [s for s in cp.slots(0, g) if s["role"] == "root"]
        self.assertEqual([s["frames"] for s in roots],
                         [243, 243, 243, 243, 243, 141])

    def test_seven_seconds_left_becomes_an_eight_second_clip(self):
        # The user's example: 7 s of new audio -> generate 8 s (192 f).
        g = cp.geometry(5 * 408 + 168, 243, 39)
        self.assertFalse(g["closing"])
        self.assertEqual(g["last_root_frames"], 192)

    def test_nine_seconds_left_keeps_the_full_chunk(self):
        g = cp.geometry(5 * 408 + 216, 243, 39)
        self.assertFalse(g["closing"])
        self.assertEqual(g["last_root_frames"], 243)

    def test_single_short_root_is_floored_to_five_seconds(self):
        g = cp.geometry(100, 243, 39)
        self.assertFalse(g["closing"])
        self.assertEqual(g["n_roots"], 1)
        self.assertEqual(g["last_root_frames"], 141)

    def test_the_short_root_always_covers_the_soundtrack(self):
        for audio in range(1, 1201):
            for C in (90, 192, 243):
                g = cp.geometry(audio, C, 39)
                last = g["last_root_frames"]
                self.assertLessEqual(last, g["chunk_frames"], (audio, C))
                self.assertGreaterEqual(last, g["window"], (audio, C))
                self.assertEqual((last - 39) % 51, 0, (audio, C))
                self.assertGreaterEqual(g["coverage"], audio, (audio, C))
                self.assertEqual(g["n_runs"],
                                 2 * g["n_roots"] if g["closing"]
                                 else 2 * g["n_roots"] - 1, (audio, C))


class Slots(unittest.TestCase):
    def setUp(self):
        self.g = cp.geometry(1440, 192, 39)
        self.sl = cp.slots(0, self.g)

    def test_roots_step_by_the_stride_bridges_sit_between(self):
        roots = [s for s in self.sl if s["role"] == "root"]
        bridges = [s for s in self.sl if s["role"] == "bridge"]
        self.assertEqual([s["raw_start"] for s in roots],
                         [0, 306, 612, 918, 1224])
        self.assertEqual([s["raw_start"] for s in bridges],
                         [153, 459, 765, 1071])
        for b in bridges:
            self.assertEqual(b["right"] - b["left"], self.g["stride"])
            self.assertEqual(b["raw_start"], b["left"] + 192 - 39)
        end = self.sl[-1]
        self.assertEqual(end["role"], "end")
        self.assertEqual(end["raw_start"], 1224 + 192 - 39)
        self.assertEqual(end["left"], 1224)

    def test_indices_are_odd_for_roots_even_for_bridges_and_the_end(self):
        self.assertEqual([s["index"] for s in self.sl], list(range(1, 11)))

    def test_closing_plan_has_no_short_root(self):
        # The final root is gone, so every root is full length; the short
        # run is the even closing extend.
        roots = [s for s in self.sl if s["role"] == "root"]
        self.assertEqual([s["frames"] for s in roots], [192] * 5)
        self.assertEqual(self.sl[-1]["frames"], 90)

    def test_non_closing_plan_shortens_only_the_final_root(self):
        roots = [s for s in cp.slots(0, cp.geometry(1900, 192, 39))
                 if s["role"] == "root"]
        self.assertEqual([s["frames"] for s in roots],
                         [192, 192, 192, 192, 192, 192, 141])

    def test_generation_order_interleaves_bridges_after_their_roots(self):
        order = cp.generation_order(self.sl)
        self.assertEqual([s["index"] for s in order],
                         [1, 3, 2, 5, 4, 7, 6, 9, 8, 10])

    def test_generation_order_thirteen_chunks(self):
        # A plan that really does end on a root: 13 chunks run as
        # 1, 3, 2(bridge 1-3), 5, 4, 7, 6, 9, 8, 11, 10, 13, 12.
        g = cp.geometry(1900, 192, 39)
        self.assertFalse(g["closing"])
        self.assertEqual(g["n_roots"], 7)
        order = cp.generation_order(cp.slots(0, g))
        self.assertEqual([s["index"] for s in order],
                         [1, 3, 2, 5, 4, 7, 6, 9, 8, 11, 10, 13, 12])

    def test_generation_order_never_bridges_before_both_roots(self):
        for audio in (193, 1440, 1900, 2100):
            g = cp.geometry(audio, 192, 39)
            order = cp.generation_order(cp.slots(0, g))
            seen = set()
            for s in order:
                if s["role"] == "bridge":
                    self.assertIn(s["left"], seen)
                    self.assertIn(s["right"], seen)
                elif s["role"] == "end":
                    self.assertIn(s["left"], seen)
                seen.add(s["raw_start"])
            self.assertEqual(len(seen), len(order))


class Plan(unittest.TestCase):
    def _plan(self, entries, total, **tk):
        with patch.object(ta, "track_id", return_value="track"), \
             patch.object(ta, "sequence_positions",
                          return_value=(entries, total)):
            return cp.plan(track(**tk), "sequence", 8.0, "39")

    def test_empty_timeline_starts_with_root_one(self):
        p = self._plan([], 0)
        self.assertEqual(p["base"], 0)
        self.assertEqual(p["next"]["index"], 1)
        self.assertEqual(p["next"]["role"], "root")
        self.assertIn("chunk 1 (root)", p["status"])
        self.assertIn("5 roots + 5 bridges", p["status"])
        self.assertIn("closing extend", p["status"])

    def test_plan_is_anchored_by_its_clips_not_the_growing_timeline(self):
        # Root 1 butt-joined at the timeline end: total is 192, but the
        # plan must keep root 2 at base+stride, not drift by the total.
        p = self._plan([entry("A", anchor=0)], 192)
        self.assertEqual(p["base"], 0)
        self.assertEqual(p["next"]["index"], 3)
        self.assertEqual(p["next"]["raw_start"], 306)

    def test_bridge_is_next_once_its_two_roots_exist(self):
        # Interleaved order: roots 1 and 3 filled -> bridge 2 runs next,
        # long before the later roots are generated.
        roots = [entry("R%d" % j, at=j * 192, anchor=j * 306)
                 for j in range(2)]
        p = self._plan(roots, 2 * 192)
        self.assertEqual(p["next"]["index"], 2)
        self.assertEqual(p["next"]["role"], "bridge")
        self.assertEqual(p["next"]["raw_start"], 153)

    def test_all_roots_filled_still_bridges_in_order(self):
        roots = [entry("R%d" % j, at=j * 192, anchor=j * 306)
                 for j in range(5)]
        p = self._plan(roots, 5 * 192)
        self.assertEqual(p["next"]["index"], 2)
        self.assertEqual(p["next"]["role"], "bridge")
        self.assertEqual(p["next"]["raw_start"], 153)

    def test_first_bridge_anchor_reanchors_the_base(self):
        # Root 1 deleted, everything else kept: the earliest anchor is
        # bridge 2 at 153, which still says the plan starts at raw 0.
        kept = [entry("R%d" % j, anchor=j * 306) for j in range(1, 5)]
        kept.append(entry("B2", anchor=153))
        p = self._plan(kept, 5 * 192)
        self.assertEqual(p["base"], 0)
        self.assertEqual(p["next"]["index"], 1)
        self.assertEqual(p["next"]["raw_start"], 0)

    def test_closing_extend_is_the_last_chunk_of_the_plan(self):
        filled = whole_plan(cp.geometry(1440, 192, 39), without=(10,))
        p = self._plan(filled, 9 * 192)
        self.assertTrue(p["closing"])
        self.assertEqual(p["next"]["index"], 10)
        self.assertEqual(p["next"]["role"], "end")
        self.assertEqual(p["next"]["raw_start"], 1377)
        self.assertEqual(p["next"]["frames"], 90)
        self.assertEqual(p["next"]["kept"], 51)
        self.assertIn("chunk 10 (closing extend)", p["status"])

    def test_complete_plan_reports_complete(self):
        filled = whole_plan(cp.geometry(1440, 192, 39))
        p = self._plan(filled, 10 * 192)
        self.assertIsNone(p["next"])
        self.assertIn("complete", p["status"])
        self.assertIn("closing extend", p["status"])

    def test_a_track_is_required(self):
        with self.assertRaisesRegex(ValueError, "soundtrack"):
            cp.plan(None, "", 8.0, "39")


class TimelineEmit(unittest.TestCase):
    """The Timeline node's chunk_plan toggle: each Run emits the NEXT
    chunk -- a forced-slot root, a two-pin bridge, or the one-pin closing
    extend that ends a plan whose soundtrack runs out inside the last
    bridge."""

    SOURCE = {"waveform": torch.arange(4800, dtype=torch.float32)[None, None],
              "sample_rate": 24}

    def _emit(self, timeline, entries, total, track_kw=None, **kw):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")

        def specs_for(clip, role, window, cut, mode, mask_shape=None,
                      guide_window=None):
            spec = {"source_kind": "clip", "source": {
                "self_id": clip,
                "video_latent": torch.zeros(1, 24, fr.frames_to_latents(192), 2, 2),
                "audio_latent": torch.zeros(1, 32, 2, fr.audio_total(192)),
                "meta": {"raw_frames": 192, "delivered_frames": 192}},
                "take_from": "tail" if role == "extend" else "head",
                "place": "before" if role == "extend" else "after",
                "requested_window": int(window)}
            if guide_window:
                spec["guide_window"] = guide_window
            return [spec]

        with patch.object(ta, "track_id", return_value="track"), \
             patch.object(ta, "load_audio", return_value=self.SOURCE), \
             patch.object(ta, "sequence_positions",
                          return_value=(entries, total)), \
             patch.object(timeline, "_specs_for", side_effect=specs_for):
            return timeline.emit(
                duration_seconds=8.0,
                audio_track=json.dumps(track(**(track_kw or {}))), **kw)

    def test_root_carries_no_pin_and_a_forced_audio_slot(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), [], 0, chunk_plan=True)
        self.assertEqual(length, 192)
        self.assertEqual(len(specs), 1)          # the audio marker only
        self.assertTrue(specs[0]["forced"])
        self.assertEqual(specs[0]["raw_start"], 0)
        self.assertIs(root, True)                # chunk 1: a root
        self.assertIn("chunk 1 (root)", status)

    def test_second_root_forces_the_next_stride_slot(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        specs, _, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), [entry("A", anchor=0)], 192, chunk_plan=True)
        self.assertEqual(specs[0]["raw_start"], 306)
        self.assertIs(root, True)                # chunk 3: still a root
        self.assertIn("chunk 3 (root)", status)

    def test_bridge_pins_both_neighbours_and_aligns_by_construction(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # Interleaved order: roots 1 and 3 exist -> bridge 2 is next.
        roots = [entry("R%d" % j, anchor=j * 306) for j in range(2)]
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), roots, 2 * 192, chunk_plan=True)
        self.assertEqual(length, 192)
        self.assertEqual(len(specs), 3)          # extend + prepend + audio
        self.assertNotIn("forced", specs[-1])
        # Left tail at 192-39=153 and right head at 306-(192-39)=153:
        # the two pins agree, so the bridge audio is exact.
        self.assertEqual(specs[-1]["raw_start"], 153)
        self.assertIs(root, False)               # chunk 2: a bridge
        self.assertIn("chunk 2 (bridge)", status)
        # The arrival pin rides an edge-only guide row: the 10-frame
        # ramp plus lookahead, not the whole 39-frame window.
        self.assertEqual(specs[1]["guide_window"], 22)
        self.assertNotIn("guide_window", specs[0])  # masked extend: no row

    def test_closing_extend_is_one_extend_pin_and_no_right_root(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # 60 s plan: roots 1-9 and bridges 2-8 done -> chunk 10 closes it.
        filled = whole_plan(cp.geometry(1440, 192, 39), without=(10,))
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), filled, 9 * 192, chunk_plan=True)
        self.assertEqual(length, 90)
        self.assertEqual(len(specs), 2)          # ONE extend + audio marker
        self.assertNotIn("forced", specs[-1])
        self.assertEqual(specs[0]["take_from"], "tail")
        self.assertEqual(specs[0]["place"], "before")
        # The one pin is the last root's tail: 1224 delivered - 39 window.
        self.assertEqual(specs[-1]["raw_start"], 1377)
        self.assertEqual(specs[-1]["frames"], 90)
        self.assertIs(root, False)               # an even chunk
        self.assertIn("chunk 10 (closing extend)", status)
        self.assertIn("closing extend 3.75 s", status)

    def test_shortened_final_root_still_runs_when_the_audio_needs_it(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # 65.5 s -> needed 42 > window 39: the final root is real and
        # short (141 frames), and the plan keeps its odd total.
        g = cp.geometry(round(65.5 * fr.FPS), 192, 39)
        self.assertFalse(g["closing"])
        filled = whole_plan(g, without=(10, 11))
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), filled, 9 * 192, chunk_plan=True,
            track_kw={"duration": 65.5})
        self.assertEqual(length, 141)
        self.assertTrue(specs[0]["forced"])
        self.assertEqual(specs[0]["raw_start"], 1530)
        self.assertEqual(specs[0]["frames"], 141)
        self.assertIs(root, True)
        self.assertIn("chunk 11 (root)", status)
        self.assertIn("last root 5.88 s", status)

    def test_closing_extend_requires_its_predecessor(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        info = {"next": {"index": 10, "role": "end", "raw_start": 1377,
                         "frames": 90, "kept": 51, "left": 1224},
                "filled": {}, "window": 39, "n_runs": 10}
        with self.assertRaisesRegex(ValueError, "closing extend chunk 10"):
            na.H3Timeline()._emit_plan(info, lambda specs, forced_start=None:
                                       specs)

    def test_plan_mode_ignores_a_manual_pin(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        manual = json.dumps({"role": "extend", "source": "A", "window": "39"})
        specs, _, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), [], 0, chunk_plan=True, pin_state=manual)
        self.assertEqual(len(specs), 1)
        self.assertIs(root, True)
        self.assertIn("chunk 1 (root)", status)

    def test_plan_off_leaves_the_old_outputs_untouched(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        out = self._emit(na.H3Timeline(), [], 0)
        self.assertIs(out[5], True)              # unplanned: root-like
        self.assertEqual(out[6], "")             # plan_status empty
        self.assertNotIn("forced", out[0][-1])

    def test_upscale_skips_the_plan(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        specs, _, _, up, audio, root, status, usdu = self._emit(
            na.H3Timeline(), [], 0, chunk_plan=True, upscaling=True)
        self.assertTrue(up)
        self.assertIsNone(audio)
        self.assertIs(root, True)                # upscale: no planned chunk
        self.assertEqual(status, "")


class ChunkPick(unittest.TestCase):
    """Regenerating ONE planned chunk in place: the pick a strip writes
    into the hidden chunk_pick widget, and the emit that follows it.

    A pick only says WHICH chunk; the recipe stays the plan's own for
    that slot -- forced-slot root, two-pin bridge, one-pin closing
    extend -- so a regenerated take lands where the first one did and
    nothing else in the plan moves.
    """

    SOURCE = TimelineEmit.SOURCE
    # The plan tests' own emit harness: same stubbed ComfyUI imports,
    # same fake pin specs. Only the widget under test differs.
    _emit = TimelineEmit._emit

    def _plan(self, entries, total, **kw):
        with patch.object(ta, "track_id", return_value="track"), \
             patch.object(ta, "sequence_positions",
                          return_value=(entries, total)):
            return cp.plan(track(), "sequence", 8.0, "39", **kw)

    def test_parse_pick_reads_what_the_strip_writes(self):
        self.assertIsNone(cp.parse_pick(""))
        self.assertIsNone(cp.parse_pick(None))
        self.assertIsNone(cp.parse_pick("   "))
        self.assertEqual(cp.parse_pick("306"), 306)
        self.assertEqual(cp.parse_pick("306@1729"), 306)
        self.assertEqual(cp.parse_pick(" 306 "), 306)

    def test_parse_pick_rejects_anything_else(self):
        # Neither empty nor a frame: only a UI and a server that
        # disagree can produce that, so it is loud, not ignored.
        for bad in ("abc", "-1", "1.5"):
            with self.assertRaisesRegex(ValueError, "chunk_pick"):
                cp.parse_pick(bad)

    def test_picked_slot_finds_all_three_roles(self):
        sl = cp.slots(0, cp.geometry(1440, 192, 39))
        self.assertEqual(cp.picked_slot(sl, 0)["index"], 1)
        self.assertEqual(cp.picked_slot(sl, 0)["role"], "root")
        self.assertEqual(cp.picked_slot(sl, 153)["index"], 2)
        self.assertEqual(cp.picked_slot(sl, 153)["role"], "bridge")
        self.assertEqual(cp.picked_slot(sl, 1377)["index"], 10)
        self.assertEqual(cp.picked_slot(sl, 1377)["role"], "end")

    def test_picked_slot_names_the_plan_when_the_start_is_gone(self):
        # A pick outlives a re-plan: name the starts this plan has now
        # instead of quietly regenerating some other chunk.
        sl = cp.slots(0, cp.geometry(1440, 192, 39))
        with self.assertRaises(ValueError) as caught:
            cp.picked_slot(sl, 999)
        text = str(caught.exception)
        self.assertIn("no chunk starts at raw frame 999", text)
        self.assertIn("re-planned", text)
        self.assertIn("153", text)

    def test_pick_reports_the_chunk_while_next_still_advances(self):
        # Root 1 is on the timeline, so the plan's next chunk is root 3
        # while the pick names bridge 2: both facts survive.
        p = self._plan([entry("A", anchor=0)], 192, pick="153@7")
        self.assertEqual(p["pick"]["index"], 2)
        self.assertEqual(p["pick"]["role"], "bridge")
        self.assertEqual(p["next"]["index"], 3)
        self.assertIn("regenerating chunk 2 (bridge)", p["status"])
        self.assertIn("covering audio 6.38-14.38 s", p["status"])
        self.assertNotIn("next: chunk", p["status"])

    def test_pick_works_on_a_complete_plan(self):
        # The plan is finished, so there is no next chunk at all;
        # regenerating its closing extend is still legal.
        filled = whole_plan(cp.geometry(1440, 192, 39))
        p = self._plan(filled, 10 * 192, pick=1377)
        self.assertIsNone(p["next"])
        self.assertEqual(p["pick"]["index"], 10)
        self.assertEqual(p["pick"]["role"], "end")
        self.assertIn("regenerating chunk 10 (closing extend)", p["status"])
        self.assertNotIn("complete", p["status"])

    def test_no_pick_keeps_the_plain_next_chunk(self):
        p = self._plan([], 0)
        self.assertIsNone(p["pick"])
        self.assertIn("next: chunk 1 (root)", p["status"])

    def test_a_pick_the_plan_does_not_have_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "no chunk starts"):
            self._plan([], 0, pick="9999")

    def test_pick_a_root_is_a_plain_forced_slot_run(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # Bridge 2's anchor re-anchors the plan at 0, so raw 306 is root
        # 3 -- NOT the plan's next chunk (root 1).
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), [entry("A", anchor=153)], 345,
            chunk_plan=True, chunk_pick="306@5")
        self.assertEqual(length, 192)
        self.assertEqual(len(specs), 1)          # the audio marker only
        self.assertTrue(specs[0]["forced"])
        self.assertEqual(specs[0]["raw_start"], 306)
        self.assertIs(root, True)
        self.assertIn("regenerating chunk 3 (root)", status)

    def test_pick_the_shortened_final_root_keeps_its_length(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # 65.5 s: the final root is real but short (141 frames at raw
        # 1530); regenerating it must not inflate it to a full chunk.
        g = cp.geometry(round(65.5 * fr.FPS), 192, 39)
        filled = whole_plan(g, without=(10, 11))
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), filled, 9 * 192, chunk_plan=True,
            track_kw={"duration": 65.5}, chunk_pick="1530@1")
        self.assertEqual(length, 141)
        self.assertTrue(specs[0]["forced"])
        self.assertEqual(specs[0]["raw_start"], 1530)
        self.assertEqual(specs[0]["frames"], 141)
        self.assertIs(root, True)
        self.assertIn("regenerating chunk 11 (root)", status)

    def test_pick_a_bridge_pins_both_neighbours(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        roots = [entry("R%d" % j, at=j * 192, anchor=j * 306)
                 for j in range(5)]
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), roots, 5 * 192, chunk_plan=True,
            chunk_pick="459@9")
        self.assertEqual(length, 192)
        self.assertEqual(len(specs), 3)          # extend + prepend + audio
        self.assertNotIn("forced", specs[-1])
        self.assertEqual(specs[-1]["raw_start"], 459)
        self.assertEqual(specs[0]["take_from"], "tail")
        self.assertEqual(specs[1]["place"], "after")
        self.assertIs(root, False)
        self.assertIn("regenerating chunk 4 (bridge)", status)

    def test_pick_the_closing_extend_is_one_pin(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # Regenerating the even chunk that already ends the plan: its one
        # pin is still the last root's tail.
        filled = whole_plan(cp.geometry(1440, 192, 39))
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), filled, 10 * 192, chunk_plan=True,
            chunk_pick="1377@3")
        self.assertEqual(length, 90)
        self.assertEqual(len(specs), 2)          # ONE extend + audio marker
        self.assertNotIn("forced", specs[-1])
        self.assertEqual(specs[0]["take_from"], "tail")
        self.assertEqual(specs[-1]["raw_start"], 1377)
        self.assertEqual(specs[-1]["frames"], 90)
        self.assertIs(root, False)
        self.assertIn("regenerating chunk 10 (closing extend)", status)

    def test_pick_is_ignored_when_the_plan_is_off(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # A stale pick must never break a normal run: the outputs are
        # exactly what they were without the widget.
        specs, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), [], 0, chunk_pick="306@1")
        self.assertEqual(length, 192)
        self.assertEqual(status, "")
        self.assertIs(root, True)
        self.assertEqual(len(specs), 1)
        self.assertNotIn("forced", specs[-1])

    def test_the_rerun_bridge_pins_the_new_root(self):
        # The cascade's whole premise, on the server side: the step after a
        # root is an ordinary bridge run, and it is built from the takes it
        # finds in the SEQUENCE -- by saved anchor, not by the name the
        # bridge was first generated with. So once step 1 has replaced the
        # root's line, the re-run bridge pins the NEW take, which is what
        # makes "regenerate the root, re-run what consumed it" a fix rather
        # than a re-render against the old content.
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # Same anchors before and after the root was replaced; only the
        # clip name changes.
        before = [entry("OLD", anchor=0), entry("R3", at=192, anchor=306)]
        after = [entry("NEW", anchor=0), entry("R3", at=192, anchor=306)]
        specs_before, _, _, _, _, _, _, _ = self._emit(
            na.H3Timeline(), before, 2 * 192, chunk_plan=True,
            chunk_pick="153@1")
        specs_after, length, _, _, _, root, status, _usdu = self._emit(
            na.H3Timeline(), after, 2 * 192, chunk_plan=True,
            chunk_pick="153@2")
        self.assertEqual(specs_before[0]["source"]["self_id"], "OLD")
        self.assertEqual(specs_after[0]["source"]["self_id"], "NEW")
        self.assertEqual(specs_after[1]["source"]["self_id"], "R3")
        self.assertEqual(length, 192)
        self.assertIs(root, False)
        self.assertIn("regenerating chunk 2 (bridge)", status)

    def test_is_changed_follows_the_pick(self):
        na = importlib.import_module("obvpm_tl_test.nodes_assemble")
        # Same graph and timeline, only the nonce moved: the second press
        # of the same chunk must not be served from the first run.
        base = dict(pin_state="", audio_track="", sequence="s",
                    chunk_plan=True)
        first = na.H3Timeline.IS_CHANGED(chunk_pick="306@1", **base)
        second = na.H3Timeline.IS_CHANGED(chunk_pick="306@2", **base)
        self.assertNotEqual(first, second)
        self.assertNotEqual(na.H3Timeline.IS_CHANGED(chunk_pick="", **base),
                            second)


if __name__ == "__main__":
    unittest.main()
