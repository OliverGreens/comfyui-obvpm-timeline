// The plan mirror's three slot rules, LIFTED from web/h3_mctx_ui.js (not
// copied) and driven with the numbers the Python side pins down in
// tests/test_chunk_plan.py: where every root and bridge lands, and -- the
// case this mirror was missing -- the CLOSING EXTEND, the even chunk a plan
// ends on when the soundtrack runs out inside the final bridge instead of
// past it. Without it the plan scheduled one more root whose slot starts at
// or after the audio end, so that run generated silence.
//
//   node tests/test_plan_mirror.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const SRC = readFileSync(new URL("../web/h3_mctx_ui.js", import.meta.url), "utf8");
const lift = (name) => {
    const at = SRC.indexOf("function " + name + "(");
    assert.ok(at >= 0, name + " is gone from the source");
    // past the PARAMETER list first: its braces are not the body's
    let i = SRC.indexOf("(", at), pd = 0;
    for (;; i += 1) {
        if (SRC[i] === "(") pd += 1;
        else if (SRC[i] === ")" && --pd === 0) break;
    }
    let depth = 0;
    i = SRC.indexOf("{", i);
    for (;; i += 1) {
        if (SRC[i] === "{") depth += 1;
        if (SRC[i] === "}" && --depth === 0) break;
    }
    return SRC.slice(at, i + 1);
};
// tlChunkSlots calls the other two, so all three go into the same body;
// function declarations are hoisted, which is why the order does not matter.
const { tlLastRootFrames, tlClosingExtendFrames, tlChunkSlots } = new Function(
    lift("tlLastRootFrames") + "\n" + lift("tlClosingExtendFrames") + "\n"
    + lift("tlChunkSlots")
    + "\nreturn { tlLastRootFrames, tlClosingExtendFrames, tlChunkSlots };")();

// 8 s chunks (192 frames) and the default 39-frame window: stride 306.
const slots = (audio, base = 0, filled = new Set()) =>
    tlChunkSlots(192, 39, audio, base, filled);
const indices = (list) => list.map((s) => s.index);

// ---- the closing extend's length rule, directly -------------------------
// wants C - W + needed frames past its own raw start, floored one AV step
// past the window (so the mask cannot swallow the whole take), then snapped
// UP onto the shared AV grid -- up, not nearest: 114 would round down to 90.
assert.equal(tlClosingExtendFrames(-90, 192, 39), 90);   // want 63 -> 90
assert.equal(tlClosingExtendFrames(-113, 192, 39), 90);  // want 40 -> 90
assert.equal(tlClosingExtendFrames(-39, 192, 39), 141);  // want 114 -> 141
assert.equal(tlClosingExtendFrames(39, 192, 39), 192);   // want 192 exactly
// C=192, W=90: the "one step past the window" floor (141) beats the
// coverage ask (110), which is exactly why the floor exists.
assert.equal(tlClosingExtendFrames(8, 192, 90), 141);

// ---- the last root's length rule, directly ------------------------------
// 9 s or more of audio left -> the full chunk; under 5 s -> the 5 s floor
// (snapped to 141); otherwise the leftover plus a second of headroom.
assert.equal(tlLastRootFrames(9 * 24, 192, 39), 192);
assert.equal(tlLastRootFrames(40, 192, 39), 141);
assert.equal(tlLastRootFrames(120, 192, 39), 141);
assert.equal(tlLastRootFrames(100, 192, 39), 141);
// never past a chunk, never under the window, always on the AV grid
for (const needed of [-113, -1, 0, 39, 40, 100, 120, 141, 200, 215, 216,
                      500]) {
    const f = tlLastRootFrames(needed, 192, 39);
    assert.equal((f - 39) % 51, 0, "last root off grid at " + needed);
    assert.ok(f >= 39 && f <= 192, "last root " + needed + " -> " + f);
}
for (const needed of [-113, -1, 0, 8, 39]) {
    const f = tlClosingExtendFrames(needed, 192, 39);
    assert.equal((f - 39) % 51, 0, "extend off grid at " + needed);
    assert.ok(f > 39 && f <= 192, "extend " + needed + " -> " + f);
}

