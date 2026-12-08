"""RTX Video Super Resolution: the USDU mode's pixel upscaler.

The engine itself is NVIDIA's closed-source ``nvidia-vfx`` package (module
``nvvfx``), which cannot be vendored -- it ships the binary VSR runtime. The
calls below are adapted from the ``execute()`` path of
``Nvidia_RTX_Nodes_ComfyUI/__init__.py`` (Apache-2.0, Comfy-Org), so this pack
does NOT need that custom node pack installed: only ``pip install nvidia-vfx``.

Adapted (see THIRD_PARTY_NOTICES.md): the node schema, the dynamic
``resize_type`` combo and the target-dimension mode are dropped (this pack
always knows its target size); the output stays on the CPU so upscaled frames
never occupy VRAM while the diffusion pass runs; and every failure prints an
actionable message to the terminal.

MISSING DEPENDENCY IS LOUD ON PURPOSE. Without ``nvidia-vfx`` the VSR engine
cannot run at all, so a silent fallback would quietly change the output. The
node fails immediately, before any decode or sampling work, and the reason is
printed to stderr as well as logged -- ComfyUI's own traceback is easy to
miss when the queue is scrolling.
"""

import importlib
import importlib.util
import logging
import sys

_LOG = logging.getLogger("obvpm.h3")

_PIP_PACKAGE = "nvidia-vfx"
_MODULE = "nvvfx"

QUALITIES = ("LOW", "MEDIUM", "HIGH", "ULTRA")
DEFAULT_QUALITY = "MEDIUM"

# Same batching budget as the RTX node: frames are grouped so one batch of
# outputs stays under this many pixels. The SDK runs one frame at a time
# internally, so this only bounds the tensor copies.
MAX_PIXELS = 1024 * 1024 * 16

MAX_SIDE = 8192
SIZE_STEP = 8

_INSTALL_HINT = """\
[obvpm.h3] ERROR: RTX Video Super Resolution cannot run -- the `nvidia-vfx`
package (module `nvvfx`) is not installed in this ComfyUI's Python, and the
H3 USDU Joint Refine node needs it for the upscaler step.

  Install it with the SAME Python that runs ComfyUI:
    Windows portable :  python_embeded\\python.exe -m pip install nvidia-vfx
    venv / conda     :  python -m pip install nvidia-vfx
    (ComfyUI-Manager :  Manager -> Custom Nodes Manager -> install the
                        missing requirement shown for comfyui-obvpm-timeline)

  Then restart ComfyUI. It needs an NVIDIA RTX GPU and a current driver.
  If you do not have an RTX card, set upscale_by to 1.0 on the node and the
  USDU mode will refine at the timeline's own resolution without VSR.
"""

_FAILED_HINT = """\
[obvpm.h3] ERROR: RTX Video Super Resolution is installed but its engine
could not start: %s

  `nvidia-vfx` is present, so this is usually the driver or the GPU: update
  the NVIDIA driver and check that this machine has an RTX card. Then restart
  ComfyUI. The USDU node cannot fall back automatically -- set upscale_by to
  1.0 to refine without VSR instead.
"""

_WARNED = False


def _tell(message):
    """Log it and put it on the terminal; a failed node must be readable."""
    _LOG.error(message)
    try:
        print(message, file=sys.stderr, flush=True)
    except Exception:  # a wrapped stream is not worth failing over
        pass


def available():
    """True when the engine module can be found -- no import, no init."""
    try:
        return importlib.util.find_spec(_MODULE) is not None
    except Exception:
        # find_spec can raise on a half-installed package; treat as missing
        # and let the real import report the detail when a run needs it.
        return False


def startup_warning():
    """One console line at pack load when VSR cannot work, once per process.

    Called from the pack's __init__; the node itself stays registered either
    way, so a graph that does not use it is unaffected.
    """
    global _WARNED
    if _WARNED:
        return
    _WARNED = True
    if not available():
        _LOG.warning(
            "[obvpm.h3] nvidia-vfx is not installed -- the USDU refine's RTX "
            "Video Super Resolution upscaler will be unavailable until it is. "
            "Install with: python -m pip install nvidia-vfx (use the Python "
            "that runs ComfyUI), then restart. Set upscale_by to 1.0 on "
            "H3 USDU Joint Refine to refine without VSR.")


