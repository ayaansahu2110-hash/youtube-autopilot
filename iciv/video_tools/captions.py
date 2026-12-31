"""Pillow caption sprites composited only over their small bounding rectangles."""

import os
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def find_font(path=None):
    if path:
        if not Path(path).is_file():
            raise ValueError(f"Font not found: {path}")
        return str(path)
    for font in (
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/seguibl.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "DejaVuSans-Bold.ttf",
    ):
        try:
            ImageFont.truetype(str(font), 24)
            return str(font)
        except OSError:
            pass
    raise ValueError("Use ICIV_CAPTION_FONT to supply a bold TrueType font")


def groups(words):
    i = 0
    while i < len(words):
        count = len(words) - i
        n = min(count, 3)
        if count == 4 or (
            count >= 5
            and (
                words[i + 1].text.endswith((".", "!", "?", ","))
                or sum(len(w.text) for w in words[i : i + 3]) > 17
            )
        ):
            n = 2
        yield i, i + n
        i += n


class Captions:
    def __init__(self, words, size, font, color):
        self.words, self.font = words, font
        self.width, self.height = size
        portrait = self.height > self.width
        self.anchor = round(self.height * (0.76 if portrait else 0.78))
        self.scrim_top = round(self.height * 0.72)
        # Keep this layer steady through word changes and gaps between phrases.
        ramp = np.linspace(0, 1, self.height - self.scrim_top, dtype=np.float32)
        self.scrim = (1.0 - 0.45 * (1 - (1 - ramp) ** 2))[:, None, None]
        self.color = {"cyan": "#00E5FF", "gold": "#F5C542"}[color]
        self.starts = [w.start for w in words]
        self.spans = [span for span in groups(words) for _ in range(*span)]
        self.sprite = lru_cache(maxsize=12)(self._sprite)

    def _sprite(self, index, popping):
        a, b = self.spans[index]
        texts = [w.text.upper() for w in self.words[a:b]]
        short = min(self.width, self.height)
        size = int(short * (0.084 if self.width < self.height else 0.072))
        limit = int(self.width * (0.78 if self.width < self.height else 0.86))
        gap = int(short * 0.022)
        pad = max(5, int(short * 0.014))
        while True:
            big = ImageFont.truetype(self.font, max(1, round(size * 1.10)))
            slots = [big.getlength(t) for t in texts]
            width = int(sum(slots)) + gap * (len(slots) - 1) + pad * 2
            if width <= limit or size <= 8:
                break
            size = max(8, min(size - 1, int(size * limit / width)))
        normal = ImageFont.truetype(self.font, size)
        height = round(size * 1.7) + pad * 2
        canvas = Image.new("RGBA", (width, height))
        draw = ImageDraw.Draw(canvas)
        x = pad
        stroke = max(2, round(size * 0.066))
        for k, (text, slot) in enumerate(zip(texts, slots, strict=True), a):
            selected = k == index
            font = big if selected and popping else normal
            cx, cy = x + slot / 2, height / 2
            draw.text(
                (cx + stroke * 0.35, cy + stroke),
                text,
                font=font,
                anchor="mm",
                fill="#030712CC",
                stroke_width=stroke + 1,
                stroke_fill="#030712CC",
            )
            draw.text(
                (cx, cy),
                text,
                font=font,
                anchor="mm",
                fill=self.color if selected else "#FAFCFF",
                stroke_width=stroke,
                stroke_fill="#0A1020",
            )
            x += slot + gap
        if width > limit:
            canvas = canvas.resize(
                (limit, max(1, round(height * limit / width))), Image.Resampling.LANCZOS
            )
        rgba = np.asarray(canvas)
        alpha = rgba[:, :, 3:].astype(np.float32) / 255
        return rgba[:, :, 2::-1] * alpha, 1 - alpha

    def draw(self, frame, seconds):
        lower = frame[self.scrim_top :]
        np.multiply(lower, self.scrim, out=lower, casting="unsafe")
        index = bisect_right(self.starts, seconds) - 1
        if index < 0 or seconds > self.words[-1].end + 0.10:
            return
        word = self.words[index]
        sprite, inv = self.sprite(index, seconds - word.start < 0.105)
        h, w = sprite.shape[:2]
        x = (self.width - w) // 2
        y = self.anchor - h // 2
        crop = frame[y : y + h, x : x + w]
        crop[:] = sprite + crop * inv
