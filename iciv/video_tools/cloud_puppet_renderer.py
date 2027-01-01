"""Continuous 30fps cloud-native talking-puppet compositor for CurioAxiom Shorts.

Zero GPU, zero browser automation, zero paid APIs. Pure CPU NumPy + OpenCV + Pillow streamed
straight into FFmpeg stdin for fast GitHub Actions (`ubuntu-latest`) execution.

Layers (1080x1920 @ 30fps):
  1. Continuous moving background: Pexels motion video (tinted #12151C) or animated science grid
     + drifting cyan/gold glowing bokeh particles on EVERY frame.
  2. Upper fact showcase stage (y=96..886): Glowing cyan/gold rounded card displaying each beat's
     bespoke Cloudflare FLUX.2 (or Pexels fallback) illustration with spring entrance, 2.5D Ken
     Burns drift, and impact micro-shake on reveal beats.
  3. Kinetic captions band (y=920..1130, anchor=1020): Reuses `captions.py` cleanly BELOW the
     fact card and ABOVE Axiom's head/mouth (mathematically zero overlap!).
  4. Live talking Axiom puppet host (y=1150..1920): Breathing bob, speech-RMS emphasis bounce/tilt,
     pose switches with 0.12s squash-and-stretch spring transitions, frame-accurate Rhubarb Lip Sync
     visemes (A-H, X), and natural randomized eye blinks every 3.2-4.8s.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
import wave
from bisect import bisect_right
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from iciv.config import ICIVSettings
from iciv.schemas import StoryboardSpec

from .audio_mix import loudness, master
from .captions import Captions, find_font
from .media import FFMPEG, HZ, pipe_error
from .rhubarb_sync import analyze_lip_sync, cues_to_frame_visemes
from .tts_align import align, synthesize

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Rig loader & lazy cached (pose, viseme, blink) RGBA sprite factory
# ---------------------------------------------------------------------------


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def map_expression_to_pose(expression: str, scene_index: int = 0) -> str:
    """Map free-text `character_expression` to one of Axiom's 4 rig poses."""
    low = (expression or "").lower()
    if any(k in low for k in ("shock", "mind-blown", "amazed", "astonish", "gasp", "wide-eye", "panic", "whoa", "disbelief", "stun")):
        return "shocked"
    if any(k in low for k in ("curious", "examin", "inspect", "squint", "think", "wonder", "investig", "focus", "intrig")):
        return "curious"
    if any(k in low for k in ("smirk", "grin", "confident", "know", "punchline", "sly", "proud", "twist", "reveal", "clever")):
        return "smirk"
    if scene_index == 0:
        return "shocked"
    return "explaining"


