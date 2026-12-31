"""Reusable CurioAxiom mascot ("Axiom") character sheet generator & prompt lock builder.

Generates 3 candidate 16:9 turnaround + expression sheets into `assets/candidates/`
using Gemini's native multimodal image generation API (zero paid third-party SaaS APIs),
writes `config/character_bible.json`, and provides `build_consistent_scene_prompt(scene_spec)`
to enforce 100% character consistency across every scene.

Usage:
  # Generate 3 candidates + write config/character_bible.json
  python tools/create_character_sheet.py

  # Promote your favorite candidate (1, 2, or 3) to assets/character_sheet.png
  python tools/create_character_sheet.py --promote 2

  # Only regenerate config/character_bible.json (no image API calls)
  python tools/create_character_sheet.py --bible-only
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env", override=False)

# Route temp files off C: drive via TEMP_WORK_DIR.
_TEMP_ROOT = Path(os.environ.get("TEMP_WORK_DIR") or (REPO_ROOT / ".temp_work")).resolve()
_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["TEMP_WORK_DIR"] = str(_TEMP_ROOT)
os.environ["TMPDIR"] = str(_TEMP_ROOT)
os.environ["TEMP"] = str(_TEMP_ROOT)
os.environ["TMP"] = str(_TEMP_ROOT)
tempfile.tempdir = str(_TEMP_ROOT)

BIBLE_PATH = REPO_ROOT / "config" / "character_bible.json"
ASSETS_DIR = REPO_ROOT / "assets"
CANDIDATES_DIR = ASSETS_DIR / "candidates"
CANONICAL_SHEET_PATH = ASSETS_DIR / "character_sheet.png"

DEFAULT_IMAGE_MODELS: tuple[str, ...] = (
    "gemini-3.1-flash-image",
    "gemini-3.1-flash-image-preview",
    "gemini-3-pro-image",
    "gemini-3-pro-image-preview",
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-lite-image",
    "gemini-nano-banana-3",
)

logger = logging.getLogger("create_character_sheet")

# ---------------------------------------------------------------------------
# Canonical Character Bible definition (single source of truth)
# ---------------------------------------------------------------------------

CHARACTER_BIBLE: dict[str, Any] = {
    "schema_version": "2.0",
    "brand": "CurioAxiom",
    "character_id": "axiom_v2",
    "name": "Axiom",
    "role": "Sharp, charismatic, slightly quirky animated explorer-scientist mascot who physically experiences and demonstrates every wild fact.",
    "appearance": {
        "archetype": "Stylized 3D-meets-2D editorial illustration explorer-scientist (appealing, sharp, slightly quirky, non-photorealistic)",
        "proportions": "Compact hero silhouette (~4 heads tall), bold readable shoulders, slightly oversized expressive head and hands so gestures and emotions read clearly on a phone screen in 0.5 seconds",
        "facial_geometry": "Clean sculpted geometric planes, smooth rounded jaw, small crisp nose, warm light-tan skin tone, simple repeatable symmetry that never morphs across angles",
        "hairstyle": "Simple iconic dark-graphite swept-up quiff/wave hairstyle (#1C222B) with clean chunky sculpted locks—zero messy stray strands",
        "eyes_and_brows": "Oversized expressive warm-amber eyes (#C97A2B) with crisp white catchlights and thick mobile dark eyebrows capable of extreme squash-and-stretch expressions",
        "signature_accessory": "Sleek rounded-rectangular electric cyan visor/goggles (#00E5FF glowing tinted lens in matte dark-titanium frame) ALWAYS pushed up resting securely on forehead",
        "distinguishing_mark": "Small crisp soft-gold geometric diamond/compass lapel pin (#E8BE5A) on left chest of the jacket, paired with matching soft-gold backpack clasp"
    },
    "outfit": {
        "outerwear": "Tailored cropped matte charcoal explorer-scientist jacket (#262B33) with structured standing collar, clean front seam panels, rolled-up forearms, and subtle dark seam stitching",
        "inner_layer": "Clean crisp off-white crewneck tee/sweater (#EEF2F6) visible at the neckline and rolled cuffs",
        "accessories": [
            "Electric cyan translucent visor/goggles (#00E5FF) pushed up onto forehead (never covering eyes in default pose)",
            "Soft gold diamond lapel pin (#E8BE5A) pinned cleanly on left chest",
            "Compact matte-slate field backpack (#323945) secured by a matching soft gold chest clasp (#E8BE5A) across the sternum strap"
        ],
        "bottoms": "Tapered deep slate-charcoal utility trousers (#1E242E) with clean knee seam darts",
        "footwear": "Chunky minimalist matte-charcoal field boots (#222730) with thin electric cyan heel tab accent (#00E5FF) and subtle soft-gold lace eyelet"
    },
    "color_palette": {
        "jacket_charcoal": "#262B33",
        "accent_cyan": "#00E5FF",
        "accent_gold": "#E8BE5A",
        "hair_graphite": "#1C222B",
        "inner_offwhite": "#EEF2F6",
        "trouser_slate": "#1E242E",
        "backdrop_neutral_gray": "#ECEFF3",
        "shadow_indigo": "#101622",
        "eye_amber": "#C97A2B",
        "palette_rules": "Lock Axiom strictly to matte charcoal (#262B33) + ONLY two signature brand accents: electric cyan (#00E5FF) and soft gold (#E8BE5A). Maintain bold figure-ground contrast against any scene environment."
    },
    "art_style": {
        "medium": "Clean stylized 3D-meets-2D editorial illustration (bold readable silhouette, subtle sculpted depth combined with crisp graphic shape design)",
        "linework": "Subtle ultra-clean dark contour accents separating key silhouette edges without heavy comic-book outlines",
        "shading": "Smooth painterly soft-cel gradients with rich tactile matte textures on fabric/skin and glossy specular accent solely on the electric cyan visor lens and soft-gold metal pin/clasp",
        "texture": "Subtle matte editorial paper/clay micro-grain; zero plastic CGI sheen, zero photorealistic pores",
        "composition": "Dynamic rule-of-thirds staging with crisp foreground/midground/background depth separation; keep lower 20% of vertical 9:16 frames uncluttered for captions"
    },
    "lighting": {
        "default_setup": "Ultra-sharp cinematic three-point editorial lighting with bold separation rim light",
        "key_light": "Clean directional key light motivated by the scene's scientific phenomenon (or soft neutral studio key on the reference sheet)",
        "rim_light": "Crisp electric cyan (#00E5FF) or warm gold-white (#FFF0C8) contour rim light tracing shoulders, hair silhouette, and jacket collar",
        "atmosphere": "Rich contrast, crystal-clear facial readability in 0.5 seconds on mobile; subtle physical particles only when relevant to the fact"
    },
    "negative_prompt_rules": [
        "no text",
        "no letters",
        "no numbers",
        "no labels",
        "no captions",
        "no speech bubbles",
        "no watermarks",
        "no signatures",
        "no logos",
        "no corner badges",
        "no deformed hands",
        "no extra fingers",
        "no missing fingers",
        "no fused fingers",
        "no extra limbs",
        "no distorted face",
        "no style drift",
        "no photorealistic human skin or uncanny 3D CGI",
        "no anime exaggeration or flat clipart",
        "no missing electric cyan forehead visor/goggles",
        "no missing matte charcoal jacket",
        "no missing soft gold lapel pin or backpack clasp",
        "no duplicate copies of Axiom in the same scene",
        "no muddy low-contrast lighting"
    ],
    "forbidden_artifacts": [
        "no text, no letters, no numbers, no labels, no speech bubbles, no watermarks",
        "no deformed hands, extra limbs, fused fingers, or asymmetrical morphing face",
        "no style drift (must stay stylized 3D-meets-2D editorial illustration)",
        "no missing electric cyan visor/goggles on forehead, matte charcoal jacket, or soft gold lapel pin/backpack clasp",
        "no duplicate copies of Axiom in the same frame"
    ],
    "invariant_checklist": [
        "Matte charcoal cropped explorer-scientist jacket (#262B33) with structured standing collar",
        "Electric cyan translucent visor/goggles (#00E5FF) pushed up onto forehead",
        "Soft gold geometric lapel pin (#E8BE5A) on left chest and matching soft gold backpack clasp",
        "Simple iconic dark-graphite swept-up quiff/wave hairstyle (#1C222B)",
        "Clean repeatable facial geometry with oversized expressive warm-amber eyes & bold eyebrows",
        "Stylized 3D-meets-2D editorial illustration with subtle matte textures and crisp rim lighting"
    ],
    "character_sheet_variants": [
        {
            "id": 1,
            "filename": "character_sheet_v1.png",
            "art_direction": "Crisp balanced neutral-gray studio turnaround (#E8ECEF), ultra-sharp clean rim lighting, slightly punchier editorial silhouette proportions (4 heads tall), playful confident charm."
        },
        {
            "id": 2,
            "filename": "character_sheet_v2.png",
            "art_direction": "Slightly brighter soft-white studio sweep (#F4F6F8), warmer subtle key light contrasting against crisp electric cyan visor reflections, extra-expressive chunky eyebrows and super-clean Pixar-meets-editorial shapes."
        },
        {
            "id": 3,
            "filename": "character_sheet_v3.png",
            "art_direction": "Sleek cool light-gray studio backdrop (#DCE2E8), sharp cinematic studio rim lighting tracing the matte charcoal jacket silhouette, dynamic quirky energy with crisp geometric hair locks and high-contrast gold accents."
        }
    ]
}


# ---------------------------------------------------------------------------
# Public reusable helper: build_consistent_scene_prompt(scene_spec)
# ---------------------------------------------------------------------------

def load_character_bible(path: Path = BIBLE_PATH) -> dict[str, Any]:
    """Load `config/character_bible.json` (raising clearly if missing)."""
    if not path.exists():
        raise FileNotFoundError(
            f"Character bible not found at {path}. Run `python tools/create_character_sheet.py --bible-only`."
        )
    return json.loads(path.read_text(encoding="utf-8"))


def build_consistent_scene_prompt(
    scene_spec: dict[str, Any] | Any,
    *,
    bible: dict[str, Any] | None = None,
    aspect_ratio: str = "9:16",
    corrective_notes: str | None = None,
) -> str:
    """Build a locked image-generation prompt enforcing Axiom's 100% invariant identity.

    Accepts either a plain dict or a Pydantic `SceneSpec` object.
    """
    cb = bible if bible is not None else load_character_bible()

    def _get(key: str, default: str = "") -> str:
        if isinstance(scene_spec, dict):
            return str(scene_spec.get(key, default) or default)
        return str(getattr(scene_spec, key, default) or default)

    scene_id = _get("scene_id", "1")
    spoken_line = _get("spoken_line")
    fact_anchor = _get("fact_visual_anchor")
    action = _get("character_action")
    expression = _get("character_expression")
    camera_shot = _get("camera_shot", "medium")
    base_prompt = _get("image_prompt")

    app = cb["appearance"]
    outfit = cb["outfit"]
    pal = cb["color_palette"]
    style = cb["art_style"]
    light = cb["lighting"]
    negatives = cb.get("negative_prompt_rules") or cb.get("forbidden_artifacts") or []
    invariants = cb.get("invariant_checklist") or []

    framing = (
        "Vertical 9:16 frame (1080x1920). Keep bottom 20% visually calm/uncluttered for captions; "
        "place Axiom and the hero phenomenon in the upper/middle thirds."
        if aspect_ratio == "9:16"
        else "Widescreen 16:9 cinematic frame (1920x1080) with layered foreground/midground/background depth."
    )

    invariant_block = "\n".join(f"  - {item}" for item in invariants)
    negative_line = ", ".join(str(rule) for rule in negatives)
    correction_block = (
        f"\nMANDATORY QC CORRECTIONS:\n{corrective_notes.strip()}\n"
        if corrective_notes and corrective_notes.strip()
        else ""
    )

    return (
        "Use the attached official character sheet (`assets/character_sheet.png`) as the EXACT "
        f"visual identity reference for {cb['name']} ({cb['character_id']}).\n\n"
        f"SCENE {scene_id} VISUAL BRIEF:\n"
        f"- Spoken Beat Context: {spoken_line}\n"
        f"- Hero Fact Visual Anchor: {fact_anchor}\n"
        f"- Character Action: {action}\n"
        f"- Character Expression: {expression}\n"
        f"- Camera Shot: {camera_shot}\n"
        f"- Scene Direction: {base_prompt}\n"
        f"- Framing: {framing}\n"
        f"{correction_block}\n"
        "INVARIANT CHARACTER LOCK (MUST MATCH 100%):\n"
        f"{invariant_block}\n"
        f"- Geometry & Face: {app['facial_geometry']}. {app['hairstyle']}. {app['eyes_and_brows']}.\n"
        f"- Outfit: {outfit['outerwear']}. {outfit['inner_layer']}. "
        f"{'; '.join(outfit['accessories'])}. {outfit['bottoms']}. {outfit['footwear']}.\n"
        f"- Locked Brand Colors: charcoal={pal.get('jacket_charcoal', '#262B33')}, "
        f"electric_cyan={pal.get('accent_cyan', '#00E5FF')}, "
        f"soft_gold={pal.get('accent_gold', '#E8BE5A')}, "
        f"hair_graphite={pal.get('hair_graphite', '#1C222B')}.\n\n"
        "ART STYLE & LIGHTING LOCK:\n"
        f"- Style: {style['medium']}. {style['linework']}. {style['shading']}. {style['texture']}.\n"
        f"- Lighting: {light['default_setup']}. Key: {light['key_light']}. Rim: {light['rim_light']}.\n\n"
        f"NEGATIVE PROMPT / STRICT EXCLUSIONS: {negative_line}."
    )


# ---------------------------------------------------------------------------
# Sheet prompt builder & Gemini image generation
# ---------------------------------------------------------------------------

def _build_sheet_prompt(variant: dict[str, Any], bible: dict[str, Any]) -> str:
    app = bible["appearance"]
    outfit = bible["outfit"]
    pal = bible["color_palette"]
    style = bible["art_style"]
    negatives = ", ".join(bible["negative_prompt_rules"])

    return (
        "Create an ultra-sharp, high-resolution 16:9 professional animation studio CHARACTER TURNAROUND "
        "& EXPRESSION SHEET for the mascot 'Axiom' on a seamless clean white-to-neutral-gray studio "
        "backdrop. Strictly organized in ONE clean, spacious layout with generous margins:\n"
        "LEFT / TOP ROW — THREE FULL-BODY TURNAROUND POSES standing on the same ground baseline, "
        "identical height, proportions, and outfit from left to right:\n"
        "  1. Front view (neutral confident slightly quirky stance, relaxed hands clearly showing 5 fingers each)\n"
        "  2. Three-quarter (3/4) view (dynamic charismatic explorer stance, slight lean)\n"
        "  3. Side profile view (clean crisp silhouette showing swept-up hair, forehead goggles, and compact field backpack with soft-gold clasp)\n"
        "RIGHT / BOTTOM ROW — FOUR DISTINCT HEAD-AND-SHOULDERS FACIAL EXPRESSIONS (same face geometry, "
        "same hairstyle, same cyan forehead goggles, same charcoal collar & gold lapel pin):\n"
        "  1. Shocked / Mind-Blown (huge wide eyes, sky-high eyebrows, open O-mouth, leaning back slightly)\n"
        "  2. Curious / Examining with a sleek brass-and-cyan magnifying glass held near one eye, squinting intently\n"
        "  3. Smirking / Explaining (confident asymmetrical smirk, one raised brow, pointing upward casually)\n"
        "  4. Panicked / Dodging (comically startled wide eyes, raised shoulders, shielding hands dodging sideways)\n\n"
        f"ART DIRECTION FOR THIS VARIANT: {variant['art_direction']}\n\n"
        "EXACT CHARACTER DESIGN LOCK (IDENTICAL ACROSS ALL 7 DRAWINGS):\n"
        f"- Archetype & Proportions: {app['archetype']}. {app['proportions']}.\n"
        f"- Face & Hair: {app['facial_geometry']}. {app['hairstyle']}. {app['eyes_and_brows']}.\n"
        f"- Signature Lock-In Outfit:\n"
        f"  * {outfit['outerwear']} ({pal['jacket_charcoal']})\n"
        f"  * {outfit['inner_layer']} ({pal['inner_offwhite']})\n"
        f"  * {outfit['accessories'][0]} ({pal['accent_cyan']})\n"
        f"  * {outfit['accessories'][1]} ({pal['accent_gold']})\n"
        f"  * {outfit['accessories'][2]}\n"
        f"  * {outfit['bottoms']} & {outfit['footwear']}\n\n"
        "STYLE & LIGHTING:\n"
        f"- {style['medium']}. {style['shading']}. {style['texture']}.\n"
        "- Ultra-sharp clean three-point studio lighting with crisp electric-cyan and warm-white rim lighting "
        "carving out the matte charcoal jacket silhouette. Subtle soft studio contact shadows beneath boots.\n\n"
        "CRITICAL CLEANLINESS RULE: Draw ZERO text labels, ZERO titles, ZERO pose names, ZERO letters, "
        "ZERO numbers, ZERO arrows, ZERO boxes/grid borders, ZERO speech bubbles, ZERO watermarks. "
        f"Additional exclusions: {negatives}."
    )


def _extract_image_bytes(response: object) -> bytes | None:
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            inline_data = getattr(part, "inline_data", None)
            if inline_data is not None:
                data = getattr(inline_data, "data", None)
                if isinstance(data, bytes) and len(data) > 256:
                    return data
    return None


def _normalize_png(raw_bytes: bytes) -> tuple[bytes, tuple[int, int]]:
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = img.convert("RGB")
        size = rgb.size
        buf = io.BytesIO()
        rgb.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), size


def _model_chain() -> tuple[str, ...]:
    override = os.environ.get("ICIV_IMAGE_MODEL", "").strip().removeprefix("models/")
    ordered = [m for m in (override, *DEFAULT_IMAGE_MODELS) if m]
    return tuple(dict.fromkeys(ordered))


def _generate_image_with_fallback(
    client: genai.Client,
    *,
    prompt: str,
    aspect_ratio: str = "16:9",
    models: tuple[str, ...] | None = None,
) -> tuple[bytes, tuple[int, int], str]:
    chain = models or _model_chain()
    last_error: Exception | None = None

    for model in chain:
        for attempt in range(2):
            try:
                config = types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio=aspect_ratio),
                )
                resp = client.models.generate_content(
                    model=model,
                    contents=[prompt],
                    config=config,
                )
                raw = _extract_image_bytes(resp)
                if not raw:
                    raise RuntimeError(f"Model {model} returned no image bytes.")
                png_bytes, size = _normalize_png(raw)
                return png_bytes, size, model
            except (genai_errors.APIError, RuntimeError, ValueError, OSError) as exc:
                last_error = exc
                msg = str(exc).lower()
                logger.warning("Image gen failed on %s (attempt %d): %s", model, attempt + 1, exc)
                if "perday" in msg or "per day" in msg or "not found" in msg or "404" in msg:
                    break
                if attempt == 0 and any(tok in msg for tok in ("429", "503", "timeout", "unavailable")):
                    time.sleep(2.0)
                    continue
                break

    raise RuntimeError(
        f"All Gemini image models failed ({', '.join(chain)}). Last error: {last_error}"
    )


def write_character_bible(path: Path = BIBLE_PATH) -> Path:
    """Persist CHARACTER_BIBLE to `config/character_bible.json`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(CHARACTER_BIBLE, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Wrote character bible to %s", path)
    return path


def promote_candidate(variant_index: int) -> Path:
    """Copy `assets/candidates/character_sheet_v<N>.png` to `assets/character_sheet.png`."""
    src = CANDIDATES_DIR / f"character_sheet_v{variant_index}.png"
    if not src.exists():
        raise FileNotFoundError(
            f"Candidate #{variant_index} not found at {src}. Generate candidates first."
        )
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, CANONICAL_SHEET_PATH)
    logger.info("Promoted %s -> %s", src, CANONICAL_SHEET_PATH)
    return CANONICAL_SHEET_PATH


