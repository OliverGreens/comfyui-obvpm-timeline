# comfyui-obvpm-timeline

This fork adds **custom audio for lip-sync generation** to the original obvpm timeline. See [what changed](#custom-audio-in-this-fork) and [how to use it](#using-custom-audio).

A MiniMax H3 ComfyUI workflow and nodes that allow generating, extending, prepending, bridging and editing videos in an easy to use UI.

The timeline node is like a mini video editor.

And it also supports creating seamless looping videos.

<img src="assets/timeline-node.png" title="" alt="The Timeline node: three clips on the timeline, with the first one set to be prepended" width="804">

## Custom audio in this fork

- **Audio row below the video timeline:** upload or drop one soundtrack, seek with a visible audio cursor, select a source range, and audition that range before generating.
- **Audio conditioning for lip sync:** the matching source audio is encoded into H3's audio latent during generation. The pack's Save / Trim and Save nodes write the original waveform into the saved video.
- **Automatic chunk timing:** generate, extend, prepend, and bridge operations select their own audio start time and duration from the actual video frame range. Pinned overlaps are included, and picture and sound are trimmed together at the joins.
- **Audio output for transcription:** Timeline's new **chunk_audio** output provides the exact waveform used for the upcoming chunk, including its overlaps, so an ASR model can transcribe it before the video prompt is encoded.
- **Chunk plan (odd-first generation):** with a soundtrack loaded, the Timeline splits it into chunks and emits one planned run per Queue: independent first-pass roots (the odd chunks 1, 3, 5, …) and single-pass bridges (the even chunks 2, 4, …) pinned by both neighbours, run interleaved — 1, 3, 2, 5, 4, 7, 6… — each bridge right after the root that completes its pair. The schedule normally ends on an odd root; when the soundtrack ends inside the last bridge's window it closes on that even chunk instead — a one-pin **closing extend** — so it never generates a final chunk of silence. Every frame is sampled exactly once, so long narrations no longer degrade with each extension. See [chunk plan](docs/custom-audio.md#chunk-plan-odd-first-generation).
- **Auto Chunk Plan (one click, the whole plan):** with the chunk plan on, the button in the Timeline's bottom-right corner queues the next chunk, puts the take the run saves straight onto the timeline, and queues the next one — looping until every chunk of the plan is placed. No preview to watch and no button to press between chunks. It greys out while the chunk plan is off or a refine mode (upscale or USDU) is selected.
- **Regenerate a chunk:** every chunk of the plan carries a **⟳** under its **✕** on the strip. An **even** chunk (a bridge) is rebuilt in one run from the same two roots, so both joins stay exact. An **odd** chunk (a root) is rebuilt fresh and then the bridge(s) that were generated from it are re-run pinned to the new take — 2 or 3 runs, counted on the strip as `1/3 · 2/3 · 3/3` — which is what keeps a fixed root's joins consistent and stops a bad lip-sync at its tail from carrying into the next chunk. See [regenerating a chunk](docs/custom-audio.md#regenerating-a-chunk).
- **Existing workflows remain supported:** removing the custom track restores generated-audio behavior. The original four Timeline output sockets keep their positions.

## Updates

### Fork: USDU upscale mode

- Added a second upscale method to the Timeline: the **USDU** run mode. One Run refines the whole sequence in temporal windows through Ultimate SD Upscale's tile-V2V (the "No Upscale + Guider" node, **vendored** into this pack), each window sampling under the prompt and references of the clip that owns it, with the previous window's already-refined frames as motion context and a crossfade over the overlap. RTX Video Super Resolution provides the pixel upscale (Lanczos below 1x).
- The toolbar's three run modes are now a radio: **chunk plan / upscale / USDU**, one at a time. The shared `upscaling` output stays true in both refine modes so existing gates keep working; a new **usdu** output says which one.
- Added **H3 Refine Mode Gate** and **H3 USDU Joint Refine**, plus the vendored engine and its Apache-2.0 RTX wrapper. `nvidia-vfx` (NVIDIA's VSR runtime) is the only extra install, and only for USDU with `upscale_by > 1`.
- `workflows/h3_obvpm_timeline_r2v_oliver_USDU_nonAPI.json` ships with the USDU branch wired: gates, its own scheduler/sampler/sigma-shift, and the per-clip `.cond` input for the render's sidecar.

### Fork: custom audio

- Added custom-audio conditioning, waveform controls, and the **chunk_audio** output.
- Added the **chunk plan** toggle, the **bridge window** setting, and the **root_generation** and **plan_status** outputs for drift-free long audio-driven generations. **root_generation** (BOOLEAN) is **true** when the run about to happen is a root (odd chunk — or no plan at all) and **false** when it is an even chunk — a bridge, or the one-pin **closing extend** that ends a plan whose soundtrack runs out inside the last bridge — so the prompt can branch on the role with no math.
- Added **auto chunk plan**: the Timeline's bottom-right corner button runs the whole plan by itself — queue the chunk, take the run's save straight onto the timeline, queue the next — until the plan is complete. Clickable only while the chunk plan owns the next run (chunk plan on, upscale off, a chunk left); greyed out otherwise. Result Previews skip the preview build for takes the loop is accepting, so nothing is rendered that nobody watches.
- Added **per-chunk regeneration**: every chunk of the plan now carries a **⟳** under its **✕** on the strip. An even chunk is rebuilt in one run from the same two pin windows (joins exact, neighbours untouched). An odd chunk is rebuilt fresh and then the bridge(s) generated from it are re-run pinned to the new take — 2–3 runs, counted as `1/3 · 2/3 · 3/3` on the strip — so a fixed root's joins stay consistent and a bad lip-sync at its tail stops there instead of carrying into the next chunk. Each step's take is swapped into the sequence and the one it replaced is deleted. Driven by the new hidden `chunk_pick` widget, so the server re-derives each slot's own recipe from the timeline it already reads; a workflow saved with a stale value ignores it rather than failing.
- Fixed bridges generating 50–60% slower than roots: the arrival's steering row now covers only the join-facing edge of the bridge window instead of the whole window, so it adds far fewer conditioning tokens to the generation's attention. The mask still holds the whole window — seam exactness is unchanged.
- Updated the included timeline workflow with audio-to-ASR prompt wiring and generation mode enabled for an empty timeline.

### 0.1.0 (2026-09-21)

- First release.

## Watch the Tutorial

The best way to learn how to use the Timeline and workflow is by watching the YouTube tutorial video:

[![Watch the tutorial on YouTube](https://img.youtube.com/vi/kqP09NfJXaQ/hqdefault.jpg)](https://youtu.be/kqP09NfJXaQ)

**Watch on YouTube: [https://youtu.be/kqP09NfJXaQ](https://youtu.be/kqP09NfJXaQ)**

## Features

The main node is the **Timeline** node: the clips you generate are placed on it, and it is where you arrange, cut and preview them, and pick which clip the next generation continues from.

Generate a clip, see if you like it, add it to the timeline, then extend from it. Any part you don't like can be redone later.

Every generated clip is saved together with a motion context file (`.mctx`) that holds its latents. Extensions continue from those original latents using latent masks, not from re-encoded pixels, so there are no lighting changes or flickers at the joins. And because the files sit next to the clips, a clip can still be extended at full quality days or months later.

**Generating**

- **Extend** a clip seamlessly.
- **Prepend**: generate what happens *before* a clip
- **Bridge**: generate what happens between the end of one clip and the beginning of another. This lets you redo any section of the video, and bridging onto a fresh generation brings the quality back if it has drifted.
- **Loop**: bridge the last clip back to the first clip to make a seamless looping video.
- **Extend from a cut**: if a clip ends badly, cut off the bad part and extend from the good part. Snap cuts keeps cuts on the latent frame grid.
- Clips that have no motion context (external clips, clips from other workflows) can be extended too, with seam improvements applied automatically.
- **Result preview**: plays each new clip joined to its neighbours and rates how seamless the join is. From there you add it to the timeline, delete it or dismiss it.
- **Model preview override**: Integrated into the result preview. Lets you quickly see if a generation is going wrong.

**Timeline**

- **Custom audio for lip sync**: upload or drop a soundtrack onto the audio row below the video strip. Generation, extension, prepending and bridges automatically encode the matching audio window, including pinned overlap. See [custom audio setup and timing](docs/custom-audio.md).
- **Chunk plan**: with a soundtrack, one toggle turns long audio into a queue of drift-free runs — independent roots and single-pass bridges interleaved (1, 3, 2, 5, 4, 7, 6…), each frame sampled once; when the audio ends inside the last bridge the plan closes on the even one-pin **closing extend** instead of a final root over silence. The strip leaves a bridge-sized hole between roots and marks in purple exactly where the next chunk lands. Any chunk can be regenerated afterwards from the **⟳** under its **✕**: 1 run for an even chunk, and for an odd one the root plus the bridges generated from it, counted on the strip. See [chunk plan](docs/custom-audio.md#chunk-plan-odd-first-generation).
- **Mini Video Editor**: Drag in clips from anywhere, reorder them by dragging, trim the ends, cut left / cut right at the playhead, undo cuts, and open gaps.
- **Quick preview**: plays through the clips right away. **Full preview** assembles them into a single video file, losslessly where possible. **Export** saves the finished video.
- **Load Settings, Prompts from Clips**: restores the prompt, seed, settings and references that a clip was generated with, so you don't have to keep track of them yourself.
- **Swap takes**: Swap between previous takes generated for the same extension, so you can go back to them and swap between them on the timeline.
- The sequence is also available as text, for copying a timeline into another workflow.

**Upscaling**

- A latent upscale and refine of the **whole sequence in one pass**, so details stay consistent across the joins and the result is still seamless.
- Sampling is done in windows, so long or high resolution videos still fit in VRAM.
- Generate at low resolution for fast iteration, then upscale once at the end. This is optional, you can also generate the first pass at final quality.
- Each clip's conditioning is saved with it, so the upscale uses the same references the clip was generated with.
- **Two refine methods, one toolbar choice.** The **upscale** toggle runs the joint latent refine above. The **USDU** toggle beside it runs the same pass in *pixel* space instead: RTX Video Super Resolution raises the resolution, then Ultimate SD Upscale's tile-V2V resamples each temporal window under the prompt and references of the clip that owns it, with the previous window's output carried in as motion context. It is the option for detail a tile pass does well (faces, hair, texture), at the price of a visible step at clip boundaries. Its VRAM knobs are the same kind as the joint refine's: `window_seconds` and `tile_width`/`tile_height` (and `upscale_by`).
- The three run modes on the toolbar -- **chunk plan**, **upscale**, **USDU** -- are exclusive: selecting one switches the other two off, and the next-run bar says what the Run will do.

**Workflow**

- Organized for fast and easy use. All inputs are in one area. No pan all over the workflow to change things.
- **Settings Presets**: Allows you to save frequently used settings such as steps, turbo, and sampling settings and control them in one place
- Up to four image references, plus video and audio references. (More can be added)

## Dependencies

The **workflows** use these custom node packs, so install them too (ComfyUI Manager's *Install Missing Custom Nodes* finds them):

| Custom node pack                                                                                       | Used for                                                             |
| ------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------- |
| [comfyui-obvpm](https://github.com/chanon/comfyui-obvpm)                                               | Bundles, Settings Presets, switches and gates, Load Images & Compose |
| [ComfyUI-KJNodes](https://github.com/kijai/ComfyUI-KJNodes)                                            | Set / Get nodes, model preview override, Sage attention patch        |
| [Comfyui_Minimax_h3_latent_Upscaler](https://github.com/LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler) | The latent upscaler used by the upscale pass                         |
| [ComfyUI-MiniMax-H3-Turbo](https://github.com/Larryvrh/ComfyUI-MiniMax-H3-Turbo)                       | Turbo LoRA loader for larryvrh turbo                                 |
| [ComfyUI-Spectrum-MiniMax-H3](https://github.com/xmarre/ComfyUI-Spectrum-MiniMax-H3)                   | Spectrum acceleration                                                |
| [rgthree-comfy](https://github.com/rgthree/rgthree-comfy)                                              | Power Lora Loader                                                    |

The MiniMax H3 nodes themselves are part of ComfyUI.

**Only for the USDU mode (RTX Video Super Resolution):** install NVIDIA's VSR
engine with the Python that runs ComfyUI —
`python_embeded\python.exe -m pip install nvidia-vfx` on the portable build, or
`python -m pip install nvidia-vfx` inside your venv/conda env. It needs an
NVIDIA RTX GPU and a current driver. Nothing else is required: the Ultimate SD
Upscale engine is vendored into this pack, and the node still loads without
`nvidia-vfx` — it prints the install command to the terminal when a run needs
the engine, and `upscale_by = 1` refines without VSR at all.

## Installation

Clone (or copy) this folder into `ComfyUI/custom_nodes`:

```
cd ComfyUI/custom_nodes
git clone https://github.com/omegasrsw/comfyui-obvpm-timeline.git
```

Restart ComfyUI. No extra Python dependencies are required for generation or
the joint refine; the USDU mode's pixel upscaler needs
`pip install nvidia-vfx` (see [Dependencies](#dependencies)). A ComfyUI from
2026-08-13 or later is needed.

If you already installed this fork, run `git pull` inside its folder, restart ComfyUI, and hard-refresh the browser with **Ctrl+F5**. Keep only one installed copy of the timeline pack.

## Using custom audio

1. Open the [included timeline workflow](workflows/h3_obvpm_timeline_r2v_v0.1.1-004.json). Use ComfyUI Manager's **Install Missing Custom Nodes** for any missing nodes. Its prompt branch uses Qwen3-ASR and LM Studio nodes; configure their models and your LM Studio connection, or replace that branch with your own ASR and prompt setup.
2. On **H3 MCtx Timeline**, leave **upscaling** off when generating your first clip. Upscaling requires an existing sequence.
3. Click **+ audio** below the video timeline, or drop your audio file onto that row. Upload your own file even if the example workflow shows a saved filename: workflow JSON stores the track settings, not the audio file itself.
4. Set the audio controls below, then choose your video duration and prompt. Keep Timeline's **length** output connected to the generation latent's length so audio and video use the same actual frame count.
5. Generate and add the result to the timeline. Select an extension, prepend, or bridge as usual; the corresponding audio window is calculated automatically for each run. Keep the intended soundtrack selected across takes.

| Audio control | What it does |
| --- | --- |
| **place s** | Places the audio anchor on the original timeline. You can also **Shift-drag the timeline waveform**. |
| **source start s** | Selects the source-file time at that anchor. For example, `30` starts the initial take at 30 seconds into the file, leaving earlier audio available for prepends. |
| **duration s** | Limits the source duration after the offset; `0` uses the rest of the file. Windows outside the available source are padded with silence. |
| **lip sync** | Sets audio denoise during sampling; default `0.5`. `0` holds the supplied audio latent fixed. The pack's saver still delivers the original waveform. |
| **cursor s / ▶** | Seeks to an exact source time / plays or pauses from the cursor without restarting. |
| **▶ selection** | Plays from the selected source start and automatically stops at the selected end. |
| **×** | Removes the custom track. |

Click or drag on either waveform to seek. The lower **Source** waveform shows the whole file: drag its green selection edges, or **Shift-drag** across it to select a new range. The **source start s** and **duration s** fields update to match. For example, set start to `30` and duration to `8`, then click **▶ selection** to check seconds 30–38. Use **▶** to pause/resume that preview; seeking elsewhere lets you audition from the new cursor.

Seeking only changes the preview cursor. Changing the selection changes the audio used for future generations. The selected audio duration does not change the video generation duration; set the Timeline's video duration separately.

### Wiring another workflow

The included workflow already connects the audio-conditioning path. For your own workflow, connect:

- Timeline **pin_specs** → **H3 MCtx Apply Pins** → **pin_specs**.
- H3 audio VAE → Apply Pins **audio_vae**.
- Apply Pins **latent** → generation sampler's latent input, and **conditioning** → its guider.
- Sampler output → **H3 MCtx Trim and Save Video** **samples**, with decoded images and Apply Pins **pins** connected as usual.

Apply Pins crops and encodes the source audio automatically; no separate manual audio-crop or audio-encode chain is needed. Use this pack's Save or Trim and Save node to preserve the original soundtrack in the output.

### Use the chunk transcript in your prompt

Connect **Timeline → chunk_audio** to your ASR node's **audio** input, then insert its transcript into the video prompt before text conditioning. For example, combine your scene description with `The speaker says: <ASR transcript>`.

The output contains the full upcoming generation window, including head/tail context and both bridge overlaps. It is available before Apply Pins and uses the same waveform that will be encoded, so this wiring does not create a dependency cycle. ASR timestamps start at the beginning of that raw chunk.

**Bypass the ASR branch when no custom track is selected or when upscaling:** `chunk_audio` is `None` in those modes.

### Avoid drift on long audio: the chunk plan

Chained extensions re-sample the previous clip's tail on every pass, so each extension in a long chain adds a little colour and sharpness drift. Turn on **chunk plan** (with a soundtrack selected) and the Timeline instead splits the audio into chunks and emits the next planned run on every Queue: the **odd chunks** are independent first-pass generations with no pin at all, the **even chunks** are each a single bridge pass pinned by both neighbours (except the closing extend that can end the plan), and the two roles run **interleaved** — 1, 3, 2, 5, 4, 7, 6, 9, 8… — so a bridge runs as soon as both of its roots exist and the timeline closes each gap right after opening it. Every frame is sampled exactly once, so quality no longer depends on how many runs the video needed. The **root_generation** BOOLEAN output (right under **chunk_audio**) is **true** when this run generates a root (an odd chunk — or no chunk is planned at all, which is an ordinary root-like take) and **false** when it generates an even chunk — a bridge, or the closing extend — so a simple boolean gate can swap the prompt per role with no math; the **plan_status** string output explains the plan and which chunk runs next; the video **duration** sets the chunk length, and **bridge window** the overlap each bridge borrows. Keep the same reference image and a consistent prompt across the runs. See [chunk plan](docs/custom-audio.md#chunk-plan-odd-first-generation) for the full mechanics.

**When the soundtrack ends inside the last bridge,** the plan normally would place a final root there with at most the bridge window's worth of new audio and fill the rest of its chunk with silence. It omits that root instead: the last bridge becomes a one-pin **closing extend** — a masked extend of the last root's tail, with no right neighbour — cut to the smallest legal run that covers the remaining audio. The schedule then has an even number of runs (2 × roots) and ends on that even chunk, with every frame still sampled once. When the audio genuinely ends inside the final root, that root is still needed: it is shortened by the usual rule (5 s, needed + 1 s, or the full chunk) and the plan still ends odd.

### Run the whole plan in one click: auto chunk plan

A plan is a schedule for N runs, and without the loop that means N trips through the same three steps: Queue, watch the Result Preview, press **+ add to timeline**. For a planned chunk the answer to "is this one good enough?" is already known — the run either filled a slot of the schedule or it did not — so the **auto chunk plan** button in the Timeline's bottom-right corner answers it for you. One click: it queues the next chunk, takes the take the run saves straight onto the timeline (a root lands past the last root with a bridge-sized hole left between them, a bridge drops into its hole, the closing extend lands right after the last root, exactly as **+ add** would place them), and queues the next chunk — until every chunk of the plan is placed.

The button is only clickable while the plan owns the next run: **chunk plan** on, **upscale** off, and a chunk actually left. Otherwise it greys out and its tooltip says which of those to change. While it runs it shows the plan's progress (`auto ▸ 3/9`); click it again to stop after the chunk generating now — that take is still added, and nothing further is queued. The loop also stops by itself when the plan is complete, when a run fails, when the take fills no new slot of the plan, or when you switch chunk plan or upscale mid-run. It never survives a workflow load: a loop that resumed on its own would queue a generation the moment the graph opened.

Between chunks nothing is watched, so the Result Preview skips the preview build for these takes and says the take was auto-added; its seam verdicts still come from the take's sidecar, and the timeline itself plays the cut. Review anything afterwards on the strip, or switch the loop off and work take by take as before.

The loop leans on the same two wiring facts **+ add to timeline** already does: an **H3 MCtx Result Preview** wired to the Save node's `path` (that is how the loop learns which take the run saved), and a Timeline **base_folder** that is the folder those takes are saved to — or empty, meaning any folder. When a take lands elsewhere it stops after the first chunk and names both the folder it expected and the clips it saw.

When the loop ends for any reason the button keeps the answer: `auto ✓ 3/3` when the plan ran out of chunks, `auto ✗ stopped` otherwise, with the last thing that happened in its tooltip. Every step is in the browser console too (`[obvpm h3] auto chunk plan: queueing … / claimed … / stopped: …`), and `obvpmAutoDiag()` prints one row per Timeline — armed or not — with the plan it read, the takes it saw and refused, and the sequence it is placing into.

### Regenerate a chunk

A plan that ran while you were away can come back with a bad chunk — a bridge that invented a face, a root whose lip-sync drifted. The plan cannot repair it: re-running skips every slot that already has a take, and a manual pin is the wrong tool, because a pin makes a *continuation* rather than the thing the plan generated.

So every chunk carries its own **⟳**, directly under its **✕**. The two roles are different operations, and the button is honest about which one it will start:

**An even chunk (bridge, closing extend) is a pure consumer — one run.** Its pins are the roots around it and nothing is generated *from* it, so rebuilding it with the same two pin windows is the complete fix: the neighbouring takes are untouched, so both joins come back measured-seamless by construction.

**An odd chunk (root) is a producer — 2 or 3 runs.** The bridge after it starts from a hard masked hold of the root's tail (which is why a bad lip-sync at the end of a root carries into the next chunk), and the bridge before it was generated as an arrival into its head. So the root is rebuilt **fresh** — no pin, the reference and the prompt, on its own audio slot — and then every neighbour that consumed it is re-run pinned to the new take: the bridge after it, then the bridge before it. At the strip's ends there is only one neighbour, so it is two runs.

The strip counts the walk: the ⟳ of the chunk generating now shows `1/3`, `2/3`, `3/3`, a **✓** stays on the steps already re-run, a **…** on the ones still queued, and the next-run bar says it in words. Click that counting ⟳ to stop after the run in flight (the remaining steps are then left as they were, so a join there may not be re-pinned); click it again to cancel the rest immediately.

Each step's new take is swapped into the sequence at the same position — its cut overrides and join settings stay with that place in the cut — and the take it replaced is deleted from disk. Before every step is re-queued the run mode is checked (a Run in upscale/USDU mode would not generate a chunk), and the take that comes back must carry this chunk's own audio anchor: a take without one, or with a different one, is left off the timeline and named instead of being placed, and the remaining steps are cancelled with a note naming what was already replaced. Where to click for which symptom (and why the ends of an even chunk are really the neighbouring root's) is described in [regenerating a chunk](docs/custom-audio.md#regenerating-a-chunk).

### Timing and existing clips

Adding or changing a track affects future generations; it does not redo existing clips' sound or mouth motion. Uploaded audio is stored in `ComfyUI/input/timeline_audio`; copy that file too when moving a workflow to another machine.

Extensions include the previous clip's overlap, prepends include the destination overlap, and bridges include both. Saved audio coordinates keep existing takes aligned when prepending. A bridge must match both source clips' audio positions: if it reports incompatible timing, adjust the gap or generation length to the legal H3 length indicated by the error. A non-looping soundtrack cannot automatically wrap into an audio loop.

See [custom audio setup and timing](docs/custom-audio.md) for the full details, including source offsets, bridge alignment, and third-party savers.

## Workflow

The workflow is available in this fork's [workflows](workflows) folder.

## Other Notes

Every node in this pack is listed with **(obvpm)** after its name, so
searching the node menu for `obvpm` finds all of them. The names used
throughout this documentation leave that suffix off.

**AI Generated docs:**

**[docs/h3.md](docs/h3.md)** 
**[docs/h3-nodes.md](docs/h3-nodes.md)**

## License

[GPL-3.0](LICENSE). See
[THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md) for acknowledgments.
