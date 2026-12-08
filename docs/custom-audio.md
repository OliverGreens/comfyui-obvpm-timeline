# Custom audio for lip sync

Restart ComfyUI and refresh the browser after updating the pack. The Timeline
now has an audio row below the video strip. Click **+ audio** or drop an audio
file there. One soundtrack can be placed per Timeline; it is saved with the
workflow, while the uploaded file lives in `ComfyUI/input/timeline_audio`.

The supplied timeline workflow already has the necessary wires:

1. Timeline **pin_specs** → H3 MCtx Apply Pins **pin_specs**.
2. H3 audio VAE → Apply Pins **audio_vae**.
3. Apply Pins **latent** → the generation sampler's latent input, and
   **conditioning** → its guider.
4. Sampler output → H3 MCtx Trim and Save Video **samples**, with the decoded
   images and Apply Pins' **pins** connected as usual.

No manual Load Audio / VAE Encode Audio / AV concatenate chain is needed.
Apply Pins performs those audio operations using the selected generation's
actual frame count. Removing the track restores the existing generated-audio
behavior. Older workflows without an audio row value behave as before.

## Transcribe the upcoming chunk for its prompt

Connect Timeline **chunk_audio** → your ASR node's **audio** input, then
insert the ASR transcript into the video prompt. This AUDIO output is
available before prompt conditioning or VAE encoding, so it creates no
circular dependency through Apply Pins.

It contains exactly the source waveform that will be encoded for the next
generation: the full raw chunk, including head/tail context and both bridge
overlaps, source offset, and any silence padding. ASR timestamps are relative
to the beginning of that raw chunk. Apply Pins reuses this same waveform
rather than loading and cropping another copy. Keep Timeline **length**
connected to the generation latent's length; a mismatch is rejected before
audio encoding.

**chunk_audio** is `None` when no custom track is selected or when the
Timeline is in upscale mode. Bypass the ASR branch in those cases. The
existing four output sockets keep their indices; **chunk_audio**,
**root_generation** and then **plan_status** are appended.

## Chunk plan: odd-first generation

Extending a clip re-samples its parent's tail window in a fresh pass, so a
long chain of extensions slowly accumulates colour and sharpness drift:
each link adds a little. The **chunk plan** toggle removes the chain. It
splits the soundtrack into chunks and generates them so that every frame
is sampled exactly once — either as a first-pass generation or as a single
bridge pass — no matter how long the audio is.

Turn on **chunk plan** (an audio track is required; upscale mode ignores
it). The Timeline measures the track and lays out slots on the audio grid:

- **Odd chunks (1, 3, 5, …)** are independent root generations. They carry
  no pin at all: each is a plain first-pass run whose audio is forced to
  its own slot, so chunk 3 never inherits anything from chunk 1.
- **Even chunks (2, 4, …)** fill the gaps. Each is one bridge run pinned by
  *both* neighbours: a masked extension of the left chunk's tail and a
  soft arrival into the right chunk's head. The bridge is the only thing
  that ever touches a neighbour's latents, and only its overlap. The last
  even chunk is the exception when the soundtrack ends there: it becomes
  a one-pin **closing extend** (see below).

