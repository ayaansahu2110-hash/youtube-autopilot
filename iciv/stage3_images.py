"""Stage 3 (Images): Generate scene PNGs with resumable single-canvas and grid requests."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from iciv.character import (
    build_consistent_scene_prompt,
    load_character_bible,
    require_character_sheet,
)
from iciv.config import ICIVSettings, get_settings
from iciv.gemini_client import GeminiClient
from iciv.image_providers import GRID_MODES, ImageSession
from iciv.image_providers.batch_drop import Job
from iciv.image_tools.grid_slicer import build_grid_prompt, slice_grid
from iciv.schemas import ImagesManifest, SceneAssetRecord, SceneSpec
from iciv.stage2_concept import load_storyboard

logger = logging.getLogger(__name__)


def compose_locked_image_prompt(
    scene: SceneSpec,
    bible: dict[str, Any],
    *,
    aspect_ratio: str,
    prompt_override: str | None = None,
    corrective_notes: str | None = None,
) -> str:
    """Combine scene prompt + character bible style lock via build_consistent_scene_prompt."""
    effective_scene = (
        scene.model_copy(update={"image_prompt": prompt_override.strip()})
        if prompt_override
        else scene
    )
    return build_consistent_scene_prompt(
        effective_scene,
        bible=bible,
        aspect_ratio=aspect_ratio,
        corrective_notes=corrective_notes,
    )


def load_images_manifest(run_id: str, settings: ICIVSettings | None = None) -> ImagesManifest:
    """Load `runs/<run_id>/images_manifest.json`."""
    cfg = settings or get_settings()
    path = cfg.run_dir(run_id) / "images_manifest.json"
    if not path.exists():
        raise FileNotFoundError(f"Stage 3 artifact not found: {path}. Run --stage images first.")
    return ImagesManifest.model_validate_json(path.read_text(encoding="utf-8"))


def save_images_manifest(manifest: ImagesManifest, settings: ICIVSettings | None = None) -> Path:
    cfg = settings or get_settings()
    manifest.updated_at = datetime.now(timezone.utc).isoformat()
    path = cfg.run_dir(manifest.run_id) / "images_manifest.json"
    temp = path.with_suffix(".json.tmp")
    temp.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    temp.replace(path)
    return path


def load_qc_passed_scene_ids(run_id: str, settings: ICIVSettings | None = None) -> set[int]:
    """Return scene_ids that already passed QC in `runs/<run_id>/qc_report.json`."""
    cfg = settings or get_settings()
    qc_path = cfg.run_dir(run_id) / "qc_report.json"
    if not qc_path.exists():
        return set()
    try:
        data = json.loads(qc_path.read_text(encoding="utf-8"))
        passed_ids: set[int] = set()
        for item in data.get("results", []):
            if (
                isinstance(item, dict)
                and item.get("passed") is True
                and item.get("scene_id") is not None
            ):
                passed_ids.add(int(item["scene_id"]))
        return passed_ids
    except (OSError, ValueError, json.JSONDecodeError):
        return set()


def _store(image, target):
    # Finish decoding and writing before replacing a previous scene.
    tmp = target.with_suffix(".png.tmp")
    image.convert("RGB").save(tmp, format="PNG")
    tmp.replace(target)


def regenerate_scene_image(
    *,
    run_id: str,
    scene: SceneSpec,
    aspect_ratio: str,
    character_sheet_path: Path,
    bible: dict[str, Any],
    prompt_override: str | None = None,
    corrective_notes: str | None = None,
    client: GeminiClient | None = None,
    settings: ICIVSettings | None = None,
    attempt: int = 2,
) -> tuple[Path, str, str] | None:
    """A QC correction is always a fresh single, never its original grid."""
    cfg = settings or get_settings()
    prompt = compose_locked_image_prompt(
        scene,
        bible,
        aspect_ratio=aspect_ratio,
        prompt_override=prompt_override,
        corrective_notes=corrective_notes,
    )
    job = Job(
        f"scene_{scene.scene_id:02d}_retry_{attempt:02d}.png",
        [scene.scene_id],
        aspect_ratio,
        prompt,
        "retry",
    )
    with ImageSession(cfg, run_id, client=client) as session:
        session.reference = character_sheet_path
        result = session.request(job)
        if not result:
            return None
        path, model = result
        target = cfg.scenes_dir(run_id) / f"scene_{scene.scene_id:02d}.png"
        with Image.open(path) as im:
            _store(im, target)
        session.complete(job, path)
        return target, prompt, model


def _plan(needed, story, bible, mode, queue, selected):
    """Pin existing grid numbers and panel slots even when drops arrive out of order."""
    if mode not in GRID_MODES:
        raise ValueError(f"Unknown grid mode {mode!r}")
    remaining = set(needed)
    jobs = []
    for old in queue.pending("scene", "grid", "retry"):
        if selected is not None and not selected.intersection(old.scene_ids):
            continue
        if old.kind == "retry":
            if remaining.intersection(old.scene_ids):
                jobs.append(old)
                remaining.difference_update(old.scene_ids)
            else:
                old.status = "superseded"
        elif (
            remaining.intersection(old.scene_ids)
            and old.aspect_ratio == story.aspect_ratio
            and (
                (old.kind == "grid" and mode != "1x1")
                or (old.kind == "scene" and (mode == "1x1" or old.scene_ids == [1]))
            )
        ):
            jobs.append(old)
            remaining.difference_update(old.scene_ids)
        else:
            old.status = "superseded"
    group = []
    for scene in story.scenes:
        if scene.scene_id not in remaining:
            continue
        if scene.scene_id == 1 or mode == "1x1":
            prompt = compose_locked_image_prompt(scene, bible, aspect_ratio=story.aspect_ratio)
            jobs.append(
                Job(f"scene_{scene.scene_id:02d}.png", [scene.scene_id], story.aspect_ratio, prompt)
            )
        else:
            group.append(scene)
    index = 1
    for start in range(0, len(group), 4):
        while f"grid_{index:02d}.png" in queue.jobs:
            index += 1
        chunk = group[start : start + 4]
        jobs.append(
            Job(
                f"grid_{index:02d}.png",
                [s.scene_id for s in chunk],
                story.aspect_ratio,
                build_grid_prompt(chunk, bible, story.aspect_ratio),
                "grid",
            )
        )
        index += 1
    return jobs


def run_stage3_images(
    run_id: str,
    *,
    force: bool = False,
    scene_ids: set[int] | None = None,
    settings: ICIVSettings | None = None,
    client: GeminiClient | None = None,
    image_provider: str | None = None,
    grid_mode: str | None = None,
) -> ImagesManifest:
    cfg = settings or get_settings()
    story = load_storyboard(run_id, cfg)
    is_cloud_puppet = story.video_mode == "cloud_puppet"
    sheet = cfg.character_sheet_path if is_cloud_puppet else require_character_sheet(cfg)
    bible = load_character_bible(cfg)
    folder = cfg.scenes_dir(run_id)
    manifest = ImagesManifest(
        run_id=run_id,
        format=story.format,
        aspect_ratio=story.aspect_ratio,
        character_sheet_path=str(sheet),
    )
    records = {}
    previous = None
    if (cfg.run_dir(run_id) / "images_manifest.json").is_file():
        previous = load_images_manifest(run_id, cfg)
        records = {r.scene_id: r.model_copy(deep=True) for r in previous.scenes}
    passed = load_qc_passed_scene_ids(run_id, cfg)
    passed.update(i for i, r in records.items() if r.qc_passed is True)

    def persist():
        nonlocal previous
        manifest.scenes = [records[i] for i in sorted(records)]
        if previous is not None and previous.scenes == manifest.scenes:
            manifest.updated_at = previous.updated_at
            return
        save_images_manifest(manifest, cfg)
        previous = manifest.model_copy(deep=True)

    with ImageSession(
        cfg,
        run_id,
        client=client,
        provider=image_provider,
        prefer_cloud=is_cloud_puppet,
    ) as session:
        queue = session.queue
        retries = {j.scene_ids[0] for j in queue.pending("retry")}
        needed = set()
        for scene in story.scenes:
            i = scene.scene_id
            target = folder / f"scene_{i:02d}.png"
            record = records.get(i)
            if record and not target.exists() and Path(record.image_path).is_file():
                target = Path(record.image_path)
            exists = target.is_file() and target.stat().st_size > 0
            if exists:
                if not record:
                    records[i] = SceneAssetRecord(
                        scene_id=i,
                        image_path=str(target),
                        prompt_used=scene.image_prompt,
                        qc_passed=True if i in passed else None,
                    )
                elif not Path(record.image_path).is_file():
                    record.image_path = str(target)
            else:
                records.pop(i, None)
            if scene_ids is not None and i not in scene_ids:
                continue
            if exists and (i in passed or (not force and i not in retries)):
                continue
            needed.add(i)
        if is_cloud_puppet:
            # Cloud puppet renders crisp single 4:3 fact cards (Axiom is animated live on top).
            jobs = [
                Job(
                    f"scene_{scene.scene_id:02d}.png",
                    [scene.scene_id],
                    "4:3",
                    (
                        f"Hero subject: {scene.fact_visual_anchor}. {scene.image_prompt} "
                        "No character, no text, no letters, no numbers, no labels, no watermark."
                    ),
                )
                for scene in story.scenes
                if scene.scene_id in needed
            ]
        else:
            jobs = _plan(needed, story, bible, grid_mode or cfg.grid_mode, queue, scene_ids)
        if session.backend is queue:
            queue.jobs.update({j.filename: j for j in jobs})
        if queue.jobs:
            queue.save(sheet)
        for k, job in enumerate(jobs):
            if k and session.backend is not queue and cfg.image_delay_sec > 0:
                time.sleep(cfg.image_delay_sec)
            request = session.request(job)
            if request is None:
                logger.info("Waiting for inbox/%s (scenes %s)", job.filename, job.scene_ids)
                continue
            path, model = request
            if job.kind == "grid":
                panels = slice_grid(path, story.aspect_ratio)
            else:
                with Image.open(path) as image:
                    panels = [image.convert("RGB")]
            for position, i in enumerate(job.scene_ids):
                if i not in needed:
                    continue
                target = folder / f"scene_{i:02d}.png"
                _store(panels[position], target)
                records[i] = SceneAssetRecord(
                    scene_id=i,
                    image_path=str(target),
                    prompt_used=job.prompt,
                    model_used=model,
                    attempts=records[i].attempts + 1 if i in records else 1,
                )
            persist()
            session.complete(job, path)
        persist()
    return manifest
