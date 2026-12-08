# ---------------------------------------------------------------------------
# VENDORED from ComfyUI_UltimateSDUpscaleGuider_H3 (GPL-3.0, itself a fork of
# Blakeem's guider fork and of ssitu/ComfyUI_UltimateSDUpscale, which vendors
# Coyote-A's ultimate-upscale-for-automatic1111 script). Original: modules/images.py
# Only the imports were adapted to package-relative form; see
# THIRD_PARTY_NOTICES.md. Do not edit behaviour here without re-syncing.
# ---------------------------------------------------------------------------
from PIL import Image


def flatten(img, bgcolor):
    # Replace transparency with bgcolor
    if img.mode in ("RGB"):
        return img
    return Image.alpha_composite(Image.new("RGBA", img.size, bgcolor), img).convert("RGB")