Each **Queue the Timeline** then emits the *next* chunk of the plan —
roots and bridges **interleaved**: 1, 3, 2, 5, 4, 7, 6, 9, 8… Each bridge
runs as soon as both of its roots exist, so the timeline closes each gap
right after opening it instead of leaving every hole until the end. The
schedule normally ends on an odd root; when the soundtrack ends inside the
last bridge's window it ends on that even chunk instead — a one-pin
**closing extend** (see [below](#when-the-soundtrack-ends-inside-a-bridge-the-closing-extend)).
The runs go through the usual **pin_specs**, **length**
and **chunk_audio** outputs, so the ASR-prompt wiring keeps working per
chunk. **root_generation** (a BOOLEAN output, right under **chunk_audio**)
says what this run is: **true** for a root — an odd chunk, or no chunk
planned at all (plan off, upscale mode, or the plan complete, which is an
ordinary root-like take) — and **false** for an even chunk: a bridge, or
the **closing extend** that can end the plan.
Feed it straight to a boolean gate or a text switch to swap the prompt per
role: root wording on true, bridge wording on false, no math needed.
**plan_status** (a STRING output) describes the plan and
names the next chunk; connect it to any text display.

Why a bridge used to cost more, and what changed: the arrival is steered
by a keyframe row — the trained-in signal that tells the model what it
must reach. Core packs that row into the *same* attention as the clip
being generated, so a row spanning the whole window adds a whole window
of extra conditioning tokens, and attention is quadratic: this is why
bridges were reported running 50–60% slower than roots. The row now
covers only the **join-facing edge** of the window — the ramped region
the model may move, plus a little lookahead (22 frames) — whatever the
bridge window is. The mask still holds the whole window, so the arrival
is exactly as exact; the deep frames already sit inside the target's own
sequence, and the bridge runs at near-root speed.

The Timeline's video **duration** is the chunk length (snapped to the
shared audio-video grid; it must exceed twice the **bridge window**, 39 or
90 frames). Roots step forward by a fixed stride, and each saved take
records its audio slot, so the plan stays anchored even while roots are
still butt-joined on the timeline and the bridges are missing. Adding a
take advances the plan; deleting one frees its slot for a rerun. Bridges
are inserted between their two source chunks automatically. When every
slot is filled the status reports the plan complete, and further runs
append past the plan as ordinary generations.

In the Timeline's own strip the plan is a toolbar toggle, **chunk plan**,
just left of **upscale**, filled purple while it owns the next run. While
it is on the strip shows where each chunk goes:

- **+ add** places the next root past the last one with a hole exactly one
  undelivered bridge wide between them — the two roots visibly do *not*
  run on from each other, because they are not continuous: the bridge
  between them is still missing. A bridge take instead fills the hole
  between its two roots — with the interleaved order that is the hole
  the last two roots just opened, exactly the bridge's length.
- The dash pill at a clip's end offers **next chunk**: it marks in purple
  the exact span the next run generates — the next root's slot past the
  last root, the hole a bridge will fill, or the delivered tail a closing
  extend adds right after the last root. The band shows on the ruler
  and across the waveform, and the hole itself is tinted.
- **prepend** and **extend** go grey, because the plan owns the pin, and
  the row under the strip names the next chunk instead of a pin.

### When the soundtrack ends inside a bridge: the closing extend

A root is only needed on the final odd chunk while there is new audio for it
to generate. The plan measures what is left after the previous root's
stride, and when that is no more than the **bridge window**, the soundtrack
ends inside the window of the last bridge the schedule would lay: a root
placed there would have at most a window's worth of audio of its own, and
would generate the rest of its full chunk from silence — a take of the
speaker mouthing nothing or talking gibberish.

The plan therefore omits that root and closes on the even chunk instead.
The last bridge becomes a **closing extend**: a single-pin masked extend
of the last root's tail, with no right neighbour and no arrival. Its
generation length is cut to just cover the remaining soundtrack — the
smallest run on the shared AV grid above the window that reaches the audio
end, capped at the normal chunk length — and the delivered length is that
run minus the window. The schedule then has an even number of runs (twice
the roots) and ends on an even chunk; **plan_status** names it *closing
extend* and **root_generation** is **false**, because it is a bridge-like
even chunk.

That cut is the whole point: the closing extend samples every frame at
most once, the same one-pass rule as a bridge — its head window is the
last root's tail, already sampled, and only the frames past it are new —
so it never asks the model to invent the ending. It is also the smallest
legal run above the window, so it can reach past the end of the audio by
at most one shared AV-grid rung (2.125 s), never by a whole chunk.

When the audio genuinely ends inside the final root (the audio needed is
more than the bridge window), nothing changes: that root is still needed,
the existing short-root rule applies (under 5 s of audio left generate
5 s, up to 9 s generate needed + 1 s, otherwise the normal chunk), and the
plan still ends on an odd root.

For example, a 60 s soundtrack at an 8 s chunk with the 39-frame window:
five roots and five bridges = **10 runs**, and the last chunk is a closing
extend whose raw slot starts at frame 1377 (57.4 s) and runs to frame 1467
(61.1 s). It is a 90-frame (3.75 s) generation — 39 frames of the last
root's tail plus 51 delivered frames (2.125 s).

### Running the whole plan without stopping

A plan is a schedule of N runs, and each run would otherwise be Queue →
watch the Result Preview → **+ add to timeline**. The **auto chunk plan**
button in the Timeline's bottom-right corner does those three for every
chunk: it queues the next chunk of the plan, places the take the run
saved exactly where **+ add** would have placed it (a root past the last
root with a bridge-sized hole between them; a bridge into its hole; the
closing extend right after the root it extends), and
queues the next chunk — until the plan is complete.

It is clickable only while the plan owns the next run: **chunk plan** on,
**upscale** off, and a chunk left to generate. Greyed out otherwise, with
the reason in its tooltip. While it runs the button counts the plan
(`auto ▸ 3/9`); clicking it again stops after the chunk in flight — that
take is still added, nothing further is queued. It also stops on its own
when the plan completes, when a run fails, when a placed take fills no
new slot of the plan (rather than generating the same chunk forever), or
when chunk plan or upscale is switched mid-run. The state is not saved
with the workflow: a loop that resumed on load would queue a generation
the moment the graph opened.

Because nobody is watching between chunks, a Result Preview skips the
preview build for a take the loop is accepting and says so on its status
line. The take's own seam verdicts are unchanged — they come from its
sidecar — and the timeline plays the cut. Stop the loop and the review
step comes back for the next take.

Two wiring facts the loop depends on, both the same ones **+ add to
timeline** already depends on: a **Result Preview** must be wired to the
Save node's `path` (that is how the loop learns which take the run
saved), and the Timeline's **base_folder** must be the folder those takes
land in — or empty, which means "any folder". If a take lands somewhere
else, the loop stops after the first chunk and names both the folder it
expected and the clips it saw.

