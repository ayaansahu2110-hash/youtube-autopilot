"""Stage 4 input validation, engine selection and render manifest lifecycle."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from iciv.config import ICIVSettings, get_settings
from iciv.schemas import RenderManifest, StoryboardSpec
from iciv.stage2_concept import load_storyboard
from iciv.stage3_images import load_images_manifest

VideoEngineFn = Callable[
    [StoryboardSpec, list[Path], Path, Path],
    dict[str, object] | None,
]


def _save(manifest: RenderManifest) -> None:
    target = Path(manifest.storyboard_path).with_name("render_manifest.json")
    target.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")


def prepare_render_manifest(
    run_id: str,
    *,
    fps: int = 30,
    settings: ICIVSettings | None = None,
) -> RenderManifest:
    """Collect inputs for a dry-run or render without contacting speech services."""
    cfg = settings or get_settings()
    if fps < 1:
        raise ValueError("fps must be positive")
    run_dir = cfg.run_dir(run_id)
    storyboard = load_storyboard(run_id, cfg)
    images_manifest_path = run_dir / "images_manifest.json"
    width, height = (1080, 1920) if storyboard.format == "shorts" else (1920, 1080)
    if cfg.preview:
        width, height = width // 2, height // 2

    by_id = {}
    if images_manifest_path.is_file():
        images = load_images_manifest(run_id, cfg)
        by_id = {r.scene_id: Path(r.image_path) for r in images.scenes}

    paths = []
    notes = []
    for scene in storyboard.scenes:
        default = run_dir / "scenes" / f"scene_{scene.scene_id:02d}.png"
        path = by_id.get(scene.scene_id, default)
        if not path.is_absolute():
            path = next(
                (base / path for base in (run_dir, cfg.repo_root) if (base / path).is_file()),
                default,
            )
        if not path.is_file():
            path = default
        if scene.scene_id == 1 and (run_dir / "scene_01_video.mp4").is_file():
            notes.append("Opening scene uses scene_01_video.mp4.")
            # Keep the scene slot even when a hook has no reference still.
            paths.append(str(path))
        elif path.is_file():
            paths.append(str(path))
        else:
            notes.append(f"Missing scene image for scene_id={scene.scene_id}.")

    manifest = RenderManifest(
        run_id=run_id,
        format=storyboard.format,
        aspect_ratio=storyboard.aspect_ratio,
        resolution=f"{width}x{height}",
        fps=fps,
        status="prepared",
        storyboard_path=str(run_dir / "storyboard.json"),
        images_manifest_path=str(images_manifest_path),
        scene_image_paths=paths,
        output_video_path=str(run_dir / "final.mp4"),
        temp_work_dir=str(cfg.run_temp_dir(run_id)),
        duration_sec=storyboard.estimated_total_duration_sec,
        notes=notes,
    )
    _save(manifest)
    return manifest


def _discover_flow_clips(run_dir: Path, storyboard: StoryboardSpec) -> list[Path]:
    """Return ordered existing Flow clips under `runs/<run_id>/flow_clips/`."""
    flow_dir = run_dir / "flow_clips"
    if not flow_dir.is_dir():
        return []
    if storyboard.flow_clips:
        expected = [flow_dir / c.filename for c in storyboard.flow_clips]
        return [p for p in expected if p.is_file() and p.stat().st_size > 1024]
    return sorted(
        p for p in flow_dir.glob("clip_*.mp4") if p.is_file() and p.stat().st_size > 1024
    )


def run_stage4_video(
    run_id: str,
    *,
    fps: int = 30,
    engine: VideoEngineFn | None = None,
    settings: ICIVSettings | None = None,
) -> RenderManifest:
    """Render with Flow continuous stitcher, local 2.5D engine, or custom extension."""
    cfg = settings or get_settings()
    run_dir = cfg.run_dir(run_id)
    board = load_storyboard(run_id, cfg)
    flow_clips = _discover_flow_clips(run_dir, board)
    use_flow = (board.video_mode == "flow_continuous" or (run_dir / "flow_clips" / "clip_01.mp4").is_file())

    if engine is None and use_flow:
        manifest = prepare_render_manifest(run_id, fps=fps, settings=cfg)
        output = Path(manifest.output_video_path)
        temp_dir = Path(manifest.temp_work_dir)
        expected_n = len(board.flow_clips) or len(flow_clips)
        if not flow_clips or (board.flow_clips and len(flow_clips) < expected_n):
            msg = (
                f"Flow clips incomplete: found {len(flow_clips)}/{expected_n} in "
                f"{run_dir / 'flow_clips'}."
            )
            manifest.status = "failed"
            manifest.notes.append(msg)
            _save(manifest)
            raise RuntimeError(msg)
        try:
            from iciv.video_tools.flow_stitcher import stitch_flow_clips

            width, height = map(int, manifest.resolution.split("x"))
            meta = stitch_flow_clips(
                board,
                flow_clips,
                output,
                temp_dir,
                settings=cfg,
                fps=fps,
                size=(width, height),
            )
            fields = (
                "duration_sec",
                "engine_name",
                "voice_path",
                "captions_path",
                "loudness_lufs",
                "scene_durations_ms",
            )
            data = manifest.model_dump()
            data.update({key: meta[key] for key in fields if key in meta})
            data["scene_image_paths"] = [str(p) for p in flow_clips]
            manifest = RenderManifest.model_validate({**data, "status": "completed"})
        except Exception as exc:
            manifest.status = "failed"
            manifest.notes.append(str(exc))
            _save(manifest)
            raise
        _save(manifest)
        return manifest

    manifest = prepare_render_manifest(run_id, fps=fps, settings=cfg)
    output = Path(manifest.output_video_path)
    temp_dir = Path(manifest.temp_work_dir)
    try:
        images = [Path(p) for p in manifest.scene_image_paths]
        if len(images) != len(board.scenes):
            raise RuntimeError(
                f"Cannot render: expected {len(board.scenes)} scene images, found {len(images)}. "
                + " ".join(manifest.notes)
            )
        if engine is None:
            width, height = map(int, manifest.resolution.split("x"))
            if board.video_mode == "cloud_puppet":
                from iciv.video_tools.cloud_puppet_renderer import render_with_cloud_puppet_engine

                meta = render_with_cloud_puppet_engine(
                    board, images, output, temp_dir, settings=cfg, fps=fps, size=(width, height)
                )
            else:
                from iciv.video_tools.renderer import render_with_2_5d_engine

                meta = render_with_2_5d_engine(
                    board, images, output, temp_dir, settings=cfg, fps=fps, size=(width, height)
                )
        else:
            before = output.stat() if output.is_file() else None
            meta = engine(board, images, output, temp_dir) or {}
            if (
                not output.is_file()
                or not output.stat().st_size
                or (
                    before
                    and (before.st_mtime_ns, before.st_size)
                    == (output.stat().st_mtime_ns, output.stat().st_size)
                )
            ):
                manifest.status = "failed"
                manifest.notes.append("Attached engine did not produce a new final.mp4.")
                _save(manifest)
                return manifest
        fields = (
            "duration_sec",
            "engine_name",
            "voice_path",
            "captions_path",
            "loudness_lufs",
            "whisper_words",
            "whisper_aligned_words",
            "scene_durations_ms",
        )
        data = manifest.model_dump()
        data.update({key: meta[key] for key in fields if key in meta})
        for key in ("voice_path", "captions_path"):
            if data[key] is not None:
                data[key] = str(data[key])
        manifest = RenderManifest.model_validate({**data, "status": "completed"})
    except Exception as exc:
        manifest.status = "failed"
        manifest.notes.append(str(exc))
        _save(manifest)
        raise
    _save(manifest)
    return manifest
