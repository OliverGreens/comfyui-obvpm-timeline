"""Vendored Ultimate SD Upscale tile engine (the H3 guider fork).

Vendored verbatim from ComfyUI_UltimateSDUpscaleGuider_H3 (GPL-3.0), which is
Blakeem's guider fork of ssitu/ComfyUI_UltimateSDUpscale, which vendors
Coyote-A's ultimate-upscale-for-automatic1111 script. Only the imports were
adapted to package-relative form, and the gradio UI helpers (never called
here) are stubbed out. See THIRD_PARTY_NOTICES.md.

The pack does NOT register these as ComfyUI nodes: the timeline's
H3 USDU Joint Refine node drives the tile loop per temporal window, and
registering ``UltimateSDUpscaleNoUpscaleGuider`` here would shadow the
standalone pack for anyone who has both installed.

THE SHORT-NAME ALIAS TREE MATTERS. The vendored A1111 script is executed as a
standalone module (``spec_from_file_location``), so its imports cannot be
relative and it names the shims ``obvpm_usdu.modules...``. That alias is a
SECOND import path: without help, importing ``obvpm_usdu.modules.shared``
creates a fresh module with its own ``sd_upscalers`` list, while the node sets
``shared.sd_upscalers[0]`` on the package path's ``shared`` -- and the script
then reads ``None`` and dies in ``USDUpscaler.upscale`` ("'NoneType' object has
no attribute 'name'"). So every shim module the script imports is registered
in sys.modules under the alias name, pointing at the SAME module object.
"""

import importlib
import sys

_pkg = sys.modules[__name__]
sys.modules.setdefault("obvpm_usdu", _pkg)

# Import the shim tree once, through the package's real path, and publish it
# under the short names the executed script uses. Order matters only for
# readability: all of these resolve through ``_pkg``'s own __path__.
_SHIMS = (
    "modules",
    "modules.processing",
    "modules.shared",
    "modules.images",
    "modules.devices",
    "modules.scripts",
    "usdu_utils",
)
for _name in _SHIMS:
    try:
        _mod = importlib.import_module("." + _name, __name__)
    except Exception:  # a partial install: the engine fails loudly later
        continue
    sys.modules["obvpm_usdu." + _name] = _mod