Each take is placed by **what it reports itself to be**, not by what the
plan expected: a take whose payload says `bridges` (or `extends` /
`prepends`, when only one of its two pins was recorded) goes through the
lineage placement and fills the hole against its parents; a plain take is
a root and lands past the last root with a hole behind it. If a placement
reports success but leaves the sequence untouched — or throws — the loop
places the take by the plan's geometry instead, into the first hole on the
strip, rather than ending a plan with a chunk already generated and unused.

When the loop ends, the button keeps the answer: `auto ✓ 3/3` when the
plan ran out of chunks, `auto ✗ stopped` otherwise, last event in its
tooltip. Every step is in the browser console
(`[obvpm h3] auto chunk plan: queueing … / claimed … / stopped: …`), and
`obvpmAutoDiag()` prints one row per Timeline — armed or not — with the
plan it read, the takes it saw and refused, and the sequence.

Keep the same reference image and a consistent prompt across the roots:
they are independent generations, and the shared conditioning plus the
bridge overlaps are what make them read as one continuous take.

### Regenerating a chunk

The plan runs unattended for a whole soundtrack, so a chunk that came out
wrong is a normal thing to find: a bridge that invented a face, a root
whose lip-sync drifted. Re-running the plan cannot fix it — the plan skips
every slot that already has a take — and a manual pin is the wrong tool,
because a pin reproduces a *continuation*, not what the plan generated.

So each chunk carries its own **⟳** on the strip, directly under its
**✕**. What one press means follows from who generated what, and the two
roles are genuinely different.

**An even chunk (bridge, closing extend) is a pure consumer.** Its pins are
the roots around it and nothing is ever generated *from* it, so its own
recipe is the whole fix — **one run**:

