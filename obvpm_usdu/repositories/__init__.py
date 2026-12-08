# ---------------------------------------------------------------------------
# VENDORED from ComfyUI_UltimateSDUpscaleGuider_H3 (GPL-3.0, itself a fork of
# Blakeem's guider fork and of ssitu/ComfyUI_UltimateSDUpscale, which vendors
# Coyote-A's ultimate-upscale-for-automatic1111 script). Original: repositories/__init__.py
# Only the imports were adapted to package-relative form; see
# THIRD_PARTY_NOTICES.md. Do not edit behaviour here without re-syncing.
# ---------------------------------------------------------------------------
import os
import sys
import importlib.util

repositories_path = os.path.dirname(os.path.realpath(__file__))

# Import the script
script_name = os.path.join("scripts", "ultimate-upscale")
repo_name = "ultimate_sd_upscale"
script_path = os.path.join(repositories_path, repo_name, f"{script_name}.py")
spec = importlib.util.spec_from_file_location(script_name, script_path)
ultimate_upscale = importlib.util.module_from_spec(spec)
sys.modules[script_name] = ultimate_upscale
spec.loader.exec_module(ultimate_upscale)