class AxiomPuppetRig:
    """Loads `assets/axiom_rig/` and lazily caches premultiplied BGR+Alpha sprites."""

    def __init__(self, rig_dir: Path, target_height: int) -> None:
        self.rig_dir = Path(rig_dir)
        cfg_path = self.rig_dir / "rig_config.json"
        if not cfg_path.is_file():
            raise FileNotFoundError(
                f"Axiom rig config missing: {cfg_path}. Run `python tools/build_axiom_rig.py`."
            )
        self.config: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.target_height = target_height
        self._base_poses: dict[str, Image.Image] = {}
        self._mouths: dict[str, Image.Image] = {}
        self._blinks: dict[str, Image.Image] = {}
        self._cache: dict[tuple[str, str, str], np.ndarray] = {}

        for key, spec in self.config["poses"].items():
            raw = Image.open(self.rig_dir / spec["file"]).convert("RGBA")
            self._base_poses[key] = self._apply_skin_patch(raw, spec["mouth"], spec["skin_mask_color"])
        for vis, rel in self.config["mouth_files"].items():
            self._mouths[vis] = Image.open(self.rig_dir / rel).convert("RGBA")
        for bname, rel in self.config["eye_files"].items():
            self._blinks[bname] = Image.open(self.rig_dir / rel).convert("RGBA")

    @staticmethod
    def _apply_skin_patch(
        base_rgba: Image.Image, mouth_cfg: dict[str, Any], skin_hex: str
    ) -> Image.Image:
        out = base_rgba.copy()
        rgb = _hex_to_rgb(skin_hex)
        cx, cy = int(mouth_cfg["x"]), int(mouth_cfg["y"])
        mw, mh = int(mouth_cfg["cover_width"]), int(mouth_cfg["cover_height"])
        tilt = float(mouth_cfg.get("tilt_deg", 0.0))

        pad = 24
        mask = Image.new("L", (mw + pad, mh + pad), 0)
        ImageDraw.Draw(mask).ellipse([10, 10, mw + pad - 10, mh + pad - 10], fill=255)
        mask_arr = cv2.GaussianBlur(np.asarray(mask), (11, 11), 3.0)
        patch_arr = np.zeros((mh + pad, mw + pad, 4), dtype=np.uint8)
        patch_arr[:, :, 0], patch_arr[:, :, 1], patch_arr[:, :, 2] = rgb
        patch_arr[:, :, 3] = mask_arr
        patch_img = Image.fromarray(patch_arr)
        if abs(tilt) > 0.2:
            patch_img = patch_img.rotate(-tilt, resample=Image.Resampling.BICUBIC, expand=True)
        out.alpha_composite(patch_img, (cx - patch_img.width // 2, cy - patch_img.height // 2))
        return out

    def sprite(self, pose: str, viseme: str, blink: str = "open") -> np.ndarray:
        """Return BGRA uint8 sprite resized to `self.target_height`."""
        pose_key = pose if pose in self._base_poses else "explaining"
        vis_key = viseme if viseme in self._mouths else "X"
        blink_key = blink if blink in self._blinks else "open"
        ck = (pose_key, vis_key, blink_key)
        cached = self._cache.get(ck)
        if cached is not None:
            return cached

        pcfg = self.config["poses"][pose_key]
        canvas = self._base_poses[pose_key].copy()

        # Composite viseme mouth.
        m_cfg = pcfg["mouth"]
        m_img = self._mouths[vis_key].resize(
            (int(m_cfg["width"]), int(m_cfg["height"])), Image.Resampling.LANCZOS
        )
        m_tilt = float(m_cfg.get("tilt_deg", 0.0))
        if abs(m_tilt) > 0.2:
            m_img = m_img.rotate(-m_tilt, resample=Image.Resampling.BICUBIC, expand=True)
        canvas.alpha_composite(
            m_img, (int(m_cfg["x"]) - m_img.width // 2, int(m_cfg["y"]) - m_img.height // 2)
        )

        # Composite eyelid blink if active.
        if blink_key != "open":
            skin_rgb = _hex_to_rgb(pcfg["skin_mask_color"])
            for eye in pcfg["eyes"]:
                b_img = self._blinks[blink_key].resize(
                    (int(eye["width"]), int(eye["height"])), Image.Resampling.LANCZOS
                )
                arr = np.asarray(b_img).copy()
                is_skin = (arr[:, :, 3] > 200) & (arr[:, :, 0] > 180) & (arr[:, :, 1] > 130)
                arr[is_skin, 0], arr[is_skin, 1], arr[is_skin, 2] = skin_rgb
                b_tinted = Image.fromarray(arr)
                e_tilt = float(eye.get("tilt_deg", 0.0))
                if abs(e_tilt) > 0.2:
                    b_tinted = b_tinted.rotate(-e_tilt, resample=Image.Resampling.BICUBIC, expand=True)
                canvas.alpha_composite(
                    b_tinted,
                    (int(eye["x"]) - b_tinted.width // 2, int(eye["y"]) - b_tinted.height // 2),
                )

        scale = self.target_height / canvas.height
        resized = canvas.resize(
            (max(1, int(round(canvas.width * scale))), self.target_height),
            Image.Resampling.LANCZOS,
        )
        bgra = cv2.cvtColor(np.asarray(resized), cv2.COLOR_RGBA2BGRA)
        self._cache[ck] = bgra
        return bgra


# ---------------------------------------------------------------------------
# Layer 1: Continuous moving background (Pexels motion video + procedural bokeh)
# ---------------------------------------------------------------------------


def _fetch_pexels_motion_bg(topic: str, out_dir: Path, api_key: str | None) -> Path | None:
    """Download one moody vertical HD abstract motion clip from Pexels for subtle background texture."""
    if not api_key:
        return None
    queries = (
        "abstract cyan particles dark",
        "science laboratory dark glow",
        "space nebula dark motion",
    )
    try:
        with httpx.Client(timeout=25.0, follow_redirects=True) as client:
            for q in queries:
                resp = client.get(
                    "https://api.pexels.com/videos/search",
                    headers={"Authorization": api_key},
                    params={"query": q, "orientation": "portrait", "per_page": 5, "size": "medium"},
                )
                if resp.status_code != 200:
                    continue
                videos = resp.json().get("videos") or []
                for vid in videos:
                    files = [
                        f for f in (vid.get("video_files") or [])
                        if (f.get("file_type") or "") == "video/mp4" and int(f.get("height") or 0) >= 720
                    ]
                    if not files:
                        continue
                    files.sort(key=lambda f: abs(int(f.get("height") or 1280) - 1280))
                    link = files[0].get("link")
                    if not link:
                        continue
                    target = out_dir / "bg_motion.mp4"
                    with client.stream("GET", link) as stream:
                        stream.raise_for_status()
                        with target.open("wb") as fh:
                            for chunk in stream.iter_bytes(1 << 16):
                                fh.write(chunk)
                    if target.stat().st_size > 50_000:
                        logger.info("[CloudPuppet] Using Pexels motion background for '%s'", q)
                        return target
    except Exception as exc:
        logger.warning("[CloudPuppet] Pexels background video skipped (%s); using procedural grid.", exc)
    return None


class MovingBackground:
    """Delivers smoothly moving 30fps BGR frames (Pexels video + tint OR animated dark grid + bokeh)."""

    def __init__(self, size: tuple[int, int], bg_video: Path | None = None, seed: int = 17) -> None:
        self.w, self.h = size
        self.cap = cv2.VideoCapture(str(bg_video)) if bg_video and bg_video.is_file() else None
        if self.cap is not None and not self.cap.isOpened():
            self.cap.release()
            self.cap = None
        # Pre-compute base radial matte-charcoal/cyan glow backdrop (#12151C).
        yy, xx = np.mgrid[0:self.h, 0:self.w].astype(np.float32)
        d1 = np.sqrt(((xx - self.w * 0.50) / (self.w * 0.72)) ** 2 + ((yy - self.h * 0.28) / (self.h * 0.45)) ** 2)
        d2 = np.sqrt(((xx - self.w * 0.55) / (self.w * 0.68)) ** 2 + ((yy - self.h * 0.80) / (self.h * 0.36)) ** 2)
        g1 = np.clip(1.0 - d1, 0.0, 1.0) ** 2.2
        g2 = np.clip(1.0 - d2, 0.0, 1.0) ** 2.4
        base = np.zeros((self.h, self.w, 3), dtype=np.float32)
        base[:, :, 0] = 28 + g1 * 48 + g2 * 20   # B
        base[:, :, 1] = 21 + g1 * 36 + g2 * 30   # G
        base[:, :, 2] = 18 + g1 * 10 + g2 * 18   # R
        self.base_bgr = np.clip(base, 0, 255).astype(np.uint8)

        # Persistent drifting bokeh particles (cyan + gold).
        rng = np.random.default_rng(seed)
        n = 34
        self.px = rng.uniform(0, self.w, n).astype(np.float32)
        self.py = rng.uniform(0, self.h, n).astype(np.float32)
        self.vx = rng.uniform(-14, 14, n).astype(np.float32)
        self.vy = rng.uniform(-34, -10, n).astype(np.float32)
        self.pr = rng.integers(max(3, self.w // 220), max(8, self.w // 85), n)
        self.pcol = [
            (255, 229, 0) if rng.random() < 0.70 else (66, 197, 245)  # BGR cyan / gold
            for _ in range(n)
        ]
        self.pphase = rng.uniform(0, 2 * math.pi, n)

    def frame(self, t: float) -> np.ndarray:
        canvas = None
        if self.cap is not None:
            ok, raw = self.cap.read()
            if not ok:
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, raw = self.cap.read()
            if ok and raw is not None:
                # Cover-resize & apply matte-charcoal/cyan mood grade.
                rh, rw = raw.shape[:2]
                scale = max(self.w / rw, self.h / rh)
                nw, nh = max(self.w, int(round(rw * scale))), max(self.h, int(round(rh * scale)))
                resized = cv2.resize(raw, (nw, nh), interpolation=cv2.INTER_LINEAR)
                x0, y0 = (nw - self.w) // 2, (nh - self.h) // 2
                crop = resized[y0 : y0 + self.h, x0 : x0 + self.w]
                canvas = cv2.addWeighted(crop, 0.24, self.base_bgr, 0.86, 0)

        if canvas is None:
            canvas = self.base_bgr.copy()
            # Smooth animated scrolling science grid.
            step = max(64, self.w // 12)
            ox = int((t * 18.0) % step)
            oy = int((t * 24.0) % step)
            grid_col = (58, 46, 26)  # subtle muted cyan-charcoal in BGR
            for x in range(ox, self.w, step):
                cv2.line(canvas, (x, 0), (x, self.h), grid_col, 1, cv2.LINE_AA)
            for y in range(oy, self.h, step):
                cv2.line(canvas, (0, y), (self.w, y), grid_col, 1, cv2.LINE_AA)

        # Drifting bokeh glow layer on a half-res buffer (4x faster, softer cinematic bokeh!).
        bw, bh = max(1, self.w // 2), max(1, self.h // 2)
        bokeh = np.zeros((bh, bw, 3), dtype=np.uint8)
        for i in range(len(self.px)):
            x = int(((self.px[i] + self.vx[i] * t) % self.w) * 0.5)
            y = int(((self.py[i] + self.vy[i] * t) % self.h) * 0.5)
            pulse = 0.72 + 0.28 * math.sin(t * 2.2 + self.pphase[i])
            r = max(2, int(self.pr[i] * pulse * 0.55))
            cv2.circle(bokeh, (x, y), r, self.pcol[i], -1, cv2.LINE_AA)
        bokeh_full = cv2.resize(bokeh, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
        cv2.addWeighted(canvas, 1.0, bokeh_full, 0.28, 0, dst=canvas)
        return canvas

    def close(self) -> None:
        if self.cap is not None:
            self.cap.release()


# ---------------------------------------------------------------------------
# Helpers: Rounded glowing fact card, alpha blend, blink schedule, RMS curve
# ---------------------------------------------------------------------------


def _build_rounded_mask_and_frame(card_w: int, card_h: int, radius: int, accent_bgr: tuple[int, int, int]) -> tuple[np.ndarray, np.ndarray]:
    mask_im = Image.new("L", (card_w, card_h), 0)
    ImageDraw.Draw(mask_im).rounded_rectangle([0, 0, card_w - 1, card_h - 1], radius=radius, fill=255)
    # uint8 mask [0..255] + precomputed rounded border BGRA for fast uint16 integer blending.
    mask_u8 = np.asarray(mask_im, dtype=np.uint8)[:, :, None]

    pad = 16
    glow_im = Image.new("RGBA", (card_w + pad * 2, card_h + pad * 2), (0, 0, 0, 0))
    rgb = (accent_bgr[2], accent_bgr[1], accent_bgr[0])
    ImageDraw.Draw(glow_im).rounded_rectangle(
        [pad - 2, pad - 2, pad + card_w + 1, pad + card_h + 1],
        radius=radius + 2,
        outline=(*rgb, 185),
        width=8,
    )
    glow_im = glow_im.filter(ImageFilter.GaussianBlur(radius=6))
    ImageDraw.Draw(glow_im).rounded_rectangle(
        [pad, pad, pad + card_w - 1, pad + card_h - 1],
        radius=radius,
        outline=(*rgb, 255),
        width=max(3, card_w // 230),
    )
    border_bgra = cv2.cvtColor(np.asarray(glow_im), cv2.COLOR_RGBA2BGRA)
    return mask_u8, border_bgra


def _blit_bgra(dst: np.ndarray, src_bgra: np.ndarray, cx: int, bottom_y: int | None = None, cy: int | None = None) -> None:
    """Fast integer alpha-blend of BGRA sprite onto BGR canvas (zero float32 allocations)."""
    sh, sw = src_bgra.shape[:2]
    dh, dw = dst.shape[:2]
    x0 = cx - sw // 2
    y0 = (bottom_y - sh) if bottom_y is not None else ((cy or dh // 2) - sh // 2)

    sx0, sy0 = max(0, -x0), max(0, -y0)
    dx0, dy0 = max(0, x0), max(0, y0)
    cw = min(sw - sx0, dw - dx0)
    ch = min(sh - sy0, dh - dy0)
    if cw <= 0 or ch <= 0:
        return
    roi = dst[dy0 : dy0 + ch, dx0 : dx0 + cw]
    patch = src_bgra[sy0 : sy0 + ch, sx0 : sx0 + cw]
    alpha = patch[:, :, 3:4].astype(np.uint16)
    inv_a = 255 - alpha
    roi[:] = ((patch[:, :, :3].astype(np.uint16) * alpha + roi.astype(np.uint16) * inv_a) >> 8).astype(np.uint8)


def _load_card_image(path: Path, card_w: int, card_h: int) -> np.ndarray:
    """Load and slightly overscan illustration by 12% for smooth Ken Burns pan/zoom."""
    ow, oh = int(card_w * 1.12), int(card_h * 1.12)
    with Image.open(path) as im:
        fitted = ImageOps.fit(im.convert("RGB"), (ow, oh), method=Image.Resampling.LANCZOS)
    return cv2.cvtColor(np.asarray(fitted), cv2.COLOR_RGB2BGR)


def _frame_rms_envelope(wav_path: Path, total_frames: int, fps: int) -> np.ndarray:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    spf = max(1, sr // fps)
    out = np.zeros(total_frames, dtype=np.float32)
    for f in range(total_frames):
        seg = pcm[f * spf : (f + 1) * spf]
        if seg.size:
            out[f] = float(np.sqrt(np.mean(seg * seg)))
    peak = max(float(np.percentile(out, 96)), 0.02)
    norm = np.clip(out / peak, 0.0, 1.35)
    # Smooth lightly so bounce feels organic, never jittery.
    kernel = np.array([0.2, 0.6, 0.2], dtype=np.float32)
    return np.convolve(norm, kernel, mode="same")


def _blink_schedule(total_frames: int, fps: int, seed: int = 42) -> list[str]:
    rng = np.random.default_rng(seed)
    states = ["open"] * total_frames
    t = float(rng.uniform(1.8, 3.0))
    total_sec = total_frames / fps
    while t < total_sec - 0.3:
        f = int(round(t * fps))
        pattern = ("half", "closed", "closed", "half")
        for k, st in enumerate(pattern):
            if 0 <= f + k < total_frames:
                states[f + k] = st
        t += float(rng.uniform(3.2, 4.8))
    return states


def _spring_out(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return 1.0 - math.exp(-6.0 * u) * math.cos(7.5 * u)


class _CloudCaptions(Captions):
    """Subclass of Captions placing kinetic subtitles strictly in the clear middle band."""

    def __init__(self, words, size, font, color):
        super().__init__(words, size, font, color)
        # Fact card ends at ~0.46*H, Axiom starts at ~0.60*H -> anchor cleanly at 0.53*H!
        self.anchor = round(self.height * 0.535)
        self.scrim_top = round(self.height * 0.48)
        self.scrim_bottom = round(self.height * 0.59)

    def draw(self, frame, seconds):
        # Gentle localized band scrim behind captions (keeps Axiom & fact card bright!).
        index = bisect_right(self.starts, seconds) - 1
        if index < 0 or seconds > self.words[-1].end + 0.12:
            return
        word = self.words[index]
        sprite, inv = self.sprite(index, seconds - word.start < 0.105)
        h, w = sprite.shape[:2]
        x = (self.width - w) // 2
        y = max(0, min(self.height - h, self.anchor - h // 2))
        crop = frame[y : y + h, x : x + w]
        crop[:] = sprite + crop * inv


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------


def _verify_mp4(path: Path, size: tuple[int, int], expected_frames: int) -> float:
    info = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]
        )
    )
    streams = {s["codec_type"]: s for s in info["streams"]}
    v, a = streams.get("video", {}), streams.get("audio", {})
    if (
        v.get("codec_name") != "h264"
        or a.get("codec_name") != "aac"
        or (v.get("width"), v.get("height")) != size
        or abs(int(v.get("nb_frames", 0)) - expected_frames) > 2
    ):
        raise RuntimeError("cloud_puppet MP4 failed stream/frame validation")
    return float(info["format"]["duration"])


def render_with_cloud_puppet_engine(
    storyboard: StoryboardSpec,
    images: list[Path],
    output: Path,
    temp_dir: Path,
    *,
    settings: ICIVSettings,
    fps: int = 30,
    size: tuple[int, int] = (1080, 1920),
) -> dict[str, Any]:
    """Render a 100% cloud-native continuous 30fps lip-synced Axiom Short on pure CPU."""
    if not all(shutil.which(t) for t in ("ffmpeg", "ffprobe")):
        raise RuntimeError("cloud_puppet renderer requires ffmpeg and ffprobe on PATH.")

    cv2.setNumThreads(4)
    w, h = size
    rig_dir = settings.assets_dir / "axiom_rig"
    puppet_h = round(h * 0.415)  # ~797px at 1920h -> huge, expressive, lip-sync pops!
    rig = AxiomPuppetRig(rig_dir, target_height=puppet_h)

    # Always duck BGM from assets/bgm/ in cloud_puppet unless user explicitly turned it off.
    prev_music = os.environ.get("ICIV_MUSIC")
    if prev_music is None:
        os.environ["ICIV_MUSIC"] = "bgm"

    scope = (
        nullcontext(temp_dir)
        if settings.keep_temp
        else tempfile.TemporaryDirectory(dir=temp_dir, prefix="cloud-puppet-")
    )
    try:
        with scope as folder:
            work = Path(folder)
            clips = synthesize(storyboard.scenes, work, settings, fps)
            words = align(clips, work, settings)
            narration_wav = work / "narration.wav"
            cues, lip_engine = analyze_lip_sync(
                narration_wav, storyboard.full_script, work_dir=work
            )
            audio_master = master(clips, work, settings.assets_dir)

            total_frames = clips[-1].end_frame
            frame_visemes = cues_to_frame_visemes(cues, total_frames, fps)
            rms_env = _frame_rms_envelope(narration_wav, total_frames, fps)
            blinks = _blink_schedule(total_frames, fps, seed=abs(hash(storyboard.run_id)) % 9999)

            bg_video = _fetch_pexels_motion_bg(
                storyboard.idea_title, work, os.getenv("PEXELS_API_KEY")
            )
            bg = MovingBackground(size, bg_video=bg_video)

            card_w = round(w * 0.87)
            card_h = round(h * 0.405)
            card_cx = w // 2
            card_cy = round(h * 0.258)
            radius = max(18, round(w * 0.03))
            mask_cyan, border_cyan = _build_rounded_mask_and_frame(card_w, card_h, radius, (255, 229, 0))
            mask_gold, border_gold = _build_rounded_mask_and_frame(card_w, card_h, radius, (66, 197, 245))

            font = find_font(os.getenv("ICIV_CAPTION_FONT"))
            cap_color = os.getenv("ICIV_CAPTION_COLOR", "cyan").lower()
            if cap_color not in ("cyan", "gold"):
                cap_color = "cyan"

            log = work / "encode.log"
            render_mp4 = work / "render.mp4"
            args = [
                *FFMPEG,
                "-filter_threads", "2",
                "-f", "rawvideo", "-pix_fmt", "bgr24",
                "-s:v", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
                "-i", str(audio_master),
                "-map", "0:v:0", "-map", "1:a:0",
                "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
                "-c:v", "libx264", "-threads:v", "4",
                "-crf", "21", "-preset", "veryfast",
                "-pix_fmt", "yuv420p",
                "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                "-c:a", "aac", "-b:a", "192k", "-ar", str(HZ),
                "-movflags", "+faststart",
                str(render_mp4),
            ]

            prev_pose = None
            with log.open("wb") as err, subprocess.Popen(args, stdin=subprocess.PIPE, stderr=err) as proc:
                try:
                    for idx, (clip, scene_words, img_path) in enumerate(zip(clips, words, images, strict=True)):
                        n_frames = clip.end_frame - clip.first_frame
                        if n_frames <= 0:
                            continue
                        logger.info("[CloudPuppet] Scene %d/%d (%d frames)", idx + 1, len(clips), n_frames)
                        card_src = _load_card_image(img_path, card_w, card_h)
                        ch_src, cw_src = card_src.shape[:2]
                        pose = map_expression_to_pose(clip.spec.character_expression, idx)
                        pose_changed = pose != prev_pose
                        prev_pose = pose
                        use_gold = (idx % 2 == 1) or clip.spec.sfx_cue in ("ding", "bass_drop")
                        mask_cur = mask_gold if use_gold else mask_cyan
                        border_cur = border_gold if use_gold else border_cyan
                        captions = _CloudCaptions(scene_words, size, font, cap_color)
                        is_shake = clip.spec.motion_preset == "impact_shake" or clip.spec.sfx_cue == "bass_drop"

                        for local_i in range(n_frames):
                            g_idx = clip.first_frame + local_i
                            t = (g_idx + 0.5) / fps
                            u = local_i / max(1, n_frames - 1)
                            local_t = local_i / fps

                            frame = bg.frame(t)

                            # Layer 2: Upper glowing fact showcase card with Ken Burns + spring entrance.
                            zoom = 1.0 + 0.08 * (u if idx % 2 == 0 else (1.0 - u))
                            pan_x = (u - 0.5) * 0.05 * cw_src * (1 if idx % 2 == 0 else -1)
                            cw_crop = int(round(card_w / zoom))
                            ch_crop = int(round(card_h / zoom))
                            sx = int(np.clip((cw_src - cw_crop) / 2 + pan_x, 0, cw_src - cw_crop))
                            sy = int(np.clip((ch_src - ch_crop) / 2, 0, ch_src - ch_crop))
                            card_bgr = cv2.resize(
                                card_src[sy : sy + ch_crop, sx : sx + cw_crop],
                                (card_w, card_h),
                                interpolation=cv2.INTER_LINEAR,
                            )

                            # Spring scale/slide entrance on first 0.28s of beat.
                            enter = _spring_out(local_t / 0.28) if local_t < 0.28 else 1.0
                            shake_x = shake_y = 0
                            if is_shake and local_t < 0.25:
                                amp = (1.0 - local_t / 0.25) * 10.0
                                shake_x = int(round(math.sin(local_t * 62.0) * amp))
                                shake_y = int(round(math.cos(local_t * 53.0) * amp * 0.6))

                            cur_cx = card_cx + shake_x
                            cur_cy = card_cy + int(round((1.0 - enter) * -36)) + shake_y
                            # Blend rounded card onto canvas (only corners need alpha; fast integer path!).
                            x0, y0 = cur_cx - card_w // 2, cur_cy - card_h // 2
                            if 0 <= x0 and 0 <= y0 and x0 + card_w <= w and y0 + card_h <= h:
                                roi = frame[y0 : y0 + card_h, x0 : x0 + card_w]
                                a16 = mask_cur.astype(np.uint16)
                                # Copy opaque interior directly, alpha-blend only the rounded corners!
                                roi[:] = ((card_bgr.astype(np.uint16) * a16 + roi.astype(np.uint16) * (255 - a16)) >> 8).astype(np.uint8)
                            # Blend only the 4 glowing rim strips (skips blending 85% transparent interior).
                            strip = 48
                            bh, bw = border_cur.shape[:2]
                            bx0, by0 = cur_cx - bw // 2, cur_cy - bh // 2
                            if 0 <= bx0 and 0 <= by0 and bx0 + bw <= w and by0 + bh <= h:
                                for (sy, ey, sx, ex) in (
                                    (0, strip, 0, bw),
                                    (bh - strip, bh, 0, bw),
                                    (strip, bh - strip, 0, strip),
                                    (strip, bh - strip, bw - strip, bw),
                                ):
                                    p = border_cur[sy:ey, sx:ex]
                                    r = frame[by0 + sy : by0 + ey, bx0 + sx : bx0 + ex]
                                    pa = p[:, :, 3:4].astype(np.uint16)
                                    r[:] = ((p[:, :, :3].astype(np.uint16) * pa + r.astype(np.uint16) * (255 - pa)) >> 8).astype(np.uint8)

                            # Layer 3: Live talking Axiom host (breathing + RMS bounce + pose squash/stretch).
                            vis = frame_visemes[g_idx] if g_idx < len(frame_visemes) else "X"
                            blink = blinks[g_idx] if g_idx < len(blinks) else "open"
                            sprite = rig.sprite(pose, vis, blink)
                            rms = float(rms_env[g_idx]) if g_idx < len(rms_env) else 0.0

                            # Squash-and-stretch spring transition on pose switch (first 0.14s).
                            sx_scale, sy_scale = 1.0, 1.0
                            if pose_changed and local_t < 0.14:
                                p = math.sin((local_t / 0.14) * math.pi)
                                sy_scale = 1.0 + 0.065 * p
                                sx_scale = 1.0 - 0.045 * p
                            # Add subtle speech-RMS vertical pop.
                            breath_y = math.sin(t * 2.1) * 5.0
                            talk_y = -rms * 11.0
                            tilt_deg = math.sin(t * 1.45) * 1.2 + (rms * 1.6 * math.sin(t * 6.5))

                            sw_sp, sh_sp = sprite.shape[1], sprite.shape[0]
                            nw_sp = max(1, int(round(sw_sp * sx_scale)))
                            nh_sp = max(1, int(round(sh_sp * sy_scale)))
                            sp_work = cv2.resize(sprite, (nw_sp, nh_sp), interpolation=cv2.INTER_LINEAR) if (nw_sp != sw_sp or nh_sp != sh_sp) else sprite
                            if abs(tilt_deg) > 0.25:
                                m = cv2.getRotationMatrix2D((nw_sp / 2.0, nh_sp * 0.85), tilt_deg, 1.0)
                                sp_work = cv2.warpAffine(
                                    sp_work, m, (nw_sp, nh_sp),
                                    flags=cv2.INTER_LINEAR,
                                    borderMode=cv2.BORDER_CONSTANT,
                                    borderValue=(0, 0, 0, 0),
                                )
                            axiom_cx = round(w * 0.50)
                            axiom_bottom = h + int(round(breath_y + talk_y + 14))
                            _blit_bgra(frame, sp_work, axiom_cx, bottom_y=axiom_bottom)

                            # Layer 4: Kinetic captions cleanly in the unobstructed middle band.
                            captions.draw(frame, t)

                            # Crisp top progress bar (cyan -> gold).
                            prog_w = int(round(w * (g_idx + 1) / max(1, total_frames)))
                            bar_h = max(4, h // 240)
                            frame[:bar_h, :prog_w] = (255, 229, 0) if (g_idx / max(1, total_frames)) < 0.7 else (66, 197, 245)

                            proc.stdin.write(memoryview(frame))
                        captions.sprite.cache_clear()

                    proc.stdin.close()
                    if proc.wait():
                        raise pipe_error(log)
                except BrokenPipeError as exc:
                    raise pipe_error(log) from exc
                finally:
                    bg.close()
                    if proc.poll() is None:
                        proc.kill()

            duration = _verify_mp4(render_mp4, size, total_frames)
            measured_lufs = loudness(render_mp4)
            metadata: dict[str, Any] = {
                "engine_name": f"cloud_puppet_{lip_engine}",
                "duration_sec": duration,
                "loudness_lufs": measured_lufs,
                "whisper_words": sum(len(sw) for sw in words),
                "whisper_aligned_words": sum(not wd.estimated for sw in words for wd in sw),
                "scene_durations_ms": [round(c.samples * 1000 / HZ, 3) for c in clips],
            }
            if settings.keep_temp:
                metadata.update(
                    voice_path=str(narration_wav),
                    captions_path=str(work / "words.json"),
                )
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(render_mp4), str(output))
            logger.info(
                "[CloudPuppet] Rendered %s (%.2fs, %.2f LUFS, lips=%s, whisper=%d/%d)",
                output,
                duration,
                measured_lufs,
                lip_engine,
                metadata["whisper_aligned_words"],
                metadata["whisper_words"],
            )
            return metadata
    finally:
        if prev_music is None:
            os.environ.pop("ICIV_MUSIC", None)
        else:
            os.environ["ICIV_MUSIC"] = prev_music