def generate_candidates(
    *,
    count: int = 3,
    force: bool = False,
    auto_promote: int | None = None,
) -> list[Path]:
    """Generate candidate 16:9 character sheets in `assets/candidates/`."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing in .env or environment.")

    bible_path = write_character_bible()
    bible = load_character_bible(bible_path)
    CANDIDATES_DIR.mkdir(parents=True, exist_ok=True)

    client = genai.Client(api_key=api_key)
    variants = bible["character_sheet_variants"][:count]
    produced: list[Path] = []
    meta_records: list[dict[str, Any]] = []

    for variant in variants:
        out_path = CANDIDATES_DIR / variant["filename"]
        if out_path.exists() and out_path.stat().st_size > 1024 and not force:
            logger.info("Skipping existing %s (use --force to regenerate).", out_path)
            produced.append(out_path)
            continue

        prompt = _build_sheet_prompt(variant, bible)
        logger.info("Generating candidate #%d -> %s ...", variant["id"], out_path.name)
        png_bytes, size, model_used = _generate_image_with_fallback(
            client,
            prompt=prompt,
            aspect_ratio="16:9",
        )
        out_path.write_bytes(png_bytes)
        produced.append(out_path)
        meta_records.append(
            {
                "id": variant["id"],
                "path": str(out_path),
                "model_used": model_used,
                "width": size[0],
                "height": size[1],
                "bytes": len(png_bytes),
                "art_direction": variant["art_direction"],
            }
        )
        logger.info(
            "Saved %s (%dx%d, %d bytes) via %s",
            out_path.name,
            size[0],
            size[1],
            len(png_bytes),
            model_used,
        )

    if meta_records:
        (CANDIDATES_DIR / "manifest.json").write_text(
            json.dumps(
                {"character_id": bible["character_id"], "candidates": meta_records},
                indent=2,
            ),
            encoding="utf-8",
        )

    if auto_promote is not None:
        promote_candidate(auto_promote)

    return produced


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate CurioAxiom's permanent 'Axiom' character sheet candidates and character_bible.json."
    )
    parser.add_argument(
        "--count",
        type=int,
        default=3,
        choices=(1, 2, 3),
        help="Number of candidate variants to generate in assets/candidates/ (default: 3).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing candidate PNGs.",
    )
    parser.add_argument(
        "--bible-only",
        action="store_true",
        help="Only write config/character_bible.json without calling Gemini image generation.",
    )
    parser.add_argument(
        "--promote",
        type=int,
        choices=(1, 2, 3),
        default=None,
        help="Promote assets/candidates/character_sheet_v<N>.png to assets/character_sheet.png.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.bible_only:
        path = write_character_bible()
        print(f"[OK] Wrote {path}")
        return 0

    if args.promote and not args.force and not any(
        not (CANDIDATES_DIR / f"character_sheet_v{i}.png").exists()
        for i in range(1, args.count + 1)
    ):
        promoted = promote_candidate(args.promote)
        print(f"[OK] Promoted candidate #{args.promote} -> {promoted}")
        return 0

    try:
        paths = generate_candidates(
            count=args.count,
            force=args.force,
            auto_promote=args.promote,
        )
        print("[OK] Generated character sheet candidates:")
        for p in paths:
            print(f"  - {p}")
        print(f"[OK] Character bible updated: {BIBLE_PATH}")
        if args.promote is None:
            print(
                "Review the 3 candidates in assets/candidates/ and run:\n"
                "  python tools/create_character_sheet.py --promote <1|2|3>"
            )
        return 0
    except RuntimeError as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