def target_size(width, height, upscale_by):
    """The exact pixel target for a factor, on the VSR 8-pixel grid."""
    factor = float(upscale_by)
    if factor <= 0.0:
        raise ValueError("upscale_by must be positive, got %r" % (upscale_by,))
    w = max(SIZE_STEP, int(round(int(width) * factor)))
    h = max(SIZE_STEP, int(round(int(height) * factor)))
    w = int(round(w / float(SIZE_STEP))) * SIZE_STEP
    h = int(round(h / float(SIZE_STEP))) * SIZE_STEP
    return w, h


def _import_engine():
    try:
        return importlib.import_module(_MODULE)
    except ImportError as exc:
        _tell(_INSTALL_HINT)
        raise RuntimeError(
            "RTX Video Super Resolution needs the `nvidia-vfx` package, which "
            "is not installed in this ComfyUI's Python. Install it with "
            "`pip install nvidia-vfx` in that Python, then restart ComfyUI. "
            "Set upscale_by to 1.0 to refine without VSR."
        ) from exc
    except Exception as exc:  # installed but broken (driver, DLL, GPU)
        _tell(_FAILED_HINT % (exc,))
        raise RuntimeError(
            "RTX Video Super Resolution is installed but could not start: %s. "
            "Update the NVIDIA driver / check the RTX GPU, then restart. Set "
            "upscale_by to 1.0 to refine without VSR." % (exc,)
        ) from exc


def _quality(engine, quality):
    table = {
        "LOW": engine.effects.QualityLevel.LOW,
        "MEDIUM": engine.effects.QualityLevel.MEDIUM,
        "HIGH": engine.effects.QualityLevel.HIGH,
        "ULTRA": engine.effects.QualityLevel.ULTRA,
    }
    return table.get(str(quality).upper(), table["MEDIUM"])


def upscale(frames, width, height, quality=DEFAULT_QUALITY):
    """Upscale an IMAGE batch [T, H, W, 3] to (width, height) with RTX VSR.

    One frame at a time through the SDK (its own batching rule is kept: the
    frame group is bounded by MAX_PIXELS), output float32 on the CPU.
    """
    import torch

    if frames is None:
        raise ValueError("rtx_vsr.upscale: no frames to upscale")
    if frames.ndim != 4:
        raise ValueError("rtx_vsr.upscale: expected [T, H, W, 3], got %s"
                         % (tuple(frames.shape),))
    if width % SIZE_STEP or height % SIZE_STEP:
        raise ValueError("rtx_vsr.upscale: target %dx%d is not on the %d-pixel "
                         "grid" % (width, height, SIZE_STEP))
    if width > MAX_SIDE or height > MAX_SIDE:
        raise ValueError("rtx_vsr.upscale: target %dx%d exceeds the %d-pixel "
                         "limit" % (width, height, MAX_SIDE))

    engine = _import_engine()
    try:
        level = _quality(engine, quality)
        count = int(frames.shape[0])
        out = torch.empty((count, int(height), int(width), int(frames.shape[3])),
                          dtype=torch.float32, device="cpu")
        budget = max(1, MAX_PIXELS // max(1, int(width) * int(height)))
        with engine.VideoSuperRes(level) as sr:
            sr.output_width = int(width)
            sr.output_height = int(height)
            sr.load()
            for start in range(0, count, budget):
                group = frames[start:start + budget].float()
                for i in range(group.shape[0]):
                    frame = group[i].permute(2, 0, 1).contiguous().cuda()
                    dlpack = sr.run(frame).image
                    decoded = torch.from_dlpack(dlpack).movedim(0, -1)
                    out[start + i] = decoded.to(device="cpu", dtype=torch.float32)
        return out
    except RuntimeError as exc:
        message = str(exc)
        if "nvidia-vfx" in message or "`nvidia-vfx`" in message:
            raise
        _tell(_FAILED_HINT % (exc,))
        raise RuntimeError(
            "RTX Video Super Resolution failed while running: %s. Update the "
            "NVIDIA driver / check the GPU, or set upscale_by to 1.0 to refine "
            "without VSR." % (exc,)
        ) from exc
