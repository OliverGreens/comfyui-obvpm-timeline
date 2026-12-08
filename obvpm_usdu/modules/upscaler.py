# ---------------------------------------------------------------------------
# VENDORED from ComfyUI_UltimateSDUpscaleGuider_H3 (GPL-3.0, itself a fork of
# Blakeem's guider fork and of ssitu/ComfyUI_UltimateSDUpscale, which vendors
# Coyote-A's ultimate-upscale-for-automatic1111 script). Original: modules/upscaler.py
# Only the imports were adapted to package-relative form; see
# THIRD_PARTY_NOTICES.md. Do not edit behaviour here without re-syncing.
# ---------------------------------------------------------------------------
from PIL import Image
from ..usdu_utils import tensor_to_pil, pil_to_tensor
from comfy_extras.nodes_upscale_model import ImageUpscaleWithModel
from . import shared

if (not hasattr(Image, 'Resampling')):  # For older versions of Pillow
    Image.Resampling = Image


class Upscaler:

    def upscale(self, img: Image, scale, selected_model: str = None):
        if scale == 1.0:
            return img
        if (shared.actual_upscaler is None):
            return img.resize((img.width * scale, img.height * scale), Image.Resampling.LANCZOS)
        if "execute" in dir(ImageUpscaleWithModel):  
            # V3 schema: https://github.com/comfyanonymous/ComfyUI/pull/10149
            (upscaled,) = ImageUpscaleWithModel.execute(shared.actual_upscaler, shared.batch_as_tensor)
        else:
            (upscaled,) = ImageUpscaleWithModel().upscale(shared.actual_upscaler, shared.batch_as_tensor)
        shared.batch = [tensor_to_pil(upscaled, i) for i in range(len(upscaled))]
        return shared.batch[0]


class UpscalerData:
    name = ""
    data_path = ""

    def __init__(self):
        self.scaler = Upscaler()