// ---- 60 s over 8 s chunks: the soundtrack ends inside the final bridge --
// The final root's slot at 1530 is PAST the audio end (1440), so that root
// is dropped: 5 roots, 5 bridges (the last one the closing extend), 10 runs
// -- an even plan instead of one root generating silence.
let p = slots(1440);
assert.equal(p.closing, true);
assert.equal(p.nRootsFull, 6);
assert.equal(p.nRoots, 5);
assert.equal(p.S, 306);
assert.equal(p.nBridges, 5);
assert.equal(p.nRuns, 10);
assert.equal(p.total, 10);
assert.deepEqual(indices(p.roots), [1, 3, 5, 7, 9]);
assert.deepEqual(p.roots.map((s) => s.raw_start), [0, 306, 612, 918, 1224]);
// a closing plan has no short root at all: every root is a full chunk
assert.deepEqual(p.roots.map((s) => s.frames), [192, 192, 192, 192, 192]);
assert.deepEqual(indices(p.bridges), [2, 4, 6, 8]);
assert.deepEqual(p.bridges.map((s) => s.raw_start), [153, 459, 765, 1071]);
// the even chunk: one pin (the last root), no right neighbour, 90 frames
// generated of which the first W overlap that root -- 51 new frames
assert.deepEqual(p.end, { index: 10, role: "end", raw_start: 1377,
                           left: 1224, frames: 90, kept: 51 });
assert.equal(p.coverage, 1467);
assert.ok(p.coverage >= 1440, "the closing plan covers the soundtrack");
// generation order: roots, each followed by the bridge it completes; the
// closing extend last, because the last root is all it waits for
assert.deepEqual(indices(p.order),
                 [1, 3, 2, 5, 4, 7, 6, 9, 8, 10]);
assert.deepEqual(p.order.map((s) => s.role),
                 ["root", "root", "bridge", "root", "bridge", "root",
                  "bridge", "root", "bridge", "end"]);
// nothing placed yet: root 1 is next, at its full chunk length
assert.equal(p.next.index, 1);
assert.equal(p.next.role, "root");
assert.equal(p.next.frames, 192);
assert.equal(p.done, 0);

// ---- 193 frames: root 1 covers 192, the bridge's head window covers the --
// remaining frame, so the plan is that root plus the closing extend.
p = slots(193);
assert.equal(p.closing, true);
assert.equal(p.nRoots, 1);
assert.equal(p.nBridges, 1);
assert.equal(p.bridges.length, 0);
assert.equal(p.nRuns, 2);
assert.deepEqual(indices(p.order), [1, 2]);
assert.equal(p.end.index, 2);
assert.equal(p.end.raw_start, 153);
assert.equal(p.end.left, 0);
assert.equal(p.end.frames, 90);
assert.equal(p.end.kept, 51);
assert.ok(p.end.raw_start + p.end.frames >= 193);

// ---- needed == W exactly: the extend is a full chunk, coverage is exact --
p = slots(1569);
assert.equal(p.closing, true);
assert.equal(p.end.index, 10);
assert.equal(p.end.raw_start, 1377);
assert.equal(p.end.frames, 192);
assert.equal(p.end.kept, 153);
assert.equal(p.coverage, 1569);
assert.equal(p.nRuns, 10);

// ---- one frame more: a final root IS needed, so the plan stays odd ------
// nRootsFull = ceil((1570-192)/306)+1 = 6, total = 2*6-1 = 11, and the
// final root is cut to the 141 frames it still has to cover.
p = slots(1570);
assert.equal(p.closing, false);
assert.equal(p.nRoots, 6);
assert.equal(p.nBridges, 5);
assert.equal(p.nRuns, 11);
assert.equal(p.end, null);
assert.deepEqual(p.roots.map((s) => s.frames),
                 [192, 192, 192, 192, 192, 141]);
assert.equal(p.coverage, 1671);
assert.ok(p.coverage >= 1570);
assert.deepEqual(indices(p.order),
                 [1, 3, 2, 5, 4, 7, 6, 9, 8, 11, 10]);

