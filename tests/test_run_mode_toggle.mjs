// The Run mode's radio rule and its loop gate, LIFTED from web/h3_mctx_ui.js
// (not copied) and driven with the shapes the strip hands them.
//
// The three run modes (chunk plan / upscale / USDU) are one choice, not three
// independent switches: clicking a mode clears the others, and clicking the
// active one returns to generation. The auto chunk plan loop must stay blocked
// in BOTH refine modes, because a loop that kept queueing would refine the
// same timeline over and over.
//
//   node tests/test_run_mode_toggle.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const SRC = readFileSync(new URL("../web/h3_mctx_ui.js", import.meta.url), "utf8");
const lift = (name) => {
    const at = SRC.indexOf("function " + name + "(");
    assert.ok(at >= 0, name + " is gone from the source");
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
const { tlAutoBlocked, nextRunMode } = new Function(
    lift("tlAutoBlocked") + "\n" + lift("nextRunMode")
    + "\nreturn { tlAutoBlocked, nextRunMode };")();

const planned = { next: { index: 3, role: "root", frames: 192 },
                  done: 2, total: 9 };

// ---- the radio rule -----------------------------------------------------
// No mode selected -> clicking selects it.
assert.equal(nextRunMode(null, "usdu"), "usdu");
assert.equal(nextRunMode(null, "upscale"), "upscale");
assert.equal(nextRunMode(null, "plan"), "plan");
// Clicking a DIFFERENT mode switches to it (one mode only).
assert.equal(nextRunMode("upscale", "usdu"), "usdu");
assert.equal(nextRunMode("usdu", "upscale"), "upscale");
assert.equal(nextRunMode("plan", "usdu"), "usdu");
assert.equal(nextRunMode("upsdu" /* nonsense current */, "plan"), "plan");
// Clicking the ACTIVE mode turns it off (generation).
assert.equal(nextRunMode("usdu", "usdu"), null);
assert.equal(nextRunMode("upscale", "upscale"), null);
assert.equal(nextRunMode("plan", "plan"), null);

// ---- the auto loop's gate ----------------------------------------------
// A plan with a chunk left is the one case that says go.
assert.equal(tlAutoBlocked({ upscale: false, usdu: false, plan: planned }), null);

// ---- the USDU mode also takes Runs away from generation -----------------
let why = tlAutoBlocked({ upscale: false, usdu: true, plan: planned });
assert.ok(why, "usdu on must block the loop");
assert.match(why, /USDU mode is on/);

// ---- upscale still outranks everything ----------------------------------
why = tlAutoBlocked({ upscale: true, usdu: true, plan: planned });
assert.match(why, /upscaling is on/);

// ---- no plan, no loop ---------------------------------------------------
why = tlAutoBlocked({ upscale: false, usdu: false, plan: null });
assert.match(why, /chunk plan is off/);
why = tlAutoBlocked({ upscale: false, usdu: false, plan: { pending: true } });
assert.match(why, /reading the soundtrack/);
why = tlAutoBlocked({ upscale: false, usdu: false,
                      plan: { next: null, done: 9, total: 9 } });
assert.match(why, /complete/);

// ---- both refine modes present in the source ---------------------------
// The button and badge read these; a missing one means the lift is stale.
for (const name of ["usduMode", "paintUsdu", "setRunMode", "currentRunMode",
                    "nextRunMode"]) {
    assert.ok(SRC.includes("function " + name + "("), name + " missing");
}
assert.ok(SRC.includes('node.widgets?.find((w) => w.name === "usdu")'),
          "the usdu widget binding is missing");
assert.ok(SRC.includes("TL_USDU_BG"), "the USDU fill constant is missing");

console.log("run mode toggle: all checks pass");
