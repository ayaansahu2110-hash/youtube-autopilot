"""Stage 3b (Vision QC): Score every scene via Gemini Vision and auto-rewrite/regenerate failures."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from iciv.character import load_character_bible, require_character_sheet
from iciv.config import ICIVSettings, get_settings
from iciv.gemini_client import GeminiClient
from iciv.image_providers.batch_drop import BatchDropProvider
from iciv.schemas import SceneQCResult, SceneQCScores, SceneSpec
from iciv.stage2_concept import load_storyboard
from iciv.stage3_images import (
    load_images_manifest,
    load_qc_passed_scene_ids,
    regenerate_scene_image,
    run_stage3_images,
    save_images_manifest,
)

logger = logging.getLogger(__name__)


class _VisionQCPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    scores: SceneQCScores
    issues: list[str] = Field(default_factory=list)
    corrective_notes: str = Field(
        default="",
        description="Concrete fixes needed if any score is below threshold.",
    )
    rewritten_prompt: str = Field(
        default="",
        description="Improved standalone scene image prompt applying all corrective fixes (empty if passing).",
    )


_SYSTEM_INSTRUCTION = (
    "You are a ruthless Visual Quality Control Director for CurioAxiom. You inspect image #1 "
    "(generated scene) side-by-side against image #2 (official character reference sheet for Axiom). "
    "Be strict and objective—never inflate scores. Any accidental rendered text/letters/numbers/watermark "
    "must drop text_watermark_absence below 7 immediately."
)


def _build_qc_prompt(scene: SceneSpec, *, min_score: int) -> str:
    return (
        "Image 1 is the GENERATED SCENE. Image 2 is the OFFICIAL CHARACTER SHEET for Axiom.\n\n"
        f"SCENE CONTEXT:\n"
        f"- Spoken Line: {scene.spoken_line}\n"
        f"- Required Fact Visual Anchor: {scene.fact_visual_anchor}\n"
        f"- Expected Character Action: {scene.character_action}\n"
        f"- Expected Character Expression: {scene.character_expression}\n"
        f"- Expected Camera Shot: {scene.camera_shot}\n"
        f"- Current Image Prompt: {scene.image_prompt}\n\n"
        "Score Image 1 strictly from 1 to 10 on each dimension:\n"
        "1. `character_consistency`: Matches Image 2's clean facial geometry, dark-graphite swept-up "
        "quiff/wave hairstyle, electric cyan visor/goggles pushed up on forehead, matte charcoal jacket "
        "with standing collar, soft gold lapel pin/backpack clasp, oversized expressive eyes/brows, and "
        "stylized 3D-meets-2D editorial illustration style? (Penalize style drift, extra limbs/fingers, "
        "missing forehead goggles, wrong jacket color, or missing gold accents.)\n"
        "2. `fact_match`: Does it vividly and unmistakably show the EXACT `fact_visual_anchor` and action "
        "matching the `spoken_line` (no generic filler)?\n"
        "3. `text_watermark_absence`: Is the frame completely free of text, letters, numbers, labels, captions, "
        "watermarks, signatures, and corner logos? (10 = zero artifacts, <=6 = visible text/letters/watermark.)\n"
        "4. `visual_appeal`: Strong lighting contrast, crisp silhouette, clean depth layers for 2.5D parallax, "
        "zero anatomical defects or muddiness?\n\n"
        f"If ANY single score is below {min_score}, populate `issues`, write actionable `corrective_notes`, "
        "and provide a complete `rewritten_prompt` that fixes every defect while preserving the character bible "
        "and forbidding all text/watermarks."
    )


def run_stage3b_vision_qc(
    run_id: str,
    *,
    min_score: int | None = None,
    max_retries: int | None = None,
    settings: ICIVSettings | None = None,
    client: GeminiClient | None = None,
) -> list[SceneQCResult]:
    """Run Vision QC on every scene in `runs/<run_id>/images_manifest.json`, retrying failures."""
    cfg = settings or get_settings()
    threshold = cfg.qc_min_score if min_score is None else min_score
    retry_budget = cfg.qc_max_retries if max_retries is None else max_retries

    character_sheet = require_character_sheet(cfg)
    storyboard = load_storyboard(run_id, cfg)
    queue = BatchDropProvider(cfg.run_dir(run_id))
    awaiting = {j.scene_ids[0] for j in queue.pending("retry")}
    if awaiting:
        run_stage3_images(run_id, scene_ids=awaiting, settings=cfg, client=client)
        awaiting = {j.scene_ids[0] for j in BatchDropProvider(cfg.run_dir(run_id)).pending("retry")}
    manifest = load_images_manifest(run_id, cfg)
    bible = load_character_bible(cfg)
    gemini = client

    scene_map = {s.scene_id: s for s in storyboard.scenes}
    record_map = {r.scene_id: r for r in manifest.scenes}
    already_passed_ids = load_qc_passed_scene_ids(run_id, cfg)
    delay_sec = cfg.image_delay_sec
    regen_calls_made = 0

    # Preserve prior passing results when resuming so qc_report.json remains complete.
    all_results: list[SceneQCResult] = []
    qc_report_path = cfg.run_dir(run_id) / "qc_report.json"
    prior_by_scene: dict[int, list[SceneQCResult]] = {}
    if qc_report_path.exists():
        try:
            prev_qc = json.loads(qc_report_path.read_text(encoding="utf-8"))
            for raw in prev_qc.get("results", []):
                parsed = SceneQCResult.model_validate(raw)
                prior_by_scene.setdefault(parsed.scene_id, []).append(parsed)
        except (OSError, ValueError, json.JSONDecodeError):
            prior_by_scene = {}

    for scene_id in sorted(scene_map.keys()):
        scene = scene_map[scene_id]
        record = record_map.get(scene_id)
        if record is None:
            logger.warning("[Stage 3b] Missing manifest entry for scene %d; skipping QC.", scene_id)
            continue

        image_path = Path(record.image_path)
        if not image_path.exists():
            logger.warning("[Stage 3b] Missing image file %s; skipping QC.", image_path)
            continue

        # Strict resumability: never re-evaluate or regenerate a scene that already passed QC.
        if scene_id in awaiting:
            all_results.extend(prior_by_scene.get(scene_id, []))
            continue
        if (
            scene_id in already_passed_ids or record.qc_passed is True
        ) and image_path.stat().st_size:
            logger.info(
                "[Stage 3b] Skipping scene %02d (already passed QC in qc_report.json).",
                scene_id,
            )
            all_results.extend(prior_by_scene.get(scene_id, []))
            if record.qc_passed is not True:
                record.qc_passed = True
            continue

        # A replacement delivered via the inbox is evaluated in a later invocation.
        # Preserve its failed first attempt alongside the new evaluation.
        all_results.extend(
            r for r in prior_by_scene.get(scene_id, []) if r.attempt < record.attempts
        )
        gemini = gemini or GeminiClient(cfg)
        current_prompt = scene.image_prompt
        last_result: SceneQCResult | None = None

        for attempt in range(record.attempts, max(record.attempts, retry_budget + 1) + 1):
            payload, vision_model = gemini.generate_vision_structured(
                prompt=_build_qc_prompt(
                    scene.model_copy(update={"image_prompt": current_prompt}),
                    min_score=threshold,
                ),
                image_paths=[image_path, character_sheet],
                response_schema=_VisionQCPayload,
                system_instruction=_SYSTEM_INSTRUCTION,
            )
            passed = payload.scores.min_score >= threshold
            result = SceneQCResult(
                scene_id=scene_id,
                attempt=attempt,
                image_path=str(image_path),
                scores=payload.scores,
                passed=passed,
                issues=payload.issues,
                corrective_notes=payload.corrective_notes,
                rewritten_prompt=payload.rewritten_prompt or None,
                model_used=vision_model,
            )
            all_results.append(result)
            last_result = result

            logger.info(
                "[Stage 3b] Scene %02d attempt %d -> char=%d fact=%d notext=%d appeal=%d | %s",
                scene_id,
                attempt,
                payload.scores.character_consistency,
                payload.scores.fact_match,
                payload.scores.text_watermark_absence,
                payload.scores.visual_appeal,
                "PASS" if passed else "FAIL",
            )

            if passed or attempt > retry_budget:
                break

            # Automatically rewrite prompt and regenerate.
            current_prompt = payload.rewritten_prompt.strip() or current_prompt
            notes = payload.corrective_notes.strip() or "; ".join(payload.issues)
            logger.info(
                "[Stage 3b] Regenerating scene %02d (retry %d/%d) with QC corrections...",
                scene_id,
                attempt,
                retry_budget,
            )
            if regen_calls_made > 0 and delay_sec > 0:
                logger.info(
                    "[Stage 3b] Quota guard: sleeping %.1fs before regenerating scene %02d...",
                    delay_sec,
                    scene_id,
                )
                time.sleep(delay_sec)
            regenerated = regenerate_scene_image(
                run_id=run_id,
                scene=scene,
                aspect_ratio=storyboard.aspect_ratio,
                character_sheet_path=character_sheet,
                bible=bible,
                prompt_override=current_prompt,
                corrective_notes=notes,
                client=client,
                attempt=attempt + 1,
                settings=cfg,
            )
            if regenerated is None:
                logger.info("Queued 1x1 correction for scene %02d", scene_id)
                break
            new_path, full_prompt, img_model = regenerated
            regen_calls_made += 1
            image_path = new_path
            record.image_path = str(new_path)
            record.prompt_used = full_prompt
            record.model_used = img_model
            record.attempts = attempt + 1

        if last_result is not None:
            record.qc_passed = last_result.passed
            record.qc_scores = last_result.scores
            record.qc_notes = last_result.corrective_notes or "; ".join(last_result.issues)

        save_images_manifest(manifest, cfg)

    summary = {
        "run_id": run_id,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "min_score_threshold": threshold,
        "max_retries": retry_budget,
        "total_scenes": len(scene_map),
        "passed_scenes": sum(1 for r in manifest.scenes if r.qc_passed is True),
        "failed_scenes": sum(1 for r in manifest.scenes if r.qc_passed is False),
        "results": [r.model_dump() for r in all_results],
    }
    qc_report_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(
        "[Stage 3b] QC report saved to %s (passed=%d/%d).",
        qc_report_path,
        summary["passed_scenes"],
        summary["total_scenes"],
    )
    return all_results
