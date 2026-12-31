"""Generate `runs/<run_id>/autopilot_handover.json` for zero-manual browser autopilot runs."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from iciv.config import ICIVSettings, get_settings
from iciv.image_providers.batch_drop import BatchDropProvider


def write_autopilot_handover(
    run_id: str,
    *,
    video_format: str = "shorts",
    video_mode: str = "flow_continuous",
    privacy: str = "public",
    image_provider: str = "batch_drop",
    settings: ICIVSettings | None = None,
) -> Path:
    """Write a machine-readable JSON manifest for either Flow video clips or 2.5D image batches."""
    cfg = settings or get_settings()
    run_dir = cfg.run_dir(run_id)

    if video_mode == "flow_continuous":
        from iciv.stage2_concept import load_storyboard

        storyboard = load_storyboard(run_id, cfg)
        flow_dir = run_dir / "flow_clips"
        flow_dir.mkdir(parents=True, exist_ok=True)
        clip_jobs: list[dict[str, Any]] = []
        for clip in storyboard.flow_clips:
            clip_jobs.append(
                {
                    "clip_id": clip.clip_id,
                    "filename": clip.filename,
                    "kind": "flow_clip",
                    "aspect_ratio": storyboard.aspect_ratio,
                    "target_duration_sec": clip.target_duration_sec,
                    "spoken_dialogue": clip.spoken_dialogue,
                    "bridge_end_pose": clip.bridge_end_pose,
                    "sfx_cue": clip.sfx_cue,
                    "start_frame_source": clip.start_frame_source,
                    "expected_path": str(flow_dir / clip.filename),
                    "extract_last_frame_cmd": (
                        f".venv\\Scripts\\python.exe -m iciv.video_tools.extract_last_frame "
                        f"\"{flow_dir / clip.filename}\" \"{flow_dir / f'clip_{clip.clip_id:02d}_last.png'}\""
                    ),
                    "prompt": clip.flow_prompt,
                }
            )
        # Optional thumbnail prompt from packaging.json if prepared.
        pkg_path = run_dir / "packaging.json"
        optional_thumbnail: dict[str, Any] | None = None
        if pkg_path.is_file():
            try:
                pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
                optional_thumbnail = {
                    "filename": "thumbnail_raw.png",
                    "expected_path": str(run_dir / "inbox" / "thumbnail_raw.png"),
                    "prompt": pkg.get("thumbnail_prompt", ""),
                    "note": "Optional: if omitted, Stage 5 extracts the sharpest hero frame from clip_01.mp4 automatically.",
                }
            except (OSError, json.JSONDecodeError):
                pass

        handover: dict[str, Any] = {
            "schema_version": "2.0",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "run_id": run_id,
            "format": video_format,
            "video_mode": "flow_continuous",
            "privacy": privacy,
            "image_provider": image_provider,
            "run_dir": str(run_dir),
            "flow_clips_dir": str(flow_dir),
            "reference_image": str(cfg.character_sheet_path),
            "voice_profile": storyboard.voice_profile,
            "flow_prompts_md": str(run_dir / "flow_prompts.md"),
            "pending_clip_count": len(clip_jobs),
            "clips": clip_jobs,
            "optional_thumbnail": optional_thumbnail,
            "resume_command": (
                f"powershell -ExecutionPolicy Bypass -File scripts/run_curioaxiom_iciv.ps1 "
                f"-ResumeRunId {run_id} -VideoMode flow_continuous -Format {video_format} "
                f"-Privacy {privacy} -WatchInbox"
            ),
        }
        out_path = run_dir / "autopilot_handover.json"
        out_path.write_text(json.dumps(handover, indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path

    queue = BatchDropProvider(run_dir)
    pending_jobs = queue.pending()

    jobs_payload: list[dict[str, Any]] = []
    for job in pending_jobs:
        jobs_payload.append(
            {
                **asdict(job),
                "expected_inbox_path": str(queue.inbox / job.filename),
                "reference_image": str(cfg.character_sheet_path),
            }
        )

    handover = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
        "format": video_format,
        "video_mode": "25d_stills",
        "privacy": privacy,
        "image_provider": image_provider,
        "run_dir": str(run_dir),
        "inbox_dir": str(queue.inbox),
        "reference_image": str(cfg.character_sheet_path),
        "pending_prompts_md": str(run_dir / "pending_prompts.md"),
        "pending_job_count": len(jobs_payload),
        "jobs": jobs_payload,
        "resume_command": (
            f"powershell -ExecutionPolicy Bypass -File scripts/run_curioaxiom_iciv.ps1 "
            f"-ResumeRunId {run_id} -VideoMode 25d_stills -Format {video_format} "
            f"-Privacy {privacy} -ImageProvider {image_provider}"
        ),
    }
    out_path = run_dir / "autopilot_handover.json"
    out_path.write_text(json.dumps(handover, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path
