"""Zero-cost Pexels photo fallback (plus procedural dark-science card if offline)."""

from __future__ import annotations

import io
import logging
import os
import re
from pathlib import Path

import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from .base import ImageProvider

logger = logging.getLogger(__name__)

_ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "1:1": (1024, 1024),
    "4:3": (1024, 768),
    "9:16": (768, 1024),
    "16:9": (1024, 576),
}

_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "over", "under", "your",
    "axiom", "character", "mascot", "wearing", "jacket", "visor", "cyan", "gold", "charcoal",
    "matte", "electric", "glowing", "cinematic", "illustration", "editorial", "style", "no",
    "text", "letters", "numbers", "watermarks", "labels", "captions", "vertical", "wide",
    "shot", "close", "macro", "medium", "dutch", "angle", "lighting", "rim", "crisp",
}


def _extract_query(prompt: str) -> str:
    # Prefer hero subject text when present.
    m = re.search(r"(?:hero subject|fact visual anchor|visual anchor)\s*:\s*([^.;\n]+)", prompt, re.I)
    source = m.group(1) if m else prompt
    words = [
        w.lower()
        for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", source)
        if w.lower() not in _STOPWORDS
    ]
    unique = list(dict.fromkeys(words))[:5]
    return " ".join(unique) or "science laboratory glow"


def _procedural_science_card(size: tuple[int, int], seed: int = 7) -> Image.Image:
    """Create a moody dark-charcoal/cyan/gold abstract science backdrop if Pexels is unavailable."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = w * 0.5, h * 0.45
    dist = np.sqrt(((xx - cx) / (w * 0.55)) ** 2 + ((yy - cy) / (h * 0.55)) ** 2)
    glow = np.clip(1.0 - dist, 0.0, 1.0) ** 2.0

    rgb = np.zeros((h, w, 3), dtype=np.float32)
    rgb[:, :, 0] = 16 + glow * 14
    rgb[:, :, 1] = 20 + glow * 105
    rgb[:, :, 2] = 30 + glow * 128
    base = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))

    draw = ImageDraw.Draw(base, "RGBA")
    rng = np.random.default_rng(seed)
    step = max(48, w // 14)
    for x in range(0, w, step):
        draw.line([(x, 0), (x, h)], fill=(0, 229, 255, 18), width=1)
    for y in range(0, h, step):
        draw.line([(0, y), (w, y)], fill=(0, 229, 255, 18), width=1)
    # Concentric orbital rings + bokeh
    for r in (int(min(w, h) * 0.18), int(min(w, h) * 0.30), int(min(w, h) * 0.42)):
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(0, 229, 255, 55), width=2)
    for _ in range(28):
        px = int(rng.uniform(0.08 * w, 0.92 * w))
        py = int(rng.uniform(0.08 * h, 0.92 * h))
        pr = int(rng.uniform(4, 18))
        col = (0, 229, 255, int(rng.uniform(35, 110))) if rng.random() < 0.7 else (245, 197, 66, int(rng.uniform(35, 100)))
        draw.ellipse([px - pr, py - pr, px + pr, py + pr], fill=col)
    return base.filter(ImageFilter.GaussianBlur(radius=0.6))


class PexelsFallbackProvider(ImageProvider):
    """Fetches high-contrast topic photos from Pexels API, falling back to procedural art."""

    def __init__(self, api_key: str | None = None, *, client: httpx.Client | None = None) -> None:
        self.api_key = (api_key if api_key is not None else os.getenv("PEXELS_API_KEY", "")).strip()
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=25.0)
        self._used_ids: set[int] = set()

    def generate(
        self,
        prompt: str,
        ref_image_path: Path,
        aspect_ratio: str,
        out_path: Path,
    ) -> str:
        target_size = _ASPECT_SIZES.get(aspect_ratio, (1024, 768))
        query = _extract_query(prompt)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        if self.api_key:
            try:
                orient = "portrait" if aspect_ratio == "9:16" else ("square" if aspect_ratio == "1:1" else "landscape")
                resp = self._client.get(
                    "https://api.pexels.com/v1/search",
                    headers={"Authorization": self.api_key},
                    params={"query": query, "per_page": 8, "orientation": orient},
                )
                if resp.status_code == 200:
                    photos = resp.json().get("photos") or []
                    chosen = next(
                        (p for p in photos if int(p.get("id", -1)) not in self._used_ids),
                        photos[0] if photos else None,
                    )
                    if chosen:
                        self._used_ids.add(int(chosen.get("id", -1)))
                        src_url = (chosen.get("src") or {}).get("large2x") or (chosen.get("src") or {}).get("large")
                        if src_url:
                            dl = self._client.get(src_url)
                            if dl.status_code == 200:
                                img = Image.open(io.BytesIO(dl.content)).convert("RGB")
                                img = ImageOps.fit(img, target_size, method=Image.Resampling.LANCZOS)
                                img.save(out_path, format="PNG")
                                logger.info("[PexelsFallback] Fetched '%s' -> %s", query, out_path.name)
                                return f"pexels:{query}"
            except Exception as exc:
                logger.warning("[PexelsFallback] Search failed for '%s': %s", query, exc)

        seed = abs(hash(prompt)) % 10000
        img = _procedural_science_card(target_size, seed=seed)
        img.save(out_path, format="PNG")
        logger.info("[PexelsFallback] Generated procedural science card -> %s", out_path.name)
        return "procedural:science_card"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()
