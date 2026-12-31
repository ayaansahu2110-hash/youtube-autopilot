"""The installed Clipflow adapter implements t2v and clipping only."""

from .base import ImageProvider, ProviderUnavailable


class ClipflowProvider(ImageProvider):
    reason = (
        "Clipflow at 127.0.0.1:4820 has no verified still-image reference task. "
        "The repository client supports video generation and clipping. "
        "Choose --image-provider gemini_api or batch_drop."
    )

    def is_available(self):
        return False

    def generate(self, prompt, ref_image_path, aspect_ratio, out_path):
        raise ProviderUnavailable(self.reason)
