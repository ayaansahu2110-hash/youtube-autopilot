"""Subpixel camera transforms, hook decoding and a shared finishing pass."""

import subprocess
from math import cos, exp, pi, sin

import cv2
import numpy as np
from PIL import Image, ImageOps

from .media import FFMPEG, pipe_error


def pose(preset, t, seconds):
    """Scale and normalized crop centre offsets, in units of output width/height."""
    ease = 0.5 - 0.5 * cos(pi * t)
    if preset == "zoom_in_fast":
        return 1 + 0.18 * (1 - (1 - t) ** 3), 0.0, 0.0
    if preset == "zoom_out_slow":
        return 1.16 - 0.14 * ease, 0.0, 0.0
    if preset in ("pan_left", "pan_right"):
        direction = 1 if preset == "pan_right" else -1
        return 1.14, direction * (ease - 0.5) * 0.132, 0.0
    if preset == "impact_shake":
        decay = max(0.0, 1 - seconds / 0.35) ** 2
        return (
            1.045 + 0.055 * exp(-12 * seconds) + 0.025 * ease,
            0.025 * decay * sin(2 * pi * 11 * seconds),
            0.016 * decay * cos(2 * pi * 8 * seconds),
        )
    if preset == "static_pop":
        if seconds < 0.08:
            return 1 + 0.07 * sin(pi * seconds / 0.16), 0.0, 0.0
        return 1.03 + 0.02 * (1 + cos(pi * min(1.0, (seconds - 0.08) / 0.08))), 0.0, 0.0
    raise ValueError(preset)


def read_image(path, size):
    """Cover crop with 25% overscan for the largest zoom, antialias before warping."""
    w, h = size
    with Image.open(path) as im:
        im.draft("RGB", (round(w * 1.25), round(h * 1.25)))
        source = ImageOps.exif_transpose(im).convert("RGB")
        source = ImageOps.fit(source, (round(w * 1.25), round(h * 1.25)), Image.Resampling.LANCZOS)
    return cv2.cvtColor(np.asarray(source), cv2.COLOR_RGB2BGR)


def warp(source, size, scale, dx, dy):
    w, h = size
    sh, sw = source.shape[:2]
    sx, sy = w * scale / sw, h * scale / sh
    matrix = np.array(
        [
            [sx, 0.0, (w - 1 - (sw - 1) * sx) / 2 - w * dx],
            [0.0, sy, (h - 1 - (sh - 1) * sy) / 2 - h * dy],
        ],
        np.float64,
    )
    return cv2.warpAffine(
        source, matrix, size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
    )


def _color_match(first, reference):
    # One fixed, bounded correction avoids pumping when the hook changes lighting.
    src, sd = cv2.meanStdDev(first)
    dst, dd = cv2.meanStdDev(reference)
    gain = np.clip(dd / np.maximum(sd, 1), 0.88, 1.12)
    offset = np.clip((dst - src) * 0.55, -18, 18)
    lut = (np.arange(256)[:, None] - src.T) * gain.T + src.T + offset.T
    return lut.clip(0, 255).astype(np.uint8).reshape(256, 1, 3)


def hook_frames(path, reference, size, count, work, fps):
    w, h = size
    log = work / "hook.log"
    vf = (
        f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase:"
        f"flags=lanczos,crop={w}:{h},setsar=1"
    )
    args = [
        *FFMPEG,
        "-threads",
        "2",
        "-stream_loop",
        "-1",
        "-i",
        path,
        "-an",
        "-vf",
        vf,
        "-frames:v",
        str(count),
        "-pix_fmt",
        "bgr24",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    with log.open("wb") as err, subprocess.Popen(args, stdout=subprocess.PIPE, stderr=err) as proc:
        try:
            lut = None
            for i in range(count):
                buf = proc.stdout.read(w * h * 3)
                if len(buf) != w * h * 3:
                    raise pipe_error(log)
                frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
                if i == 0 and reference is not None:
                    lut = _color_match(frame, reference)
                yield cv2.LUT(frame, lut) if lut is not None else frame
            if proc.wait():
                raise pipe_error(log)
        finally:
            if proc.poll() is None:
                proc.kill()


class Finish:
    def __init__(self, size):
        w, h = size
        radial = np.linspace(-1, 1, h)[:, None] ** 2 + np.linspace(-1, 1, w) ** 2
        mask = (255 * (1 - 0.032 * radial**2)).astype(np.uint8)
        self.mask = cv2.merge([mask] * 3)
        noise = (
            np.random.default_rng(42).normal(0, 1.55, (h + 128, w + 128)).round().astype(np.int8)
        )
        self.grain = cv2.merge([noise] * 3)
        self.grade = np.clip((np.arange(256) - 128) * 1.035 + 129, 0, 255).astype(np.uint8)

    def apply(self, frame, index, flash):
        h, w = frame.shape[:2]
        frame = cv2.LUT(frame, self.grade)
        cv2.multiply(frame, self.mask, dst=frame, scale=1 / 255)
        x, y = index * 41 % 127, index * 67 % 127
        cv2.add(frame, self.grain[y : y + h, x : x + w], dst=frame, dtype=cv2.CV_8U)
        if flash:
            cv2.addWeighted(frame, 1 - 0.42 * flash, frame, 0, 145 * flash, dst=frame)
        return frame


def scene_frames(clip, image, hook_path, size, finish, last, work, fps):
    count = clip.end_frame - clip.first_frame
    spec = clip.spec
    still = read_image(image, size) if image.is_file() else None
    hook = hook_frames(hook_path, still, size, count, work, fps) if hook_path else None
    try:
        for i in range(count):
            # Sample a 150 ms whip-flash at frame centres on either side of the cut.
            before = (i + 0.5) / fps if spec.scene_id > 1 else 1.0
            after = (count - i - 0.5) / fps if not last else 1.0
            flash = max(0.0, 1 - min(before, after) / 0.075)
            flash = flash * flash * (3 - 2 * flash)
            if hook:
                source = next(hook)
                scale, dx, dy = 1.0, 0.0, 0.0
            else:
                source = still
                scale, dx, dy = pose(spec.motion_preset, i / max(1, count - 1), i / fps)
            if flash:
                scale *= 1 + 0.12 * flash
                dx += (0.049 if after < before else -0.049) * flash
            frame = source if hook and not flash else warp(source, size, scale, dx, dy)
            yield finish.apply(frame, clip.first_frame + i, flash)
        if hook:
            next(hook, None)  # Check decoder exit status.
    finally:
        if hook:
            hook.close()
