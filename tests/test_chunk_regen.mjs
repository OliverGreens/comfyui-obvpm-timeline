// Regenerating ONE chunk of the plan, from the strip's side: which plan slot a
// clip IS, what the ⟳ writes into `chunk_pick`, and why a chunk may refuse the
// click. All four rules are LIFTED from web/h3_mctx_ui.js (not copied) and
// driven with the slot arithmetic tests/test_plan_mirror.mjs already pins to
// the Python side, so the button and the Run that answers it cannot drift.
//
// The server half of the contract (tests/test_chunk_plan.py) parses
// "<raw_start>@<nonce>", finds that slot in the plan and re-emits THAT chunk
// with the recipe it was first generated under -- a root with no pin on its
// forced audio slot, a bridge with the two pins between its neighbour roots.
// What this file pins is the exact string the strip hands it; a change to one
// side that the other does not agree with is a silently wrong chunk.
//
//   node tests/test_chunk_regen.mjs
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
const { tlLastRootFrames, tlClosingExtendFrames, tlChunkSlots, tlChunkSlotFor,
        tlChunkPickValue, tlChunkRoleLabel, tlChunkRegenBlocker,
        tlChunkRegenSteps } = new Function(
    lift("tlLastRootFrames") + "\n" + lift("tlClosingExtendFrames") + "\n"
    + lift("tlChunkSlots") + "\n" + lift("tlChunkSlotFor") + "\n"
    + lift("tlChunkPickValue") + "\n" + lift("tlChunkRoleLabel") + "\n"
    + lift("tlChunkRegenSteps") + "\n" + lift("tlChunkRegenBlocker")
    + "\nreturn { tlLastRootFrames, tlClosingExtendFrames, tlChunkSlots,"
    + " tlChunkSlotFor, tlChunkPickValue, tlChunkRoleLabel,"
    + " tlChunkRegenSteps, tlChunkRegenBlocker };")();

// 8 s chunks (192 frames) over a 60 s soundtrack and the default 39-frame
// window: stride 306. The closing plan is 5 roots + 4 bridges + 1 closing
// extend (1377), the numbers test_plan_mirror.mjs pins against chunkplan.py.
const slotsOf = (audio, base = 0, filled = new Set()) =>
    tlChunkSlots(192, 39, audio, base, filled);

// The plan object chunkPlanCompute() hands the strip, cut down to what a
// chunk's ⟳ reads: the slot lists and the two anchor maps.
function planOf(p, clips) {
    const anchorOf = new Map(Object.entries(clips).map(
        ([anchor, clip]) => [clip, Number(anchor)]));
    const clipAt = new Map(Object.entries(clips).map(
        ([anchor, clip]) => [Number(anchor), clip]));
    return { ...p, anchorOf, clipAt };
}
const entriesOf = (...clips) => clips.map((clip) => ({ clip, gap: null }));

// ---- which chunk is this clip? ------------------------------------------
// Joined through the take's saved audio anchor: a chunk dragged elsewhere on
// the strip is still its own chunk, and a clip the plan never placed has no
// slot at all -- its ⟳ must say so rather than regenerate the wrong thing.
let p = slotsOf(1440);
const plan = planOf(p, {
    0: "R1", 153: "B2", 306: "R3", 459: "B4", 612: "R5",
    765: "B6", 918: "R7", 1071: "B8", 1224: "R9", 1377: "E10",
});
assert.deepEqual(tlChunkSlotFor("R1", plan),
                 { index: 1, role: "root", raw_start: 0, frames: 192 });
assert.deepEqual(tlChunkSlotFor("B2", plan),
                 { index: 2, role: "bridge", raw_start: 153, frames: 192,
                   left: 0, right: 306 });
assert.deepEqual(tlChunkSlotFor("R3", plan),
                 { index: 3, role: "root", raw_start: 306, frames: 192 });
assert.deepEqual(tlChunkSlotFor("E10", plan),
                 { index: 10, role: "end", raw_start: 1377, frames: 90,
                   left: 1224, kept: 51 });
// a clip the plan did not place: no anchor, or an anchor no slot starts at
assert.equal(tlChunkSlotFor("hand-added", plan), null);
assert.equal(tlChunkSlotFor("R1", null), null);
assert.equal(tlChunkSlotFor("", plan), null);
const stale = planOf(p, { 7: "R1" });
assert.equal(tlChunkSlotFor("R1", stale), null);
// a plan that could not be read (or is still probing) has no slots to offer
assert.equal(tlChunkSlotFor("R1", { ...plan, error: "no audio" }), null);
assert.equal(tlChunkSlotFor("R1", { ...plan, pending: true }), null);

// ---- what the ⟳ writes into chunk_pick ----------------------------------
// "<raw_start>@<nonce>", and the server parses everything before the first
// "@". The nonce is not decoration: it is part of the execution cache key, so
// regenerating the same chunk twice is two different runs.
assert.equal(tlChunkPickValue(153, 1729), "153@1729");
assert.equal(tlChunkPickValue(0, 1), "0@1");
assert.equal(tlChunkPickValue(1377.4, 42), "1377@42");
assert.equal(tlChunkPickValue("306", 7), "306@7");
const parse = (value) => Number(String(value).split("@")[0]);
for (const s of [...p.roots, ...p.bridges, p.end]) {
    assert.equal(parse(tlChunkPickValue(s.raw_start, 12345)), s.raw_start,
                 "pick round-trip for chunk " + s.index);
}

