# ---------------------------------------------------------------------------
# VENDORED from ComfyUI_UltimateSDUpscaleGuider_H3 (GPL-3.0, itself a fork of
# Blakeem's guider fork and of ssitu/ComfyUI_UltimateSDUpscale, which vendors
# Coyote-A's ultimate-upscale-for-automatic1111 script). Original: modules/shared.py
# Only the imports were adapted to package-relative form; see
# THIRD_PARTY_NOTICES.md. Do not edit behaviour here without re-syncing.
# ---------------------------------------------------------------------------
class Options:
    img2img_background_color = "#ffffff"  # Set to white for now


class State:
    interrupted = False

    def begin(self):
        pass

    def end(self):
        pass


opts = Options()
state = State()

# Will only ever hold 1 upscaler
sd_upscalers = [None]
# The upscaler usable by ComfyUI nodes
actual_upscaler = None

# Batch of images to upscale
batch = []
batch_as_tensor = None