- a **bridge** is a bridge again: one pass pinned by BOTH neighbours — the
  masked extend of the left root's tail and the both-mode arrival into the
  right root's head — with the two roots left untouched, so both joins come
  back measured-seamless by construction;
- the **closing extend** is the same single-pin run: a masked extend of the
  last root's tail.

**An odd chunk (root) is a producer, and it costs a short cascade.** The
bridge after it starts from a *hard masked hold* of the root's tail — which
is exactly why a bad lip-sync at the end of a root carries into the next
chunk — and the bridge before it was generated as an arrival into its head.
Regenerating the root alone would leave both of those takes generated
against content that no longer exists: the joins would drop to butt joins
with only the level/crossfade repairs. So the root comes back **fresh** (no
pin, forced audio slot) and then every neighbour that consumed it is re-run
pinned to the NEW take:

```
chunk 5 is bad      1/3  chunk 5 (root)      fresh, on its own audio slot
                    2/3  chunk 6 (bridge)    re-pinned: new tail ↔ chunk 7 head
                    3/3  chunk 4 (bridge)    re-pinned: chunk 3 tail ↔ new head
```

The bridge after it runs first (that is the direction of the propagation),
then the one before it. At the ends of the strip there is only one
neighbour, so it is two runs: the first root has no bridge before it, and
the last root — in a plan that ends on an odd chunk — has none after it. In
a plan that closes on the closing extend, that extend *is* the last root's
upper neighbour, and it is re-run the same way. Every frame is still
sampled exactly once.

The strip shows the walk: the ⟳ of the chunk generating now counts
(`1/3`, `2/3`, `3/3`), a **✓** stays on the steps already re-run, a **…**
on the ones still queued, and the next-run bar says the same thing in
words. Clicking the counting ⟳ stops after the run in flight — the steps
after it are then left as they were, so a join there may not be re-pinned.
Clicking it again cancels the rest immediately; the take generating at that
moment is left on disk, unplaced.

Only chunks the plan placed can be regenerated this way — the button is
greyed, with the reason in its tooltip, on any other clip (a clip added by
hand has no audio anchor for the plan to key on) and on a bridge or closing
extend whose neighbour root is not on the timeline, because the pins are
built from those clips' latents. A neighbour that is missing from the strip
is simply not one of the cascade's steps.

What lands, step by step, is a new take for the same slot. The take it
replaces is swapped out of the sequence at the same position — its cut
overrides and per-join settings stay, they describe that place in the cut —
and then deleted from disk with its sidecar and conditioning cache.

Every step is checked before it is queued again: the **chunk plan must still
be the run mode** (a Run in another mode would not generate a chunk at all),
and the take that comes back must carry **this chunk's own audio anchor** —
the same number the plan reads. A take without a readable anchor (generated
against another soundtrack row, or a whole-timeline render that has no
timeline audio) is refused rather than placed, because placing it would
leave the plan reading that slot as empty while the take it replaced is
already gone. In either case the saved take is named, left off the timeline,
and the remaining steps are cancelled with a note saying which ones had
already been replaced.

One regeneration runs at a time: the ⟳ everywhere on the strip greys out
while it walks. It also wants the **queue to itself** — pressing ⟳ while a
run is generating or waiting says so instead of queueing behind it, because
a second run of the same chunk would compete with the first. The **auto
chunk plan** loop is stopped for you if it is armed but idle; if it is
generating a chunk right now, stop it first. Progress and the outcome are in
a toast, in the console (`[obvpm h3] chunk regenerate: step 2/3 …`), and in
the run bar.

The walk does not trust the browser's event stream for "is my run done" — it
watches the server's queue instead, so a dropped event or a reconnect cannot
leave the ⟳ greyed for ever. That is also why a step is only ever accepted
when its take carries **this chunk's own audio anchor**: that number, not the
request that produced it, is what identifies the chunk.

