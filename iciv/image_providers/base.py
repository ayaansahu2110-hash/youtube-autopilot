"""Common contract for single canvases, including grids and thumbnail art."""

from abc import ABC, abstractmethod
from pathlib import Path


class ProviderUnavailable(RuntimeError):
    pass


class ImageQuotaUnavailable(ProviderUnavailable):
    """The selected image API has no usable quota."""


class ImageProvider(ABC):
    @abstractmethod
    def generate(self, prompt: str, ref_image_path: Path, aspect_ratio: str, out_path: Path) -> str:
        """Write the original-resolution artwork and return the provider/model name."""

    def close(self):
        """Release any shared resources."""
        return None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