// ---- a soundtrack inside one chunk is one (floored) root ---------------
// Never a closing extend: an extend needs a previous root to extend.
p = slots(120);
assert.equal(p.closing, false);
assert.equal(p.nRoots, 1);
assert.equal(p.nRuns, 1);
assert.equal(p.end, null);
assert.equal(p.roots[0].frames, 141);
assert.deepEqual(indices(p.order), [1]);

// ---- a plan that really does end on a root: thirteen chunks ------------
// 1900 leaves 64 frames (needed > W) after root 7's slot, so the final root
// is real and shortened to 141; the order runs ... 11, 10, 13, 12.
p = slots(1900);
assert.equal(p.closing, false);
assert.equal(p.nRoots, 7);
assert.equal(p.nRuns, 13);
assert.equal(p.end, null);
assert.equal(p.roots[6].frames, 141);
assert.equal(p.coverage, 1977);
assert.deepEqual(indices(p.order),
                 [1, 3, 2, 5, 4, 7, 6, 9, 8, 11, 10, 13, 12]);

// ---- filled anchors drive `next` and `done` ---------------------------
// Roots 1 and 3 and the bridge between them are placed: the plan continues
// at root 3's successor on the stride -- 612 -- not at the timeline end.
p = slots(1440, 0, new Set([0, 306, 153]));
assert.equal(p.next.index, 5);
assert.equal(p.next.role, "root");
assert.equal(p.next.raw_start, 612);
assert.equal(p.done, 3);

// The last slot is the closing extend: filling all ten -- end chunk
// included -- makes the plan complete.
p = slots(1440, 0, new Set([0, 306, 612, 918, 1224,
                            153, 459, 765, 1071, 1377]));
assert.equal(p.next, null);
assert.equal(p.done, 10);
assert.equal(p.total, 10);

// ---- a plan anchored further down the timeline just shifts -------------
// `base` is the plan's origin (the earliest placed anchor): every slot
// moves with it, the shapes do not -- including the end's raw start.
p = slots(1440, 306);
assert.equal(p.roots[0].raw_start, 306);
assert.equal(p.end.raw_start, 306 + 1377);
// filled may arrive as a plain array too (a Set is what the strip passes)
p = slots(1440, 306, [306, 612, 459]);
assert.equal(p.next.raw_start, 918);
assert.equal(p.done, 3);

// ---- the window is not always 39 --------------------------------------
// C=192, W=90: stride 204, 620 frames -> needed 8 <= 90, so the plan closes
// with 3 roots + 3 bridges. The extend's floor one step past the window
// (141) is what it generates, not C-W+needed (110).
p = tlChunkSlots(192, 90, 620, 0);
assert.equal(p.closing, true);
assert.equal(p.S, 204);
assert.equal(p.nRoots, 3);
assert.equal(p.nRuns, 6);
assert.equal(p.end.raw_start, 510);
assert.equal(p.end.frames, 141);
assert.equal(p.end.kept, 51);

// ---- no plan ever schedules a root past the audio end ------------------
// That is the bug the closing rule exists for: sweep the lengths the user
// can actually produce. A closing plan's run count is 2*nRoots (even), and
// it covers the soundtrack from the end chunk; an open one covers it from
// its shortened final root whose slot sits BEFORE the audio end.
for (let audio = 1; audio <= 2400; audio += 7) {
    const q = slots(audio);
    assert.equal(q.nRuns,
                 q.closing ? 2 * q.nRoots : 2 * q.nRoots - 1,
                 "run parity at " + audio);
    assert.ok(q.coverage >= audio, "coverage at " + audio);
    if (q.closing) {
        assert.equal(q.coverage, q.end.raw_start + q.end.frames);
        assert.equal(q.end.kept, q.end.frames - 39);
        assert.ok(q.end.raw_start < audio, "end slot at " + audio);
    } else {
        const last = q.roots[q.roots.length - 1];
        assert.ok(last.raw_start < audio, "last root slot at " + audio);
        assert.equal(q.coverage, last.raw_start + last.frames);
    }
}

console.log("plan mirror: all checks pass");