// ---- the plan's own words for a slot ------------------------------------
assert.equal(tlChunkRoleLabel("root"), "root");
assert.equal(tlChunkRoleLabel("bridge"), "bridge");
assert.equal(tlChunkRoleLabel("end"), "closing extend");

// ---- who may be regenerated --------------------------------------------
// A root is a fresh generation: it needs nothing off the strip. A bridge is
// pinned by the two roots around it and the closing extend by the one it
// continues, so a missing neighbour is refused BEFORE the run is queued
// rather than failing minutes later.
const all = entriesOf("R1", "B2", "R3", "B4", "R5", "B6", "R7", "B8",
                      "R9", "E10");
assert.equal(tlChunkRegenBlocker(tlChunkSlotFor("R1", plan), plan, all), "");
assert.equal(tlChunkRegenBlocker(tlChunkSlotFor("B2", plan), plan, all), "");
assert.equal(tlChunkRegenBlocker(tlChunkSlotFor("E10", plan), plan, all), "");
// even with nothing else on the strip, a root still regenerates
assert.equal(tlChunkRegenBlocker(tlChunkSlotFor("R1", plan), plan, []), "");
// a bridge with a neighbour gone: refused, naming what is missing
const noRight = entriesOf("R1", "B2");
assert.match(tlChunkRegenBlocker(tlChunkSlotFor("B2", plan), plan, noRight),
             /roots? this bridge is pinned between/);
// ...and the closing extend needs the root it continues
assert.match(tlChunkRegenBlocker(tlChunkSlotFor("E10", plan), plan, []),
             /closing extend continues/);
