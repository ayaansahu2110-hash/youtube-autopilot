"""Character bible loading and assets/character_sheet.png verification/generation."""

from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from iciv.config import ICIVSettings, get_settings

logger = logging.getLogger(__name__)


def load_character_bible(settings: ICIVSettings | None = None) -> dict[str, Any]:
    """Load and validate config/character_bible.json."""
    cfg = settings or get_settings()
    if not cfg.character_bible_path.exists():
        raise FileNotFoundError(
            f"Character bible missing at {cfg.character_bible_path}. "
            "Restore config/character_bible.json before running Stages 2-3b."
        )
    data = json.loads(cfg.character_bible_path.read_text(encoding="utf-8"))
    required_keys = (
        "character_id",
        "name",
        "appearance",
        "outfit",
        "color_palette",
        "art_style",
        "lighting",
        "forbidden_artifacts",
    )
    missing = [k for k in required_keys if k not in data]
    if missing:
        raise ValueError(f"character_bible.json is missing required keys: {missing}")
    return data


def format_character_style_lock(bible: dict[str, Any]) -> str:
    """Render a compact, strict style-lock block injected into Gemini image prompts."""
    appearance = bible["appearance"]
    outfit = bible["outfit"]
    palette = bible["color_palette"]
    style = bible["art_style"]
    lighting = bible["lighting"]
    forbidden = bible.get("negative_prompt_rules") or bible.get("forbidden_artifacts") or []
    invariants = bible.get("invariant_checklist") or []

    face_desc = appearance.get("facial_geometry") or appearance.get("face", "")
    hair_desc = appearance.get("hairstyle", "")
    eyes_desc = appearance.get("eyes_and_brows") or appearance.get("eyes", "")
    forbidden_bullets = "; ".join(str(item) for item in forbidden)
    invariant_bullets = "; ".join(str(item) for item in invariants)
    palette_summary = ", ".join(
        f"{k}={v}" for k, v in palette.items() if k != "palette_rules"
    )
    return (
        f"STRICT CHARACTER & STYLE LOCK ({bible['name']} / {bible['character_id']}):\n"
        + (f"- Invariant Lock-Ins: {invariant_bullets}.\n" if invariant_bullets else "")
        + f"- Appearance: {appearance['archetype']}. {appearance['proportions']}. "
        f"{face_desc}. {hair_desc}. {eyes_desc}. {appearance['signature_accessory']}. "
        f"{appearance['distinguishing_mark']}.\n"
        f"- Outfit: {outfit['outerwear']}. {outfit['inner_layer']}. "
        f"{'; '.join(outfit['accessories'])}. {outfit['bottoms']}. {outfit['footwear']}.\n"
        f"- Color Palette: {palette_summary}. {palette.get('palette_rules', '')}\n"
        f"- Art Style: {style['medium']}. {style['linework']}. {style['shading']}. "
        f"{style['texture']}. {style['composition']}\n"
        f"- Lighting: {lighting['default_setup']}. {lighting['key_light']}. "
        f"{lighting['rim_light']}. {lighting['atmosphere']}\n"
        f"- NEGATIVE RULES / FORBIDDEN ARTIFACTS: {forbidden_bullets}."
    )


def build_consistent_scene_prompt(
    scene_spec: dict[str, Any] | Any,
    *,
    bible: dict[str, Any] | None = None,
    aspect_ratio: str = "9:16",
    corrective_notes: str | None = None,
    settings: ICIVSettings | None = None,
) -> str:
    """Delegate to the single-source-of-truth prompt lock builder."""
    from tools.create_character_sheet import build_consistent_scene_prompt as _builder

    cb = bible if bible is not None else load_character_bible(settings)
    return _builder(
        scene_spec,
        bible=cb,
        aspect_ratio=aspect_ratio,
        corrective_notes=corrective_notes,
    )


def check_character_sheet(settings: ICIVSettings | None = None) -> tuple[bool, Path]:
    """Return (exists_and_valid, path) for assets/character_sheet.png."""
    cfg = settings or get_settings()
    path = cfg.character_sheet_path
    exists = path.exists() and path.is_file() and path.stat().st_size > 1024
    return exists, path


