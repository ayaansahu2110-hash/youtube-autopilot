from .base import ImageProvider, ImageQuotaUnavailable, ProviderUnavailable
from iciv.gemini_client import image_quota_error


class GeminiAPIProvider(ImageProvider):
    def __init__(self, settings, client=None):
        from iciv.gemini_client import GeminiClient

        self.client = client or GeminiClient(settings)

    def generate(self, prompt, ref_image_path, aspect_ratio, out_path):
        try:
            data, model = self.client.generate_image(
                prompt=prompt, reference_image_path=ref_image_path, aspect_ratio=aspect_ratio
            )
        except ImageQuotaUnavailable:
            raise
        except Exception as exc:
            if image_quota_error(exc):
                raise ImageQuotaUnavailable("Gemini image quota unavailable.") from exc
            raise ProviderUnavailable("Gemini image generation failed.") from exc
        out_path.parent.mkdir(exist_ok=True, parents=True)
        out_path.write_bytes(data)
        return model
