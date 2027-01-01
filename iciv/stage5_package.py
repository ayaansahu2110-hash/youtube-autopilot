"""Stage 5 (Packaging): High-CTR metadata, character-anchored thumbnail, Pillow text, and Vision QC.

Image requests use the selected provider. Gemini handles text metadata and optional Vision QC.
All temporary files are strictly scoped under `TEMP_WORK_DIR`.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic import BaseModel, ConfigDict, Field

from iciv.character import (
    format_character_style_lock,
    load_character_bible,
    require_character_sheet,
)
from iciv.config import ICIVSettings, get_settings
from iciv.gemini_client import GeminiClient
from iciv.image_providers import GRID_MODES, ImageSession
from iciv.image_providers.batch_drop import BatchDropProvider, Job
from iciv.schemas import FormatType, IdeaSpec, PackagingSpec, StoryboardSpec, TitleCandidate
from iciv.stage1_idea import load_idea
from iciv.stage2_concept import load_storyboard

logger = logging.getLogger(__name__)

MAX_THUMB_BYTES = 1_799_999
ACCENT_CYAN = (0, 229, 255)  # #00E5FF
ACCENT_GOLD = (245, 197, 66)  # #F5C542
TEXT_WHITE = (255, 255, 255)
INK_DARK = (10, 14, 22)

_FONT_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\impact.ttf",
    r"C:\Windows\Fonts\ariblk.ttf",
    r"C:\Windows\Fonts\seguibl.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "Impact",
    "Arial Black",
    "Segoe UI Black",
    "DejaVuSans-Bold",
)


class _MetadataLLMResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title_candidates: list[TitleCandidate] = Field(..., min_length=5, max_length=5)
    selected_title: str = Field(..., min_length=5, max_length=80)
    thumbnail_hook_text: str = Field(..., min_length=2, max_length=50)
    thumbnail_prompt: str = Field(..., min_length=20, max_length=1600)
    description: str = Field(..., min_length=20, max_length=4500)
    tags: list[str] = Field(..., min_length=4, max_length=15)
    pinned_comment: str = Field(..., min_length=10, max_length=800)


class _HookCorrection(BaseModel):
    corrected_hook_text: str = Field(..., min_length=2, max_length=50)


class _ThumbnailQCPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mobile_legibility: int = Field(..., ge=1, le=10)
    character_match: int = Field(..., ge=1, le=10)
    visual_pop: int = Field(..., ge=1, le=10)
    fact_accuracy: int = Field(..., ge=1, le=10)
    corrected_hook_text: str = Field(default="", max_length=50)
    issues: list[str] = Field(default_factory=list)
    corrective_notes: str = Field(default="")

    @property
    def overall_score(self) -> float:
        return round(
            (self.mobile_legibility + self.character_match + self.visual_pop + self.fact_accuracy)
            / 4,
            2,
        )

    @property
    def min_score(self) -> int:
        return min(
            self.mobile_legibility, self.character_match, self.visual_pop, self.fact_accuracy
        )


_METADATA_SYSTEM_INSTRUCTION = (
    "You are a Senior YouTube Packaging & CTR Strategist for CurioAxiom (science, history, "
    "psychology, engineering). You craft punchy, curiosity-gap titles under 55 characters for "
    "mobile feeds, complementary 2-4 word ALL-CAPS thumbnail hooks that NEVER repeat the title, "
    "truthful high-contrast visual thumbnail briefs starring the mascot Axiom, and sharp "
    "comment-triggering pinned questions. Zero misleading clickbait."
)


def _trim_title(title: str, max_len: int = 55) -> str:
    clean = " ".join((title or "").split()).strip(" -|:")
    if len(clean) <= max_len:
        return clean
    clipped = clean[:max_len].rsplit(" ", 1)[0].strip(" -|:,;")
    return clipped if len(clipped) >= 12 else clean[:max_len].strip()


def _normalize_hook_text(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9!?'\-\s]", " ", text or "").upper()
    words = [w for w in cleaned.split() if w]
    if not words:
        return "WAIT WHAT?!"
    return " ".join(words[:4])


def _normalize_description(description: str, video_format: FormatType) -> str:
    desc = (description or "").strip()
    if video_format == "shorts":
        if "#shorts" not in desc.lower():
            desc = f"{desc}\n\n#Shorts".strip()
    else:
        desc = re.sub(r"(?i)(?:^|\s)#shorts\b", "", desc).strip()
    return desc[:5000]


def _normalize_tags(tags: list[str], idea: IdeaSpec, storyboard: StoryboardSpec) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    pool = [
        *tags,
        *storyboard.tags,
        idea.winner.category,
        "CurioAxiom",
        "science facts",
        "explained",
    ]
    for raw in pool:
        t = " ".join(str(raw).strip().lstrip("#").split())
        if not t:
            continue
        key = t.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(t[:60])
        if len(ordered) >= 12:
            break
    return ordered


def _build_metadata_prompt(
    idea: IdeaSpec,
    storyboard: StoryboardSpec,
    bible: dict[str, Any],
    video_format: FormatType,
) -> str:
    w = idea.winner
    shorts_rule = (
        "Append `#Shorts` at the end of `description` (and NOT inside `selected_title`)."
        if video_format == "shorts"
        else "Do NOT include `#Shorts` anywhere in `title` or `description` (this is 16:9 long-form)."
    )
    return (
        f"Generate high-CTR YouTube packaging metadata for this CurioAxiom {video_format.upper()} video.\n\n"
        f"WINNING IDEA:\n"
        f"- Topic Title: {w.title}\n"
        f"- Category: {w.category}\n"
        f"- Core Fact: {w.core_fact}\n"
        f"- Key Mechanism: {w.key_mechanism}\n"
        f"- Why Mind-Blowing: {w.why_mind_blowing}\n"
        f"- Storyboard Hook: {storyboard.scenes[0].spoken_line}\n"
        f"- Full Script: {storyboard.full_script[:1400]}\n\n"
        f"MASCOT IDENTITY ({bible['name']}):\n"
        f"- {bible['appearance']['archetype']}\n"
        f"- {bible['outfit']['outerwear']}, {bible['appearance']['signature_accessory']}, "
        f"{bible['appearance']['distinguishing_mark']}.\n\n"
        "STRICT PACKAGING RULES:\n"
        "1. `title_candidates`: EXACTLY 5 distinct high-CTR title options with curiosity_score (1-10), "
        "char_count, and brief rationale. Aim for <= 55 chars each, zero clickbait lies.\n"
        "2. `selected_title`: Pick the #1 highest-CTR mobile title, STRICTLY <= 55 characters.\n"
        "3. `thumbnail_hook_text`: 2 to 4 ALL-CAPS punchy words that COMPLEMENT (never duplicate words from) "
        "`selected_title`. The hook MUST accurately describe the real physical or historical mechanism "
        "shown. Zero exaggeration, physically false claims or invented historical causes. "
        "For a helium film crossing a beaker rim, use 'OVER THE RIM!' Never imply passage through solid glass.\n"
        "4. `thumbnail_prompt`: Describe a dramatic TEXT-FREE 16:9 illustration featuring an extreme close-up "
        "of expressive Axiom on the LEFT third reacting in shock/awe toward the glowing core visual phenomenon "
        "dominating the RIGHT two thirds, high-contrast rim lighting, zero text, zero numbers, zero watermarks.\n"
        f"5. `description`: 2-line curiosity hook + brief factual context + subtle subscribe CTA. {shorts_rule}\n"
        "6. `tags`: 8 to 12 focused topic keywords (no '#' symbols).\n"
        "7. `pinned_comment`: One sharp, curiosity-driven question tied directly to the fact to spark comments.\n"
    )


def _compose_thumbnail_image_prompt(
    thumbnail_prompt: str,
    bible: dict[str, Any],
    *,
    corrective_notes: str | None = None,
) -> str:
    style_lock = format_character_style_lock(bible)
    fix = f"\nMANDATORY QC FIXES:\n{corrective_notes.strip()}\n" if corrective_notes else ""
    return (
        "Use the attached official character sheet (`assets/character_sheet.png`) as the EXACT visual "
        "reference for Axiom.\n\n"
        "THUMBNAIL COMPOSITION LOCK (16:9 HIGH-CTR):\n"
        "- EXTREME CLOSE-UP expressive Axiom face positioned on the LEFT third (shocked/mind-blown or intense "
        "awe, eyes large and unobstructed, electric cyan forehead visor glowing, matte charcoal jacket collar "
        "and soft gold lapel emblem visible).\n"
        "- Dramatic glowing scientific/historical hero subject dominating the OPPOSITE RIGHT two thirds.\n"
        "- Ultra-high contrast cinematic rim lighting, crisp figure-ground separation, rich uncluttered dark "
        "upper-right corner space reserved for overlaid typography later.\n"
        f"- Scene Brief: {thumbnail_prompt.strip()}\n"
        f"{fix}\n"
        f"{style_lock}\n\n"
        "ABSOLUTE RULE: ZERO text, ZERO letters, ZERO numbers, ZERO labels, ZERO speech bubbles, ZERO watermarks."
    )


def _load_bold_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    logger.warning("No bold TTF font found; falling back to Pillow default bitmap font.")
    return ImageFont.load_default()


def _wrap_hook_lines(
    text: str,
    draw: ImageDraw.ImageDraw,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    if len(words) <= 2:
        return words if len(" ".join(words)) > 10 else [" ".join(words)]
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}".strip()
        bbox = draw.textbbox((0, 0), trial, font=font)
        if cur and (bbox[2] - bbox[0]) > max_width:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines[:3]


def _compose_cloud_puppet_raw_thumbnail(
    run_dir: Path, cfg: ICIVSettings, out_path: Path
) -> Path:
    """Compose a 1280x720 high-CTR hero base image from Axiom's shocked rig pose + best fact image."""
    import cv2
    import numpy as np
    from PIL import ImageFilter

    scene_files = sorted((run_dir / "scenes").glob("scene_*.png"))
    best_scene: Path | None = None
    best_score = -1.0
    for p in scene_files:
        try:
            arr = cv2.imread(str(p))
            if arr is None:
                continue
            gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
            score = float(cv2.Laplacian(gray, cv2.CV_64F).var()) + float(gray.std()) * 2.0
            if score > best_score:
                best_score = score
                best_scene = p
        except Exception:
            continue

    canvas = Image.new("RGBA", (1280, 720), (16, 20, 28, 255))
    if best_scene is not None:
        with Image.open(best_scene) as sc:
            bg = ImageOps.fit(sc.convert("RGB"), (1280, 720), method=Image.Resampling.LANCZOS)
        # Keep the right two-thirds vivid, darken left side slightly so Axiom pops immediately.
        bg_arr = np.asarray(bg, dtype=np.float32)
        grad = np.clip(np.linspace(0.32, 0.96, 1280, dtype=np.float32), 0.3, 1.0)[None, :, None]
        bg_graded = Image.fromarray(np.clip(bg_arr * grad, 0, 255).astype(np.uint8)).convert("RGBA")
        canvas = bg_graded

    # Soft cyan rim aura on left third behind Axiom's shocked face.
    aura = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
    ImageDraw.Draw(aura).ellipse([40, 40, 560, 680], fill=(0, 229, 255, 115))
    aura = aura.filter(ImageFilter.GaussianBlur(radius=65))
    canvas = Image.alpha_composite(canvas, aura)

    shocked_path = cfg.assets_dir / "axiom_rig" / "pose_shocked.png"
    if shocked_path.is_file():
        with Image.open(shocked_path) as ax:
            ax_rgba = ax.convert("RGBA")
        target_h = 690
        new_w = int(round(ax_rgba.width * (target_h / ax_rgba.height)))
        ax_rgba = ax_rgba.resize((new_w, target_h), Image.Resampling.LANCZOS)
        canvas.alpha_composite(ax_rgba, (max(0, 275 - new_w // 2), 720 - target_h + 12))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out_path, format="PNG")
    return out_path


def _save_jpeg_under_limit(
    img: Image.Image, out_path: Path, max_bytes: int = MAX_THUMB_BYTES
) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rgb = img.convert("RGB")
    for quality in (92, 88, 84, 80, 77, 75, 70, 60, 50, 40):
        rgb.save(out_path, format="JPEG", quality=quality, optimize=True, progressive=True)
        size = out_path.stat().st_size
        if size <= max_bytes:
            return size
    raise ValueError("Cannot fit thumbnail within its file size limit")


def composite_thumbnail_typography(
    raw_image_path: Path,
    hook_text: str,
    out_16x9_path: Path,
    out_9x16_path: Path,
    *,
    accent_color: str = "cyan",
    no_thumb_text: bool = False,
) -> tuple[int, int]:
    """Composite bold mobile-legible typography onto 16:9 thumbnail + export 9:16 cover crop.

    Returns (thumbnail_16x9_bytes, cover_9x16_bytes).
    """
    accent = ACCENT_CYAN if accent_color.lower() != "gold" else ACCENT_GOLD

    with Image.open(raw_image_path) as src:
        base_16x9 = ImageOps.fit(
            src.convert("RGB"),
            (1280, 720),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
        # Centered 9:16 cover crop from the raw artwork (keeps cover text-free & crisp).
        cover_9x16 = ImageOps.fit(
            src.convert("RGB"),
            (1080, 1920),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.45),
        )

    canvas = base_16x9.convert("RGBA")
    if not no_thumb_text and hook_text.strip():
        # Subtle right-side dark scrim for guaranteed readability without touching Axiom (left third).
        scrim = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(scrim)
        for x in range(520, 1280):
            alpha = int(125 * ((x - 520) / (1280 - 520)) ** 1.35)
            sdraw.line([(x, 0), (x, 720)], fill=(6, 10, 18, alpha))
        canvas = Image.alpha_composite(canvas, scrim)

        draw = ImageDraw.Draw(canvas)
        max_text_w = 640
        font_size = 112
        font = _load_bold_font(font_size)
        lines = _wrap_hook_lines(hook_text.upper().strip(), draw, font, max_text_w)
        # Shrink slightly if any line still overflows the right two-thirds safe zone.
        while font_size > 68:
            widest = max(
                (draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0])
                for ln in lines
            )
            if widest <= max_text_w:
                break
            font_size -= 6
            font = _load_bold_font(font_size)
            lines = _wrap_hook_lines(hook_text.upper().strip(), draw, font, max_text_w)

        line_h = int(font_size * 1.12)
        total_h = line_h * len(lines)
        # Keep a short hook below the main subject and above the duration badge.
        start_y = 438 if len(lines) == 1 else max(56, (720 - total_h) // 2 - 40)
        right_margin = 1236
        stroke_w = max(5, font_size // 12)

        for idx, line in enumerate(lines):
            bbox = draw.textbbox((0, 0), line, font=font, stroke_width=stroke_w)
            tw = bbox[2] - bbox[0]
            x = max(530, right_margin - tw)
            y = start_y + idx * line_h
            fill_color = accent if (idx == len(lines) - 1 or len(lines) == 1) else TEXT_WHITE

            # Crisp offset drop shadow for depth.
            draw.text(
                (x + 7, y + 8),
                line,
                font=font,
                fill=(0, 0, 0, 215),
                stroke_width=stroke_w + 1,
                stroke_fill=(0, 0, 0, 215),
            )
            draw.text(
                (x, y),
                line,
                font=font,
                fill=(*fill_color, 255),
                stroke_width=stroke_w,
                stroke_fill=(*INK_DARK, 255),
            )

    bytes_16x9 = _save_jpeg_under_limit(canvas, out_16x9_path, MAX_THUMB_BYTES)
    bytes_9x16 = _save_jpeg_under_limit(cover_9x16, out_9x16_path, MAX_THUMB_BYTES)
    return bytes_16x9, bytes_9x16


def _thumbnail_evidence(idea: IdeaSpec, storyboard: StoryboardSpec) -> str:
    scenes = "\n".join(
        f"{s.scene_id}. {s.spoken_line} | {s.fact_visual_anchor}" for s in storyboard.scenes
    )
    return (
        f"idea.json core fact: {idea.winner.core_fact}\nMechanism: {idea.winner.key_mechanism}\n"
        f"storyboard.json narration and visual evidence:\n{scenes}\n\n"
    )


def _correct_hook(gemini, qc, hook, idea, storyboard):
    def valid(text):
        return (
            2 <= len(text.split()) <= 4
            and _normalize_hook_text(text) == " ".join(text.upper().split())
            and _normalize_hook_text(text) != hook
        )

    replacement = qc.corrected_hook_text
    if not valid(replacement):
        # Some vision models return only scores and notes. Ask for text, never new art.
        correction, _ = gemini.generate_structured(
            prompt=(
                f"Replace the misleading thumbnail hook {hook!r} with a DIFFERENT factual "
                "2-4 word uppercase hook describing the actual mechanism without exaggeration. "
                f"QC: {qc.issues} {qc.corrective_notes}\n"
                f"{_thumbnail_evidence(idea, storyboard)}"
            ),
            response_schema=_HookCorrection,
        )
        replacement = correction.corrected_hook_text
        if not valid(replacement):
            raise ValueError(
                "Thumbnail failed factual QC and no valid replacement hook was returned"
            )
    return _normalize_hook_text(replacement)


def _qc_thumbnail(
    gemini: GeminiClient,
    thumb_path: Path,
    character_sheet_path: Path,
    selected_title: str,
    hook_text: str,
    idea: IdeaSpec,
    storyboard: StoryboardSpec,
) -> tuple[_ThumbnailQCPayload, str]:
    prompt = (
        "Image 1 is a YouTube 16:9 THUMBNAIL candidate. Image 2 is the OFFICIAL CHARACTER SHEET for Axiom.\n"
        f"Title: {selected_title}\n"
        f"Hook Text: {hook_text}\n\n"
        f"{_thumbnail_evidence(idea, storyboard)}"
        "Score Image 1 strictly from 1 to 10 on:\n"
        "1. `mobile_legibility`: Would the hook text & face read instantaneously at tiny 160px mobile feed width?\n"
        "2. `character_match`: Does Axiom match Image 2 (matte charcoal jacket, electric cyan forehead visor, "
        "soft gold lapel pin, hair, eyes)?\n"
        "3. `visual_pop`: Strong contrast, dramatic rim lighting, uncluttered focal hierarchy, zero garbled text/watermarks?\n"
        "4. `fact_accuracy`: Compare thumbnail_hook_text and the artwork together against the "
        "actual physical or historical mechanism in both sources. Score below 7 for exaggeration, "
        "unsupported implications or contradictions, even if repeated in a dramatic script line. "
        "If below 7, provide a DIFFERENT, accurate 2-4 word uppercase replacement in "
        "`corrected_hook_text` supported by the same artwork and evidence. Otherwise leave it empty. "
        "Provide `issues` and concise `corrective_notes` if any score < 7."
    )
    return gemini.generate_vision_structured(
        prompt=prompt,
        image_paths=[thumb_path, character_sheet_path],
        response_schema=_ThumbnailQCPayload,
    )


def run_stage5_package(
    run_id: str,
    *,
    thumbnail_text_override: str | None = None,
    no_thumb_text: bool = False,
    metadata_only: bool = False,
    accent_color: str = "cyan",
    settings: ICIVSettings | None = None,
    client: GeminiClient | None = None,
    image_provider: str | None = None,
    grid_mode: str | None = None,
    skip_qc: bool = False,
) -> PackagingSpec:
    """Execute Stage 5 packaging and save `runs/<run_id>/packaging.json` + thumbnails."""
    cfg = settings or get_settings()
    run_dir = cfg.run_dir(run_id)
    idea = load_idea(run_id, cfg)
    storyboard = load_storyboard(run_id, cfg)
    bible = load_character_bible(cfg)
    if (grid_mode or cfg.grid_mode) not in GRID_MODES:
        raise ValueError("Unsupported grid mode")
    # Thumbnail composition is a single 16:9 canvas in every grid mode.
    pending = BatchDropProvider(run_dir).pending("thumbnail")
    video_format: FormatType = storyboard.format
    gemini = client
    if pending and (run_dir / "packaging.json").is_file():
        meta = load_packaging(run_id, cfg)
        meta_model = meta.metadata_model_used
    else:
        gemini = gemini or GeminiClient(cfg)
        logger.info(
            "[Stage 5] Generating packaging metadata for run_id=%s (%s)...", run_id, video_format
        )
        meta, meta_model = gemini.generate_structured(
            prompt=_build_metadata_prompt(idea, storyboard, bible, video_format),
            response_schema=_MetadataLLMResponse,
            system_instruction=_METADATA_SYSTEM_INSTRUCTION,
            temperature=0.65,
            prefer_json_schema_prompt=True,
        )

    selected_title = _trim_title(meta.selected_title, max_len=55)
    hook_text = (
        _normalize_hook_text(thumbnail_text_override)
        if thumbnail_text_override
        else _normalize_hook_text(meta.thumbnail_hook_text)
    )
    description = _normalize_description(meta.description, video_format)
    tags = _normalize_tags(meta.tags, idea, storyboard)

    thumb_16x9_path = run_dir / "thumbnail_16x9.jpg"
    cover_9x16_path = run_dir / "cover_9x16.jpg"
    raw_thumb_path = run_dir / "thumbnail_raw.png"

    saved_16x9: str | None = None
    saved_9x16: str | None = None
    qc_score: float | None = None
    qc_min_score: int | None = None
    fact_accuracy: int | None = None
    qc_notes = ""
    thumb_model = ""

    if metadata_only and (image_provider or cfg.image_provider) == "batch_drop":
        queue = BatchDropProvider(run_dir)
        if not pending:
            job = Job(
                "thumbnail_raw.png",
                [],
                "16:9",
                _compose_thumbnail_image_prompt(meta.thumbnail_prompt, bible),
                "thumbnail",
            )
            queue.jobs[job.filename] = job
            queue.save(cfg.character_sheet_path)
    if not metadata_only:
        # In cloud_puppet mode, skip requiring character_sheet.png if absent (uses axiom_rig!).
        if storyboard.video_mode == "cloud_puppet":
            character_sheet = cfg.character_sheet_path if cfg.character_sheet_path.is_file() else (cfg.assets_dir / "axiom_rig" / "pose_shocked.png")
        else:
            character_sheet = require_character_sheet(cfg)
        # Task 5: In flow_continuous mode, if thumbnail_raw.png isn't provided separately,
        # extract the sharpest peak-expression hero frame directly from clip_01.mp4!
        clip_01 = run_dir / "flow_clips" / "clip_01.mp4"
        if (
            not raw_thumb_path.is_file()
            and not (run_dir / "inbox" / "thumbnail_raw.png").is_file()
            and storyboard.video_mode == "cloud_puppet"
        ):
            _compose_cloud_puppet_raw_thumbnail(run_dir, cfg, raw_thumb_path)
            thumb_model = "cloud_puppet_rig_composite"
            logger.info("[Stage 5] Composed hero thumbnail from Axiom rig + best scene -> %s", raw_thumb_path.name)
            for revision in range(2):
                b16, b9 = composite_thumbnail_typography(
                    raw_thumb_path,
                    hook_text,
                    thumb_16x9_path,
                    cover_9x16_path,
                    accent_color=accent_color,
                    no_thumb_text=no_thumb_text,
                )
                if skip_qc:
                    break
                gemini = gemini or GeminiClient(cfg)
                qc, _ = _qc_thumbnail(
                    gemini,
                    thumb_16x9_path,
                    character_sheet,
                    selected_title,
                    hook_text,
                    idea,
                    storyboard,
                )
                fact_accuracy = qc.fact_accuracy
                qc_score = qc.overall_score
                qc_min_score = qc.min_score
                qc_notes = qc.corrective_notes or "; ".join(qc.issues)
                if fact_accuracy >= 7 or revision:
                    break
                hook_text = _correct_hook(gemini, qc, hook_text, idea, storyboard)
            saved_16x9 = str(thumb_16x9_path)
            saved_9x16 = str(cover_9x16_path)
            metadata_only = True
        elif (
            not raw_thumb_path.is_file()
            and not (run_dir / "inbox" / "thumbnail_raw.png").is_file()
            and storyboard.video_mode == "flow_continuous"
            and clip_01.is_file()
        ):
            from iciv.video_tools.flow_stitcher import extract_hero_frame_from_clip

            extract_hero_frame_from_clip(clip_01, raw_thumb_path)
            thumb_model = "clip_01_hero_frame"
            logger.info("[Stage 5] Extracted hero frame from %s -> %s", clip_01.name, raw_thumb_path.name)
            for revision in range(2):
                b16, b9 = composite_thumbnail_typography(
                    raw_thumb_path,
                    hook_text,
                    thumb_16x9_path,
                    cover_9x16_path,
                    accent_color=accent_color,
                    no_thumb_text=no_thumb_text,
                )
                if skip_qc:
                    break
                gemini = gemini or GeminiClient(cfg)
                qc, _ = _qc_thumbnail(
                    gemini,
                    thumb_16x9_path,
                    character_sheet,
                    selected_title,
                    hook_text,
                    idea,
                    storyboard,
                )
                fact_accuracy = qc.fact_accuracy
                qc_score = qc.overall_score
                qc_min_score = qc.min_score
                qc_notes = qc.corrective_notes or "; ".join(qc.issues)
                if fact_accuracy >= 7 or revision:
                    break
                hook_text = _correct_hook(gemini, qc, hook_text, idea, storyboard)
            saved_16x9 = str(thumb_16x9_path)
            saved_9x16 = str(cover_9x16_path)
            metadata_only = True  # Already composited and checked from hero frame.

    if not metadata_only:
        character_sheet = require_character_sheet(cfg)
        corrective: str | None = None
        first = 1 if pending and pending[0].filename == "thumbnail_retry.png" else 0
        with ImageSession(cfg, run_id, client=client, provider=image_provider) as session:
            for attempt in range(first, 2):
                prompt = _compose_thumbnail_image_prompt(
                    meta.thumbnail_prompt, bible, corrective_notes=corrective
                )
                filename = "thumbnail_retry.png" if attempt else "thumbnail_raw.png"
                job = (
                    pending[0]
                    if pending and attempt == first
                    else Job(filename, [], "16:9", prompt, "thumbnail")
                )
                result = session.request(job)
                if result is None:
                    thumb_model = "batch_drop"
                    qc_notes = f"Waiting for inbox/{filename}"
                    saved_16x9 = saved_9x16 = None
                    break
                path, thumb_model = result
                with Image.open(path) as im:
                    im.convert("RGB").save(raw_thumb_path)
                # A factual correction gets one text-only pass on the same raw artwork.
                for revision in range(2):
                    b16, b9 = composite_thumbnail_typography(
                        raw_thumb_path,
                        hook_text,
                        thumb_16x9_path,
                        cover_9x16_path,
                        accent_color=accent_color,
                        no_thumb_text=no_thumb_text,
                    )
                    if skip_qc:
                        break
                    gemini = gemini or GeminiClient(cfg)
                    qc, _ = _qc_thumbnail(
                        gemini,
                        thumb_16x9_path,
                        character_sheet,
                        selected_title,
                        hook_text,
                        idea,
                        storyboard,
                    )
                    fact_accuracy = qc.fact_accuracy
                    if fact_accuracy >= 7 or revision:
                        break
                    replacement = _correct_hook(gemini, qc, hook_text, idea, storyboard)
                    logger.info(
                        "Thumbnail fact accuracy %d/10. Rechecking new hook on original artwork.",
                        fact_accuracy,
                    )
                    hook_text = replacement
                logger.info(
                    "[Stage 5] Exported thumbnail_16x9.jpg (%d bytes) + cover_9x16.jpg (%d bytes).",
                    b16,
                    b9,
                )
                saved_16x9 = str(thumb_16x9_path)
                saved_9x16 = str(cover_9x16_path)

                if skip_qc:
                    session.complete(job, path)
                    break
                qc_score = qc.overall_score
                qc_min_score = qc.min_score
                session.complete(job, path)
                qc_notes = qc.corrective_notes or "; ".join(qc.issues)
                logger.info(
                    "[Stage 5] Thumbnail QC attempt %d -> legibility=%d char=%d pop=%d fact=%d (avg=%.2f)",
                    attempt + 1,
                    qc.mobile_legibility,
                    qc.character_match,
                    qc.visual_pop,
                    qc.fact_accuracy,
                    qc.overall_score,
                )
                if qc.fact_accuracy < 7 or qc.min_score >= 7 or attempt == 1:
                    break
                corrective = (
                    qc_notes
                    or "Boost rim light contrast, keep Axiom's face sharp on left third, zero garbled text."
                )

    spec = PackagingSpec(
        run_id=run_id,
        video_format=video_format,
        title_candidates=meta.title_candidates,
        selected_title=selected_title,
        thumbnail_hook_text=hook_text,
        thumbnail_prompt=meta.thumbnail_prompt,
        description=description,
        tags=tags,
        pinned_comment=meta.pinned_comment.strip(),
        category_id="28",
        thumbnail_16x9_path=saved_16x9,
        cover_9x16_path=saved_9x16,
        thumbnail_qc_score=qc_score,
        thumbnail_qc_min_score=qc_min_score,
        thumbnail_fact_accuracy=fact_accuracy,
        thumbnail_qc_notes=qc_notes,
        thumbnail_model_used=thumb_model,
        metadata_model_used=meta_model,
    )
    out_path = run_dir / "packaging.json"
    out_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")
    logger.info("[Stage 5] Packaging saved to %s (title='%s')", out_path, spec.selected_title)
    return spec


def load_packaging(run_id: str, settings: ICIVSettings | None = None) -> PackagingSpec:
    """Load `runs/<run_id>/packaging.json`."""
    cfg = settings or get_settings()
    path = cfg.run_dir(run_id) / "packaging.json"
    if not path.exists():
        raise FileNotFoundError(
            f"Stage 5 packaging artifact not found: {path}. Run --stage package first."
        )
    return PackagingSpec.model_validate_json(path.read_text(encoding="utf-8"))