// no slot at all: refused, and it does not throw
assert.match(tlChunkRegenBlocker(null, plan, all), /not one of the plan's/);

// ---- who has to be re-run with it --------------------------------------
// The asymmetry the ⟳ is built on: an EVEN chunk is a pure consumer (pinned
// by the roots, nothing generated from it), so it is its own whole fix; an
// ODD chunk is a producer, and the bridges that consumed it have to be
// re-run pinned to the NEW take -- the one after it first (that is where a
// bad tail propagates, through a hard hold), then the one before it.
const run = (clip, pl = plan, present = all) =>
    tlChunkRegenSteps(tlChunkSlotFor(clip, pl), pl, present);
const steps = (...args) => run(...args).map((s) => s.index);
assert.deepEqual(steps("B2"), [2]);       // even chunk: 1 run
assert.deepEqual(steps("B8"), [8]);
assert.deepEqual(steps("E10"), [10]);     // the closing extend: 1 run
// An interior root: itself, the bridge after it, the bridge before it.
// Deep equality on the ORDER is the point: a left/right swap would show up
// as [5, 4, 6].
assert.deepEqual(steps("R5"), [5, 6, 4]);
assert.deepEqual(steps("R3"), [3, 4, 2]);
// The first root has nothing before it: 2 runs.
assert.deepEqual(steps("R1"), [1, 2]);
// In a CLOSING plan the last root's neighbour above it is the closing
// extend (not a bridge) -- and it must be re-run too, because it is one
// masked extend of that root's tail.
assert.deepEqual(steps("R9"), [9, 10, 8]);
// Every step is a distinct slot of THIS plan, and the walk starts at the
// chunk that was clicked -- no duplicates, nothing invented.
for (const clip of ["R1", "R3", "R5", "R9", "B2", "E10"]) {
    const list = run(clip, plan, all);
    const picked = tlChunkSlotFor(clip, plan);
    assert.equal(list[0].raw_start, picked.raw_start, "walk starts at " + clip);
    assert.equal(new Set(list.map((s) => s.raw_start)).size, list.length,
                 "duplicate slot in the walk for " + clip);
    for (const s of list) {
        const known = [...plan.roots, ...plan.bridges, plan.end]
            .some((p) => p.raw_start === s.raw_start && p.role === s.role);
        assert.ok(known, "step " + s.index + " is not a plan slot");
    }
}
// A neighbour whose take is NOT on the strip (a hole where it should be) is
// left out: re-running it would place a NEW take, not re-pin a join. This is
// the realistic shape -- chunkPlanCompute builds clipAt FROM the entries, so
// a missing take is a missing anchor, not "a clip the entries lack".
const holed = planOf(slotsOf(1440), {
    0: "R1", 306: "R3", 612: "R5", 765: "B6", 918: "R7", 1071: "B8",
    1224: "R9", 1377: "E10",
});                                   // bridges 2 (153) and 4 (459) are holes
const holedEntries = entriesOf("R1", "R3", "R5", "B6", "R7", "B8", "R9",
                               "E10");
// A root whose BOTH neighbour bridges are holes: its own run only.
assert.deepEqual(steps("R3", holed, holedEntries), [3]);
// Either side alone: the surviving neighbour is still re-pinned, in the
// after-then-before order.
assert.deepEqual(steps("R5", holed, holedEntries), [5, 6]);
assert.deepEqual(steps("R7", holed, holedEntries), [7, 8, 6]);
// ...and a plan that does not resolve to a slot yields no runs at all
assert.deepEqual(tlChunkRegenSteps(null, plan, all), []);
assert.deepEqual(tlChunkRegenSteps(tlChunkSlotFor("hand-added", plan), plan,
                                   all), []);
// A single-chunk plan has no neighbours to re-pin: one run, the root alone.
const soloPlan = planOf(slotsOf(120), { 0: "S1" });
assert.equal(soloPlan.nRoots, 1);
assert.deepEqual(steps("S1", soloPlan, entriesOf("S1")), [1]);


// A plan that ends on an ODD root (65.5 s: a short final root, no closing
// extend): only the bridges that exist are re-run, and the last root has
// none after it.
const openPlan = planOf(slotsOf(1570), {
    0: "O1", 153: "OB2", 306: "O3", 459: "OB4", 612: "O5", 765: "OB6",
    918: "O7", 1071: "OB8", 1224: "O9", 1377: "OB10", 1530: "O11",
});
assert.equal(openPlan.closing, false);
assert.equal(openPlan.end, null);
const openEntries = entriesOf("O1", "OB2", "O3", "OB4", "O5", "OB6", "O7",
                              "OB8", "O9", "OB10", "O11");
const openSteps = (clip) => tlChunkRegenSteps(
    tlChunkSlotFor(clip, openPlan), openPlan, openEntries)
    .map((s) => s.index);
assert.deepEqual(openSteps("O9"), [9, 10, 8]);
assert.deepEqual(openSteps("O11"), [11, 10]);   // last root: nothing after
assert.deepEqual(openSteps("O1"), [1, 2]);
assert.deepEqual(openSteps("OB2"), [2]);        // still one run, still a
                                                // pure consumer


// The whole schedule, walked slot by slot: each one is found from its clip,
// hands the server its own raw start, and is regenerable once its neighbours
// are on the strip. This is the sweep no single hand-written case covers --
// a plan whose geometry moved (base/stride/window) must not leave a chunk
// whose ⟳ points at another chunk.
for (let audio = 1; audio <= 2400; audio += 7) {
    const q = slotsOf(audio, 306);      // anchored further down the timeline
    const clips = {};
    for (const s of [...q.roots, ...q.bridges, ...(q.end ? [q.end] : [])]) {
        clips[s.raw_start] = "C" + s.index + "_" + audio;
    }
    const pl = planOf(q, clips);
    const present = entriesOf(
        ...Object.keys(clips).map((a) => clips[a]));
    for (const s of [...q.roots, ...q.bridges, ...(q.end ? [q.end] : [])]) {
        const found = tlChunkSlotFor("C" + s.index + "_" + audio, pl);
        assert.ok(found, "chunk " + s.index + " of " + audio + " not found");
        assert.equal(found.index, s.index, "wrong slot at " + audio);
        assert.equal(found.role, s.role, "wrong role at " + audio);
        assert.equal(parse(tlChunkPickValue(found.raw_start, 1)),
                     s.raw_start, "pick at " + audio);
        // every slot of a fully placed plan is regenerable
        assert.equal(tlChunkRegenBlocker(found, pl, present), "",
                     "chunk " + s.index + " blocked at " + audio);
        // ...and the cascade is exactly "this chunk, plus one re-pin run
        // per neighbour that consumed it": even chunks are their own whole
        // fix, odd chunks carry the bridges (or the closing extend) on each
        // side that the plan actually placed.
        const run = tlChunkRegenSteps(found, pl, present);
        assert.equal(run[0].raw_start, found.raw_start,
                     "cascade must start at its own chunk");
        assert.equal(new Set(run.map((s) => s.raw_start)).size, run.length,
                     "a step repeats at " + audio);
        if (s.role !== "root") {
            assert.equal(run.length, 1,
                         "even chunk " + s.index + " at " + audio
                         + " must be one run");
        } else {
            const want = [s.raw_start + (q.C - q.W),
                          s.raw_start - (q.C - q.W)]
                .filter((a) => a in clips).length + 1;
            // 1-3 runs, never more: the two overlapping neighbours and
            // nothing else.
            assert.equal(run.length, want, "root " + s.index + " at "
                         + audio + " should run " + want + " times");
            for (const step of run.slice(1)) {
                assert.ok(step.role === "bridge" || step.role === "end",
                          "a root's re-pin step must be an even chunk");
            }
        }
    }
    // ...and a bridge alone on the strip is refused
    for (const b of q.bridges) {
        const alone = planOf(q, clips);
        const only = tlChunkSlotFor("C" + b.index + "_" + audio, alone);
        assert.notEqual(tlChunkRegenBlocker(only, alone, []), "",
                        "orphan bridge " + b.index + " at " + audio);
    }
}

console.log("test_chunk_regen: ok");
