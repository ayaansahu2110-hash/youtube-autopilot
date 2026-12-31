"""Prepare full-bleed storyboard grids and split them in reading order."""

from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps

from iciv.character import format_character_style_lock
from iciv.schemas import SceneSpec

SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080)}
POSITIONS = ("Top-Left", "Top-Right", "Bottom-Left", "Bottom-Right")


def build_grid_prompt(
    scenes_chunk: Sequence[SceneSpec], character_bible: dict, aspect_ratio: str = "9:16"
) -> str:
    if not 1 <= len(scenes_chunk) <= 4:
        raise ValueError("A grid needs one to four scenes")
    w, h = SIZES[aspect_ratio]
    parts = [
        f"Generate ONE high-resolution {aspect_ratio} image, ideally {2 * w} by {2 * h} pixels. "
        f"Arrange EXACTLY four equal {aspect_ratio} full-bleed illustrations in a 2x2 grid. "
        "Split the width and height at precisely 50%. The illustrations touch edge to edge. "
        "Keep objects, limbs and light effects inside their own quadrant. No shared background. "
        "Zero dividers, zero gutters, zero borders, zero panel numbers, zero visible text or logos. "
        "The panel names below are directions only. Never draw them.",
        "Use the attached Axiom reference for the same face, hair, proportions, visor, jacket "
        "and accents in all four illustrations. Keep the lower quarter uncluttered for later captions.",
        format_character_style_lock(character_bible),
    ]
    for i, position in enumerate(POSITIONS):
        if i < len(scenes_chunk):
            s = scenes_chunk[i]
            brief = (
                f"{s.camera_shot} shot. {s.fact_visual_anchor}. {s.character_action}. "
                f"{s.character_expression}. {s.image_prompt}"
            )
        else:
            brief = "Repeat the preceding composition as an independent full-bleed illustration."
        parts.append(f"Panel {i + 1} ({position})\n{brief}")
    parts.append("Render only the four edge-to-edge illustrations. No labels, gaps or lines.")
    return "\n\n".join(parts)


def _line_trim(strip: Image.Image) -> int:
    """Find a short flat band followed by a change in color or texture."""
    # The strip has the candidate border at its top. Ignore corners where
    # perpendicular borders intersect. Use per-channel spread to allow JPEG noise.
    width, height = strip.size
    pad = round(width * 0.05)
    strip = strip.crop((pad, 0, width - pad, height))
    base = strip.crop((0, 0, strip.width, 1))
    if any(hi - lo > 22 for lo, hi in base.getextrema()):
        return 0
    for i in range(1, height):
        row = strip.crop((0, i, strip.width, i + 1))
        if any(hi > 20 for _, hi in ImageChops.difference(base, row).getextrema()):
            return i
    # A uniform field that continues into the image is part of the illustration.
    return 0


def _seam(source: Image.Image, vertical: bool) -> tuple[int, int]:
    """Find an off-center divider that crosses both panels, ignoring outer borders."""
    width, height = source.size
    extent, span = (width, height) if vertical else (height, width)
    mid = extent // 2
    pad = max(1, round(span * 0.05))
    radius = max(2, round(extent * 0.015))
    bands = []
    start = None
    for i in range(mid - radius - 1, mid + radius + 2):
        box = (i, pad, i + 1, span - pad) if vertical else (pad, i, span - pad, i + 1)
        flat = all(hi - lo <= 16 for lo, hi in source.crop(box).getextrema())
        if flat and start is None:
            start = i
        if not flat and start is not None:
            if start >= mid - radius:
                bands.append((start, i))
            start = None
    return min(bands, key=lambda pair: abs(sum(pair) - 2 * mid), default=(mid, mid))


def _trim_edges(image: Image.Image) -> Image.Image:
    w, h = image.size
    x, y = min(w, round(w * 0.03) + 2), min(h, round(h * 0.03) + 2)
    left = _line_trim(image.crop((0, 0, x, h)).transpose(Image.Transpose.TRANSPOSE))
    right = _line_trim(image.crop((w - x, 0, w, h)).transpose(Image.Transpose.ROTATE_90))
    top = _line_trim(image.crop((0, 0, w, y)))
    bottom = _line_trim(image.crop((0, h - y, w, h)).transpose(Image.Transpose.FLIP_TOP_BOTTOM))
    return image.crop((left, top, w - right, h - bottom))


def slice_grid(image: Image.Image | str | Path, aspect_ratio: str = "9:16") -> list[Image.Image]:
    """Return four independent RGB panels in TL, TR, BL, BR order."""
    if aspect_ratio not in SIZES:
        raise ValueError("Expected 9:16 or 16:9")
    if not isinstance(image, Image.Image):
        with Image.open(image) as src:
            return slice_grid(src, aspect_ratio)
    source = ImageOps.exif_transpose(image).convert("RGB")
    w, h = source.size
    if min(w, h) < 16:
        raise ValueError("Grid image is too small to split")
    left, right = _seam(source, True)
    top, bottom = _seam(source, False)
    panels = []
    for x0, y0, x1, y1 in [
        (0, 0, left, top),
        (right, 0, w, top),
        (0, bottom, left, h),
        (right, bottom, w, h),
    ]:
        pane = _trim_edges(source.crop((x0, y0, x1, y1)))
        fitted = ImageOps.fit(pane, SIZES[aspect_ratio], method=Image.Resampling.LANCZOS)
        panels.append(fitted.filter(ImageFilter.UnsharpMask(radius=1.2, percent=90, threshold=3)))
    return panels