**Where the blame sits.** What a bridge actually delivers is its middle: its
head window is the previous root's tail and its tail window is the next
root's head (both trimmed as scaffolding). So wrong content at the *start or
end* of an even chunk is really the neighbouring root's — press that root's
⟳. Wrong content inside the gap, or a bridge whose own motion went bad, is
what the bridge's ⟳ fixes.

**A looping cut has one take outside the plan**: the loop take that closes
the ring (last clip back into the first). It is not a plan slot, so the
cascade does not re-run it — regenerate the shared root *and* re-make that
loop take through its own seam menu if its join was one of the ones the
regeneration changed.

## Audio row controls

- **place s** sets the audio anchor on the original timeline. **Shift-dragging
  the timeline waveform** changes this value at video-frame precision.
- **source start s** is the source-file time at that anchor. For example, `67`
  starts the initial take from 67 seconds into a song. A prepend can then
  use the earlier part of that same file.
- **duration s** limits the audio after the source offset. `0` uses the rest
  of the file. Before the beginning or after the end of the available
  source, the generation window is padded with encoded silence.
- **lip sync** controls audio denoise during sampling, default `0.5`.
  The model can resample the audio while producing mouth motion. The pack's
  Save and Trim and Save nodes always write the original waveform and
  store the supplied audio latent for later continuation. `0` holds the
  supplied audio latent throughout sampling.
- **cursor s** seeks to an exact time in the source file. Clicking or dragging
  either waveform also seeks, without changing the generation settings.
- **▶** plays or pauses from the cursor and resumes where you paused.
- **▶ selection** starts at **source start s** and stops automatically at the
  selected end. Pausing/resuming keeps that end boundary; seeking elsewhere
  returns to auditioning freely from the new cursor.

The lower **Source** waveform shows the entire file and highlights the selected
range in green. Drag either green edge to trim the range, or **Shift-drag** across
the source waveform to select a new one. The start and duration fields update
together. The yellow cursor appears on both waveforms; the upper waveform still
uses the video timeline's scale and shows the shaded next-generation region.

For example, set **source start s** to `30` and **duration s** to `8`, then click
**▶ selection** to audition seconds 30–38. Those values are also used for future
generation windows. They do not change the video duration: choose the Timeline's
video duration separately. If a generation extends past the available selection,
its audio is padded with silence. Preview controls do not queue a generation.

## Chunk and bridge timing

All generation ranges use the 24 fps H3 frame grid and the **resolved** pin
recipe, after source cuts and window snapping. An extension begins its raw
audio window inside the previous clip's overlap. A prepend includes the
destination overlap at its tail. A bridge includes both. The existing
handover/trim calculation removes the scaffolding from picture and sound
together, including soft arrival ramps.

Audio sample boundaries are calculated from absolute positions, avoiding
rounding drift across a chain of chunks. Saved takes record their source
audio coordinates in their sidecars. Inserting a prepend therefore keeps
the existing clips on their original part of the soundtrack; the audio row
adjusts its display to those saved coordinates. Changing the file, source
offset, placement or duration deliberately starts a new audio mapping.

For a bridge, both pinned sources must agree on the raw audio window. If
they do not, Apply Pins reports the required raw frame count and duration
before sampling. Adjust the gap or generation length to a legal H3 length.
Moving existing clips or cutting arbitrary amounts of speech cannot always
be joined by one continuous source-audio window. A wrap bridge to the start
of a non-looping soundtrack likewise cannot satisfy both audio anchors.

Existing clips keep the sound and mouth motion they were generated with;
adding an audio file affects subsequent generations. To maintain lip sync
through a whole sequence, start its generations with the intended track.
The upscale branch continues to use the saved audio latents as before.

Use the pack's Save or Trim and Save node for automatic original-audio
delivery. Third-party savers and latent transformations that discard extra
latent metadata require explicit source-audio wiring; they cannot recover
the original waveform from the denoised latent alone.
