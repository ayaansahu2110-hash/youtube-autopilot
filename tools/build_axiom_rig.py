"""Build Axiom's reusable talking puppet rig from assets/character_sheet.png.

Generates:
  - assets/axiom_rig/pose_explaining.png
  - assets/axiom_rig/pose_shocked.png
  - assets/axiom_rig/pose_curious.png
  - assets/axiom_rig/pose_smirk.png
  - assets/axiom_rig/mouths/{A,B,C,D,E,F,G,H,X}.png   (9 Rhubarb Lip Sync visemes)
  - assets/axiom_rig/eyes/{blink_half,blink_closed}.png
  - assets/axiom_rig/rig_config.json
  - assets/axiom_rig/rig_preview.png                 (Visual QA contact sheet)

Usage:
  .venv\\Scripts\\python.exe tools/build_axiom_rig.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
SHEET_PATH = REPO_ROOT / "assets" / "character_sheet.png"
RIG_DIR = REPO_ROOT / "assets" / "axiom_rig"
MOUTHS_DIR = RIG_DIR / "mouths"
EYES_DIR = RIG_DIR / "eyes"

OUTLINE = (28, 31, 38, 255)       # #1C1F26 matte charcoal
MOUTH_DARK = (92, 31, 35, 255)    # warm deep mouth interior
TONGUE = (219, 108, 112, 255)     # warm coral tongue
TEETH = (250, 251, 253, 255)      # crisp white teeth
TEETH_SHADE = (224, 230, 238, 255)
LIP_LINE = (165, 96, 72, 255)     # subtle lower-lip shade


def _extract_pose_rgba(
    crop_bgr: np.ndarray,
    bg_bgr: np.ndarray,
    *,
    target_h: int = 600,
    extra_bg_seeds: list[tuple[int, int]] | None = None,
    clean_lower_tee_patch: bool = False,
) -> Image.Image:
    """Cut out Axiom with exterior flood-fill + anti-aliased alpha feathering."""
    h, w = crop_bgr.shape[:2]
    work_bgr = crop_bgr.copy()

    # Compute foreground mask from exterior flood-fill FIRST (keeps white tee opaque!).
    diff = np.linalg.norm(work_bgr.astype(np.float32) - bg_bgr.astype(np.float32), axis=2)
    mask = (diff < 22).astype(np.uint8)
    flood_buf = np.zeros((h + 2, w + 2), np.uint8)

    # Flood-fill strictly from exterior border edges (keeps white tee & eye sclera 100% opaque).
    for x in range(w):
        if mask[0, x] == 1:
            cv2.floodFill(mask, flood_buf, (x, 0), 2)
        if mask[h - 1, x] == 1:
            cv2.floodFill(mask, flood_buf, (x, h - 1), 2)
    for y in range(h):
        if mask[y, 0] == 1:
            cv2.floodFill(mask, flood_buf, (0, y), 2)
        if mask[y, w - 1] == 1:
            cv2.floodFill(mask, flood_buf, (w - 1, y), 2)

    # Optional explicit interior background seeds (e.g., gap between arm and torso on curious pose).
    if extra_bg_seeds:
        for sx, sy in extra_bg_seeds:
            if 0 <= sx < w and 0 <= sy < h and mask[sy, sx] == 1:
                cv2.floodFill(mask, flood_buf, (sx, sy), 2)

    ext = mask == 2
    if clean_lower_tee_patch:
        # Force the interior tee sliver right under the buckle to stay opaque & clean off-white.
        y0, y1 = int(h * 0.85), int(h * 0.945)
        x0, x1 = int(w * 0.40), int(w * 0.60)
        ext[y0:y1, x0:x1] = False
        roi = work_bgr[y0:y1, x0:x1]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        smudge = (hsv[:, :, 1] < 35) & (gray > 75) & (gray < 238)
        roi[smudge] = np.array([245, 243, 240], dtype=np.uint8)
        work_bgr[y0:y1, x0:x1] = roi
    fg = (~ext).astype(np.float32)

    # Anti-aliased soft alpha edge (remove faint gray halo without eating dark outlines).
    dist_in = cv2.distanceTransform((fg > 0.5).astype(np.uint8), cv2.DIST_L2, 3)
    halo = (dist_in <= 2.3) & (diff < 34)
    fg[halo] = np.clip((diff[halo] - 13.0) / 21.0, 0.0, 1.0)
    alpha = (np.clip(cv2.GaussianBlur(fg, (3, 3), 0.7), 0.0, 1.0) * 255.0).astype(np.uint8)
    alpha[dist_in > 2.6] = 255

    # Slight edge decontamination to pull residual gray fringe back toward dark ink outline.
    rgba = cv2.cvtColor(work_bgr, cv2.COLOR_BGR2RGBA)
    edge = (alpha > 0) & (alpha < 210)
    for c in range(3):
        rgba[:, :, c] = np.where(
            edge,
            np.clip((rgba[:, :, c].astype(np.float32) - bg_bgr[2 - c] * (1.0 - alpha / 255.0)) / np.maximum(alpha / 255.0, 0.35), 0, 255),
            rgba[:, :, c],
        ).astype(np.uint8)
    rgba[:, :, 3] = alpha

    im = Image.fromarray(rgba)
    scale = target_h / h
    new_w = int(round(w * scale))
    return im.resize((new_w, target_h), Image.Resampling.LANCZOS)


def _sample_skin_hex(pose_img: Image.Image, mouth_rect: dict[str, int]) -> str:
    """Sample median warm skin color right beside the mouth region for clean seamless masking."""
    arr = np.asarray(pose_img)
    cx, cy = mouth_rect["x"], mouth_rect["y"]
    rw = mouth_rect["width"]
    pts = []
    for dx in (-rw // 2 - 14, -rw // 2 - 8, rw // 2 + 8, rw // 2 + 14):
        for dy in (-6, 0, 6):
            px, py = cx + dx, cy + dy
            if 0 <= px < arr.shape[1] and 0 <= py < arr.shape[0] and arr[py, px, 3] > 240:
                pts.append(arr[py, px, :3])
    if not pts:
        return "#E8B896"
    med = np.median(np.array(pts, dtype=np.float32), axis=0).astype(int)
    return f"#{med[0]:02X}{med[1]:02X}{med[2]:02X}"


def _draw_viseme(viseme: str, size: tuple[int, int] = (240, 180)) -> Image.Image:
    """Render one crisp 2x-supersampled Rhubarb Lip Sync mouth viseme (transparent RGBA)."""
    w, h = size[0] * 2, size[1] * 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, cy = w // 2, h // 2
    lw = 14

    if viseme == "A":
        # Closed lips (M, B, P) — gentle pressed line.
        d.arc([cx - 125, cy - 30, cx + 125, cy + 44], start=16, end=164, fill=OUTLINE, width=lw + 2)
        d.arc([cx - 70, cy + 16, cx + 70, cy + 56], start=20, end=160, fill=LIP_LINE, width=7)

    elif viseme == "X":
        # Idle / relaxed gentle smile.
        d.arc([cx - 120, cy - 68, cx + 120, cy + 54], start=18, end=162, fill=OUTLINE, width=lw)
        d.arc([cx - 60, cy + 28, cx + 60, cy + 66], start=22, end=158, fill=LIP_LINE, width=6)

    elif viseme == "B":
        # Slightly open, clenched/consonants (K, S, T, D, G, etc.) — crisp teeth bar.
        box = [cx - 124, cy - 42, cx + 124, cy + 44]
        d.rounded_rectangle(box, radius=34, fill=TEETH, outline=OUTLINE, width=lw)
        d.line([(cx - 110, cy + 2), (cx + 110, cy + 2)], fill=OUTLINE, width=8)
        d.line([(cx - 105, cy - 18), (cx + 105, cy - 18)], fill=TEETH_SHADE, width=6)

    elif viseme == "C":
        # Open-mid (EH, AE, vowel transitions).
        outer = [cx - 128, cy - 68, cx + 128, cy + 78]
        d.chord(outer, start=0, end=180, fill=MOUTH_DARK)
        d.rounded_rectangle(outer, radius=62, fill=MOUTH_DARK, outline=OUTLINE, width=lw)
        # Upper teeth strip
        d.rounded_rectangle([cx - 98, cy - 58, cx + 98, cy - 18], radius=14, fill=TEETH)
        # Tongue arc
        d.pieslice([cx - 90, cy + 8, cx + 90, cy + 112], start=180, end=360, fill=TONGUE)
        # Crisp outer stroke on top
        d.rounded_rectangle(outer, radius=62, outline=OUTLINE, width=lw)

    elif viseme == "D":
        # Wide open (AA, AH, excited exclamation).
        outer = [cx - 134, cy - 114, cx + 134, cy + 122]
        d.ellipse(outer, fill=MOUTH_DARK, outline=OUTLINE, width=lw)
        # Upper teeth
        d.chord([cx - 108, cy - 106, cx + 108, cy - 16], start=180, end=360, fill=TEETH)
        d.rounded_rectangle([cx - 96, cy - 92, cx + 96, cy - 42], radius=16, fill=TEETH)
        # Big warm tongue
        d.ellipse([cx - 88, cy + 14, cx + 88, cy + 138], fill=TONGUE)
        # Lower tiny teeth hint
        d.rounded_rectangle([cx - 66, cy + 86, cx + 66, cy + 112], radius=10, fill=TEETH_SHADE)
        # Mask lower tongue overflow cleanly
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).ellipse(outer, fill=255)
        clipped = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        clipped.paste(img, (0, 0), mask)
        img = clipped
        ImageDraw.Draw(img).ellipse(outer, outline=OUTLINE, width=lw)

    elif viseme == "E":
        # Rounded mid (OH, ER, AU).
        outer = [cx - 88, cy - 76, cx + 88, cy + 80]
        d.ellipse(outer, fill=MOUTH_DARK, outline=OUTLINE, width=lw)
        d.rounded_rectangle([cx - 58, cy - 64, cx + 58, cy - 30], radius=12, fill=TEETH)
        d.ellipse([cx - 58, cy + 12, cx + 58, cy + 92], fill=TONGUE)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).ellipse(outer, fill=255)
        clipped = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        clipped.paste(img, (0, 0), mask)
        img = clipped
        ImageDraw.Draw(img).ellipse(outer, outline=OUTLINE, width=lw)

    elif viseme == "F":
        # Lip-bite (F, V) — upper teeth tucked on lower lip.
        outer = [cx - 118, cy - 36, cx + 118, cy + 50]
        d.rounded_rectangle(outer, radius=38, fill=MOUTH_DARK, outline=OUTLINE, width=lw)
        d.rounded_rectangle([cx - 92, cy - 28, cx + 92, cy + 14], radius=12, fill=TEETH)
        # Lower lip puff overlapping teeth slightly
        d.arc([cx - 102, cy - 4, cx + 102, cy + 62], start=10, end=170, fill=LIP_LINE, width=18)
        d.rounded_rectangle(outer, radius=38, outline=OUTLINE, width=lw)

    elif viseme == "G":
        # L / tongue visible behind slightly open teeth.
        outer = [cx - 122, cy - 58, cx + 122, cy + 68]
        d.rounded_rectangle(outer, radius=48, fill=MOUTH_DARK, outline=OUTLINE, width=lw)
        d.rounded_rectangle([cx - 94, cy - 48, cx + 94, cy - 10], radius=12, fill=TEETH)
        # Raised tongue tip touching behind upper teeth
        d.ellipse([cx - 72, cy - 14, cx + 72, cy + 78], fill=TONGUE)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle(outer, radius=48, fill=255)
        clipped = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        clipped.paste(img, (0, 0), mask)
        img = clipped
        ImageDraw.Draw(img).rounded_rectangle(outer, radius=48, outline=OUTLINE, width=lw)

    elif viseme == "H":
        # Tight O / W / OO puckered mouth.
        outer = [cx - 56, cy - 54, cx + 56, cy + 56]
        d.ellipse(outer, fill=MOUTH_DARK, outline=OUTLINE, width=lw)
        d.ellipse([cx - 32, cy + 12, cx + 32, cy + 62], fill=TONGUE)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).ellipse(outer, fill=255)
        clipped = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        clipped.paste(img, (0, 0), mask)
        img = clipped
        ImageDraw.Draw(img).ellipse(outer, outline=OUTLINE, width=lw)

    return img.resize(size, Image.Resampling.LANCZOS)


def _draw_blink(kind: str, size: tuple[int, int] = (140, 120)) -> Image.Image:
    """Render a reusable eyelid blink overlay (tinted to pose skin tone at runtime)."""
    w, h = size[0] * 2, size[1] * 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # Neutral warm skin default (#E8B896) — renderer re-tints to each pose's exact skin tone.
    skin = (232, 184, 150, 255)
    lid_shade = (205, 152, 118, 255)
    if kind == "blink_half":
        d.ellipse([10, -h * 0.45, w - 10, h * 0.56], fill=skin)
        d.arc([16, int(h * 0.20), w - 16, int(h * 0.56)], start=12, end=168, fill=OUTLINE, width=16)
        d.arc([30, int(h * 0.10), w - 30, int(h * 0.42)], start=18, end=162, fill=lid_shade, width=7)
    else:
        # Full closed blink covering entire eye oval cleanly.
        d.ellipse([8, 8, w - 8, h - 8], fill=skin)
        d.arc([20, int(h * 0.28), w - 20, int(h * 0.72)], start=15, end=165, fill=OUTLINE, width=18)
        d.arc([36, int(h * 0.20), w - 36, int(h * 0.54)], start=22, end=158, fill=lid_shade, width=7)
    return img.resize(size, Image.Resampling.LANCZOS)


def apply_skin_patch(
    base_rgba: Image.Image,
    mouth_cfg: dict[str, Any],
    skin_hex: str,
) -> Image.Image:
    """Cover baked-in mouth cleanly with a soft feathered ellipse matching pose skin tone."""
    out = base_rgba.copy()
    w, h = out.size
    rgb = tuple(int(skin_hex.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
    cx, cy = int(mouth_cfg["x"]), int(mouth_cfg["y"])
    mw, mh = int(mouth_cfg["cover_width"]), int(mouth_cfg["cover_height"])
    tilt = float(mouth_cfg.get("tilt_deg", 0.0))

    patch = Image.new("RGBA", (mw + 24, mh + 24), (0, 0, 0, 0))
    mask = Image.new("L", (mw + 24, mh + 24), 0)
    ImageDraw.Draw(mask).ellipse([10, 10, mw + 14, mh + 14], fill=255)
    mask_arr = cv2.GaussianBlur(np.asarray(mask), (11, 11), 3.0)
    patch_arr = np.zeros((mh + 24, mw + 24, 4), dtype=np.uint8)
    patch_arr[:, :, 0] = rgb[0]
    patch_arr[:, :, 1] = rgb[1]
    patch_arr[:, :, 2] = rgb[2]
    patch_arr[:, :, 3] = mask_arr
    patch_img = Image.fromarray(patch_arr)
    if abs(tilt) > 0.2:
        patch_img = patch_img.rotate(-tilt, resample=Image.Resampling.BICUBIC, expand=True)
    out.alpha_composite(patch_img, (cx - patch_img.width // 2, cy - patch_img.height // 2))
    return out


def _compose_preview(
    poses: dict[str, Image.Image],
    rig_cfg: dict[str, Any],
    mouths: dict[str, Image.Image],
    blinks: dict[str, Image.Image],
) -> Image.Image:
    """Build visual QA contact sheet: 4 poses (closed + speaking + blinking) + 9 visemes row."""
    cell_w, cell_h = 360, 420
    cols = 4
    sheet = Image.new("RGB", (cols * cell_w, cell_h * 2 + 160), (18, 22, 30))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("arialbd.ttf", 18)
        small = ImageFont.truetype("arial.ttf", 14)
    except OSError:
        font = ImageFont.load_default()
        small = font

    order = ["explaining", "shocked", "curious", "smirk"]
    for col, key in enumerate(order):
        pcfg = rig_cfg["poses"][key]
        base = poses[key]
        # Row 0: Talking (viseme D / C / B / E)
        test_vis = {"explaining": "C", "shocked": "D", "curious": "E", "smirk": "B"}[key]
        talking = apply_skin_patch(base, pcfg["mouth"], pcfg["skin_mask_color"])
        m_img = mouths[test_vis].resize(
            (pcfg["mouth"]["width"], pcfg["mouth"]["height"]), Image.Resampling.LANCZOS
        )
        if abs(pcfg["mouth"].get("tilt_deg", 0)) > 0.2:
            m_img = m_img.rotate(-pcfg["mouth"]["tilt_deg"], resample=Image.Resampling.BICUBIC, expand=True)
        talking.alpha_composite(
            m_img,
            (pcfg["mouth"]["x"] - m_img.width // 2, pcfg["mouth"]["y"] - m_img.height // 2),
        )
        talking.thumbnail((cell_w - 20, cell_h - 40), Image.Resampling.LANCZOS)
        sheet.paste(
            talking.convert("RGB"),
            (col * cell_w + (cell_w - talking.width) // 2, 30 + (cell_h - 40 - talking.height) // 2),
            talking.split()[3],
        )
        draw.text((col * cell_w + 14, 8), f"{key.upper()} (viseme {test_vis})", fill=(0, 229, 255), font=font)

        # Row 1: Closed blink + idle viseme A/X
        blinked = apply_skin_patch(base, pcfg["mouth"], pcfg["skin_mask_color"])
        m_idle = mouths["X"].resize(
            (pcfg["mouth"]["width"], pcfg["mouth"]["height"]), Image.Resampling.LANCZOS
        )
        if abs(pcfg["mouth"].get("tilt_deg", 0)) > 0.2:
            m_idle = m_idle.rotate(-pcfg["mouth"]["tilt_deg"], resample=Image.Resampling.BICUBIC, expand=True)
        blinked.alpha_composite(
            m_idle,
            (pcfg["mouth"]["x"] - m_idle.width // 2, pcfg["mouth"]["y"] - m_idle.height // 2),
        )
        skin_rgb = tuple(int(pcfg["skin_mask_color"].lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
        for eye in pcfg["eyes"]:
            b_img = blinks["blink_closed"].resize((eye["width"], eye["height"]), Image.Resampling.LANCZOS)
            # Re-tint skin fill to pose skin tone.
            arr = np.asarray(b_img).copy()
            is_skin = (arr[:, :, 3] > 200) & (arr[:, :, 0] > 180) & (arr[:, :, 1] > 130)
            arr[is_skin, 0], arr[is_skin, 1], arr[is_skin, 2] = skin_rgb
            b_tinted = Image.fromarray(arr)
            if abs(eye.get("tilt_deg", 0)) > 0.2:
                b_tinted = b_tinted.rotate(-eye["tilt_deg"], resample=Image.Resampling.BICUBIC, expand=True)
            blinked.alpha_composite(
                b_tinted, (eye["x"] - b_tinted.width // 2, eye["y"] - b_tinted.height // 2)
            )
        blinked.thumbnail((cell_w - 20, cell_h - 40), Image.Resampling.LANCZOS)
        sheet.paste(
            blinked.convert("RGB"),
            (col * cell_w + (cell_w - blinked.width) // 2, cell_h + 30 + (cell_h - 40 - blinked.height) // 2),
            blinked.split()[3],
        )
        draw.text((col * cell_w + 14, cell_h + 8), f"{key.upper()} (blink + X)", fill=(245, 197, 66), font=font)

    # Row 2: All 9 Rhubarb viseme overlays strip
    strip_y = cell_h * 2 + 12
    draw.text((16, strip_y), "RHUBARB LIP SYNC VISEMES (A-H, X)", fill=(255, 255, 255), font=font)
    vis_order = ["A", "B", "C", "D", "E", "F", "G", "H", "X"]
    slot_w = sheet.width // len(vis_order)
    for i, v in enumerate(vis_order):
        m = mouths[v].resize((104, 78), Image.Resampling.LANCZOS)
        px = i * slot_w + (slot_w - 104) // 2
        py = strip_y + 36
        draw.rounded_rectangle([px - 10, py - 8, px + 114, py + 108], radius=12, fill=(232, 184, 150))
        sheet.paste(m.convert("RGB"), (px, py), m.split()[3])
        draw.text((px + 44, py + 84), v, fill=(28, 31, 38), font=font)
        draw.text((px + 6, strip_y + 130), "", fill=(200, 200, 200), font=small)

    return sheet


def build_rig() -> Path:
    if not SHEET_PATH.is_file():
        raise FileNotFoundError(f"Character sheet not found: {SHEET_PATH}")

    RIG_DIR.mkdir(parents=True, exist_ok=True)
    MOUTHS_DIR.mkdir(parents=True, exist_ok=True)
    EYES_DIR.mkdir(parents=True, exist_ok=True)

    src = cv2.imread(str(SHEET_PATH))
    bg_bgr = np.median(
        np.concatenate([src[0, :, :], src[-1, :, :], src[:, 0, :], src[:, -1, :]], axis=0),
        axis=0,
    )

    # Exact calibrated crops from assets/character_sheet.png (1344x756) -> normalized height 600px.
    crop_specs: dict[str, dict[str, Any]] = {
        "explaining": {
            "crop": src[64:395, 42:265],
            "extra_bg_seeds": [],
            "clean_lower_tee_patch": False,
            "mouth": {"x": 201, "y": 280, "width": 70, "height": 52, "cover_width": 78, "cover_height": 38, "tilt_deg": 0.0},
            "eyes": [
                {"x": 160, "y": 212, "width": 54, "height": 52, "tilt_deg": 0.0},
                {"x": 243, "y": 212, "width": 54, "height": 52, "tilt_deg": 0.0},
            ],
        },
        "shocked": {
            "crop": src[40:370, 730:980],
            "extra_bg_seeds": [],
            "clean_lower_tee_patch": False,
            "mouth": {"x": 230, "y": 336, "width": 84, "height": 68, "cover_width": 84, "cover_height": 78, "tilt_deg": 0.0},
            "eyes": [
                {"x": 184, "y": 239, "width": 62, "height": 62, "tilt_deg": 0.0},
                {"x": 278, "y": 239, "width": 62, "height": 62, "tilt_deg": 0.0},
            ],
        },
        "curious": {
            "crop": src[56:370, 1002:1306],
            # Seed the enclosed neutral-gray gap between Axiom's left arm/magnifying glass and torso.
            "extra_bg_seeds": [(86, 222), (82, 240), (74, 270)],
            "clean_lower_tee_patch": False,
            "mouth": {"x": 234, "y": 340, "width": 64, "height": 48, "cover_width": 58, "cover_height": 34, "tilt_deg": -7.0},
            # Left eye sits behind the magnifying glass lens, so blink ONLY the unobstructed right eye.
            "eyes": [
                {"x": 284, "y": 245, "width": 68, "height": 56, "tilt_deg": -7.0},
            ],
        },
        "smirk": {
            "crop": src[384:718, 708:998],
            "extra_bg_seeds": [],
            "clean_lower_tee_patch": False,
            "mouth": {"x": 278, "y": 304, "width": 82, "height": 58, "cover_width": 116, "cover_height": 54, "tilt_deg": -14.0},
            "eyes": [
                {"x": 213, "y": 238, "width": 58, "height": 46, "tilt_deg": -11.0},
                {"x": 301, "y": 223, "width": 62, "height": 46, "tilt_deg": -11.0},
            ],
        },
    }

    poses: dict[str, Image.Image] = {}
    rig_cfg: dict[str, Any] = {
        "schema_version": "1.0",
        "character_id": "axiom_v3",
        "source_sheet": "assets/character_sheet.png",
        "outline_color": "#1C1F26",
        "default_pose": "explaining",
        "blink_interval_sec": [3.2, 4.8],
        "blink_duration_sec": 0.14,
        "visemes": ["A", "B", "C", "D", "E", "F", "G", "H", "X"],
        "mouth_files": {v: f"mouths/{v}.png" for v in ["A", "B", "C", "D", "E", "F", "G", "H", "X"]},
        "eye_files": {
            "half": "eyes/blink_half.png",
            "closed": "eyes/blink_closed.png",
        },
        "poses": {},
    }

    for key, spec in crop_specs.items():
        pose_im = _extract_pose_rgba(
            spec["crop"],
            bg_bgr,
            target_h=600,
            extra_bg_seeds=spec["extra_bg_seeds"],
            clean_lower_tee_patch=spec["clean_lower_tee_patch"],
        )
        pose_path = RIG_DIR / f"pose_{key}.png"
        pose_im.save(pose_path, format="PNG")
        poses[key] = pose_im
        skin_hex = _sample_skin_hex(pose_im, spec["mouth"])
        rig_cfg["poses"][key] = {
            "file": pose_path.name,
            "width": pose_im.width,
            "height": pose_im.height,
            "skin_mask_color": skin_hex,
            "mouth": spec["mouth"],
            "eyes": spec["eyes"],
        }

    mouths: dict[str, Image.Image] = {}
    for v in rig_cfg["visemes"]:
        m_im = _draw_viseme(v)
        m_im.save(MOUTHS_DIR / f"{v}.png", format="PNG")
        mouths[v] = m_im

    blinks: dict[str, Image.Image] = {}
    for kind in ("blink_half", "blink_closed"):
        b_im = _draw_blink(kind)
        b_im.save(EYES_DIR / f"{kind}.png", format="PNG")
        blinks[kind] = b_im

    cfg_path = RIG_DIR / "rig_config.json"
    cfg_path.write_text(json.dumps(rig_cfg, indent=2), encoding="utf-8")

    preview = _compose_preview(poses, rig_cfg, mouths, blinks)
    preview_path = RIG_DIR / "rig_preview.png"
    preview.save(preview_path, format="PNG")

    print(f"[OK] Built Axiom talking puppet rig -> {RIG_DIR}")
    print(f"     Poses: {list(poses.keys())} | Visemes: {len(mouths)} | Blinks: {len(blinks)}")
    print(f"     Preview: {preview_path}")
    return preview_path


if __name__ == "__main__":
    build_rig()
