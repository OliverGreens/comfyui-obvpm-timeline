# Third-party notices

This pack's own code is licensed under **GPL-3.0** (see `LICENSE`).
Some third-party code **is** vendored now -- the Ultimate SD Upscale tile
engine (GPL-3.0) and a small Apache-2.0 wrapper around NVIDIA's RTX Video
Super Resolution engine -- and the sections below say exactly what, whose
it is, and what was changed. The rest credits projects whose published
findings and designs informed this pack without any code being copied.

## Ultimate SD Upscale engine (GPL-3.0) -- VENDORED

`obvpm_usdu/` is a vendored copy of
[ComfyUI_UltimateSDUpscaleGuider_H3](https://github.com/lisitskyaa/ComfyUI_UltimateSDUpscaleGuider_H3)
by lisitskyaa (GPL-3.0), itself a fork of
[ComfyUI_UltimateSDUpscaleGuider](https://github.com/Blakeem/ComfyUI_UltimateSDUpscaleGuider)
by Blakeem (GPL-3.0), itself a fork of
[ssitu/ComfyUI_UltimateSDUpscale](https://github.com/ssitu/ComfyUI_UltimateSDUpscale),
which vendors and patches
[Coyote-A/ultimate-upscale-for-automatic1111](https://github.com/Coyote-A/ultimate-upscale-for-automatic1111)
(GPL-3.0; its `scripts/ultimate-upscale.py` is included under
`obvpm_usdu/repositories/ultimate_sd_upscale/`, with its own `LICENSE`).

**What was changed** (and nothing else): the A1111-style absolute imports
were rewritten to package-relative ones so the engine loads as a normal
subpackage; the unused `torchvision` import was dropped; the gradio UI
helpers of the vendored Automatic1111 script are stubbed out (they are
never called); and a vendoring banner was added to every file. The tile
loop, the compositing, the overlap modes, the H3 start-latent tile-V2V
path and the node classes themselves are unchanged. The node classes are
**not registered** in this pack's node list -- the timeline's H3 USDU
Joint Refine drives them, and registering them would shadow the standalone
pack.

The vendored GPL-3.0 code is compatible with this pack's own GPL-3.0
license; the combined work remains GPL-3.0.

## NVIDIA RTX Video Super Resolution (Apache-2.0 wrapper) -- VENDORED

`rtx_vsr.py` adapts the `execute()` path of
[Comfy-Org/Nvidia_RTX_Nodes_ComfyUI](https://github.com/Comfy-Org/Nvidia_RTX_Nodes_ComfyUI)
(Apache License 2.0; the full text is in
`licenses/NVIDIA_RTX_Nodes_ComfyUI.LICENSE`).

**What was changed**: the ComfyUI node schema, the `resize_type` dynamic
combo and the target-dimensions mode are not copied; the engine call,
the quality mapping, the 8-pixel size rounding and the 16-megapixel batch
budget are kept; the output is kept on the CPU rather than the input
device; and every missing-engine or engine-start failure now prints an
actionable message to the terminal before raising. The file carries its
own attribution header. Apache-2.0 is compatible with this pack's
GPL-3.0 license.

**Runtime dependency, not vendored:** the engine itself is NVIDIA's
closed-source `nvidia-vfx` Python package (module `nvvfx`), which ships
the binary VSR runtime and cannot be redistributed here. Install it with
`pip install nvidia-vfx`; it needs an NVIDIA RTX GPU and a current driver.
Without it the USDU node still loads, prints the install command when a
run needs the engine, and can refine without VSR at `upscale_by = 1`.

## ComfyUI-H3-Motion-Context

Copyright (C) 2026 NikoDemon80
https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context

The first pack to generalize H3 keyframe anchoring to arbitrary
positions (a capability ComfyUI core has since merged natively, PR
#15439, which this pack now uses directly). Mechanism findings from
that project informed the pins design: tail slicing soundness rules,
audio window end-alignment on the shared timeline, and trim behavior.

## ComfyUI-MiniMaxH3-Contex-Loop (GPL-3.0)

Copyright (C) 2026 NikoDemon80
https://github.com/NikoDemon80/ComfyUI-MiniMaxH3-Contex-Loop

An earlier upscale loop in this pack found its body by reachability
between an opening and a closing node and re-expanded it per iteration,
the traversal that pack's `chain_nodes.py` uses (itself after Ethanfel's
SxCP loop nodes in ComfyUI-Prompt-Builder); it was retired on
2026-09-14 when the joint refine began rendering the timeline as one
video. That pack's Drift-Control AV rule was also implemented here for
per-clip refines and retired when the joint refine replaced them. No
code is vendored.

## ComfyUI-MMH3Tools (MIT)

Copyright (c) ckinpdx
https://github.com/ckinpdx/ComfyUI-MMH3Tools

No code vendored verbatim; the following designs and findings are
adopted here (primarily `frames.py`), with thanks:

- The off-grid-safe `frame_at_latent` general inverse over the
  (1,4,4,4,4) frame-per-token cycle.
- The cumulative-total ("boundary difference") audio arithmetic rule and
  its rationale (round(frames/24*40) does not distribute over addition).
- The trim-dilemma rationale (latent-domain concatenation is unsound),
  which is why trimming here happens on decoded frames.

## Comfyui-MMH3-UltimateUpscale (MIT)

Copyright (c) 2026 bbaudio-2025
https://github.com/bbaudio-2025/Comfyui-MMH3-UltimateUpscale

A sequential chunked upscale-and-refine for H3. No code is vendored. It
served as the control in the 2026-09-08 investigation recorded in
`docs/joint-refine-investigation.md`: refining the same pair of clips
with the same conditioning and seed, it hallucinated on our
whole-timeline upscaled prior and was clean with its own per-chunk
upscale, which is what located the fault in the upscaling stage. Its
temporal-chunk + per-tile-sampling shape also informed the USDU mode's
window schedule (which reuses this pack's own H3 Context Windowing
helpers instead of that pack's code).