def require_character_sheet(settings: ICIVSettings | None = None) -> Path:
    """Ensure assets/character_sheet.png exists, or raise actionable guidance."""
    ok, path = check_character_sheet(settings)
    if not ok:
        raise FileNotFoundError(
            f"Character reference sheet not found (or invalid) at: {path}\n"
            "Generate it once via:\n"
            "  python -m iciv.pipeline --generate-character-sheet\n"
            "or drop your approved PNG turnaround sheet at assets/character_sheet.png."
        )
    return path


def select_character_sheet(
    candidate_path: str | Path,
    settings: ICIVSettings | None = None,
) -> Path:
    """Copy a chosen candidate image (e.g. assets/candidates/axiom_v2.png) into assets/character_sheet.png."""
    cfg = settings or get_settings()
    src = Path(candidate_path)
    if not src.is_absolute():
        src = (cfg.repo_root / src).resolve()
    if not src.exists() or not src.is_file() or src.stat().st_size <= 1024:
        raise FileNotFoundError(
            f"Candidate character sheet not found or invalid: {src}"
        )
    dst = cfg.character_sheet_path
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    logger.info("Selected character sheet %s -> %s (%d bytes).", src, dst, dst.stat().st_size)
    return dst


def generate_character_sheet(
    settings: ICIVSettings | None = None,
    *,
    force: bool = False,
    count: int = 3,
) -> list[Path]:
    """Generate 3 candidate character sheets in assets/candidates/axiom_v1..v3.png.

    Uses the `gemini-3.1-flash-image` chain with `ICIV_IMAGE_DELAY_SEC` spacing
    and does NOT overwrite `assets/character_sheet.png` directly.
    """
    from iciv.gemini_client import GeminiClient

    cfg = settings or get_settings()
    bible = load_character_bible(cfg)
    candidates_dir = cfg.assets_dir / "candidates"
    candidates_dir.mkdir(parents=True, exist_ok=True)

    base_prompt = bible.get("character_sheet_prompt")
    if not base_prompt:
        base_prompt = (
            "16:9 neutral-gray studio character turnaround sheet with 3 full-body views "
            "(front, 3/4, side) and 4 close-up expressions, zero text.\n"
            + format_character_style_lock(bible)
        )

    variants = list(bible.get("character_sheet_variants") or [])
    if len(variants) < count:
        for i in range(len(variants) + 1, count + 1):
            variants.append(
                {
                    "id": i,
                    "filename": f"axiom_v{i}.png",
                    "art_direction": f"Clean high-contrast neutral-gray studio variant #{i}.",
                }
            )

    client = GeminiClient(cfg)
    delay_sec = cfg.image_delay_sec
    generated: list[Path] = []
    meta_records: list[dict[str, Any]] = []

    for idx, variant in enumerate(variants[:count]):
        out_path = candidates_dir / f"axiom_v{idx + 1}.png"
        if out_path.exists() and out_path.stat().st_size > 1024 and not force:
            logger.info("Skipping existing candidate %s (use --force to regenerate).", out_path)
            generated.append(out_path)
            continue

        if idx > 0 and delay_sec > 0:
            logger.info("Quota guard: sleeping %.1fs before next image generation...", delay_sec)
            time.sleep(delay_sec)

        prompt = (
            f"{base_prompt}\n\n"
            f"VARIANT {idx + 1} ART DIRECTION: {variant.get('art_direction', '')}"
        )
        logger.info("Generating candidate %d/%d -> %s ...", idx + 1, count, out_path)
        image_bytes, model_used = client.generate_image(
            prompt=prompt,
            reference_image_path=None,
            aspect_ratio="16:9",
            models=cfg.image_models,
        )
        out_path.write_bytes(image_bytes)
        generated.append(out_path)
        meta_records.append(
            {
                "id": idx + 1,
                "path": str(out_path),
                "model_used": model_used,
                "bytes": len(image_bytes),
                "art_direction": variant.get("art_direction", ""),
            }
        )
        logger.info(
            "Saved candidate %s via %s (%d bytes).",
            out_path.name,
            model_used,
            len(image_bytes),
        )

    if meta_records:
        (candidates_dir / "axiom_candidates_manifest.json").write_text(
            json.dumps(
                {
                    "character_id": bible.get("character_id", "axiom_v3"),
                    "candidates": meta_records,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    return generated
