"""Master CLI orchestrator for the CurioAxiom ICIV pipeline.

Usage examples:
  python -m iciv.pipeline --stage idea --format shorts --dry-run
  python -m iciv.pipeline --stage concept --run-id 20261231_101500 --format shorts --dry-run
  python -m iciv.pipeline --stage all --run-id my_run_01 --format shorts
  python -m iciv.pipeline --stage images --run-id my_run_01
  python -m iciv.pipeline --stage qc --run-id my_run_01
  python -m iciv.pipeline --stage video --run-id my_run_01
  python -m iciv.pipeline --generate-character-sheet
"""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from dataclasses import replace
from datetime import datetime, timezone

from iciv.analytics_sync import sync_curioaxiom_analytics
from iciv.character import (
    check_character_sheet,
    generate_character_sheet,
    select_character_sheet,
)
from iciv.config import get_settings
from iciv.handover import write_autopilot_handover
from iciv.image_providers import GRID_MODES, PROVIDERS
from iciv.image_providers.base import ProviderUnavailable
from iciv.image_providers.batch_drop import BatchDropProvider
from iciv.schemas import FormatType, VideoModeType
from iciv.stage1_idea import run_stage1_idea
from iciv.stage2_concept import run_stage2_concept
from iciv.stage3_images import run_stage3_images
from iciv.stage3b_vision_qc import run_stage3b_vision_qc
from iciv.stage4_video import prepare_render_manifest, run_stage4_video
from iciv.stage5_package import run_stage5_package
from iciv.stage5_upload import run_stage5_upload

logger = logging.getLogger("iciv")


def _default_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"iciv_{stamp}_{uuid.uuid4().hex[:6]}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m iciv.pipeline",
        description="CurioAxiom ICIV (Idea -> Concept -> Image -> Video) pipeline orchestrator.",
    )
    parser.add_argument(
        "--stage",
        choices=("all", "analytics", "idea", "concept", "images", "qc", "video", "package", "upload"),
        default="all",
        help="Pipeline stage to execute (default: all; stops after package unless --upload is passed).",
    )
    parser.add_argument(
        "--sync-analytics",
        action="store_true",
        help="Refresh state/curioaxiom/learning.json and build learning_context before running stages.",
    )
    parser.add_argument(
        "--prepare-autopilot",
        action="store_true",
        help="Run Stage 1 + Stage 2 + batch_drop image/thumbnail queues and emit runs/<run_id>/autopilot_handover.json.",
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help="Resumable run identifier under runs/<run_id>/. Auto-generated if omitted.",
    )
    parser.add_argument(
        "--format",
        dest="video_format",
        choices=("shorts", "long"),
        default="shorts",
        help="Video format: shorts (9:16) or long (16:9).",
    )
    parser.add_argument(
        "--video-mode",
        choices=("cloud_puppet", "flow_continuous", "25d_stills"),
        default="flow_continuous",
        help="Storyboard/render mode: cloud_puppet (free GitHub Actions + Rhubarb lip-sync), flow_continuous (Google Flow), or 25d_stills (legacy).",
    )
    parser.add_argument(
        "--topic-hint",
        default=None,
        help="Optional editorial domain/angle hint for Stage 1.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Skip mutating history/used_topics.json; in --stage all, stop after Stage 2 (plus Stage 4 manifest check).",
    )
    parser.add_argument(
        "--skip-qc",
        action="store_true",
        help="When running --stage all or --stage images, skip automatic Stage 3b Vision QC.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force regeneration of existing scene images or character sheet.",
    )
    parser.add_argument(
        "--generate-character-sheet",
        action="store_true",
        help="Generate 3 candidate sheets into assets/candidates/axiom_v1..v3.png and exit.",
    )
    parser.add_argument(
        "--select-character",
        default=None,
        metavar="PATH",
        help="Copy a chosen candidate (e.g. assets/candidates/axiom_v1.png) into assets/character_sheet.png and exit.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    parser.add_argument("--preview", action="store_true", help="Render Stage 4 at half resolution.")
    parser.add_argument(
        "--image-provider",
        choices=PROVIDERS,
        help="Artwork backend for scenes, QC repairs and thumbnails.",
    )
    parser.add_argument(
        "--grid-mode",
        choices=GRID_MODES,
        help="Batch up to four scenes per canvas. Hooks and thumbnails stay single.",
    )
    parser.add_argument(
        "--watch-inbox",
        action="store_true",
        help="Resume an existing storyboard and wait for batch images through packaging. Add --upload to publish.",
    )
    parser.add_argument(
        "--watch-flow-inbox",
        action="store_true",
        help="Watch runs/<run_id>/flow_clips/ for clip_01..05.mp4, then stitch, package, and upload.",
    )
    parser.add_argument(
        "--keep-temp", action="store_true", help="Retain Stage 4 audio and timing files."
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="Explicitly authorize YouTube upload when running --stage all (safety guardrail).",
    )
    parser.add_argument(
        "--privacy",
        choices=("private", "unlisted", "public"),
        default="public",
        help="YouTube upload privacy status (default: public; overridden to private+publishAt when --publish-at-ist is set).",
    )
    parser.add_argument(
        "--publish-at-ist",
        default=None,
        metavar="HH:MM",
        help="Schedule upload for next upcoming HH:MM Asia/Kolkata (e.g. '10:00' -> 04:30:00Z). Rolls to tomorrow if <15m away.",
    )
    parser.add_argument(
        "--post-comment",
        action="store_true",
        default=True,
        help="Post Stage 5 pinned_comment after upload (default: enabled for autopilot).",
    )
    parser.add_argument(
        "--no-post-comment",
        dest="post_comment",
        action="store_false",
        help="Skip posting pinned_comment after upload.",
    )
    parser.add_argument(
        "--thumbnail-text",
        default=None,
        help="Manual override for Stage 5 thumbnail_hook_text (2-4 punchy words).",
    )
    parser.add_argument(
        "--no-thumb-text",
        action="store_true",
        help="Export Stage 5 thumbnail_16x9.jpg without composited Pillow typography.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        return _run(argv)
    except ProviderUnavailable as exc:
        print(f"[UNAVAILABLE] {exc}")
        return 2


def _run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )

    cfg = get_settings()
    settings = replace(
        cfg,
        preview=args.preview,
        keep_temp=args.keep_temp,
        image_provider=args.image_provider or cfg.image_provider,
        grid_mode=args.grid_mode or cfg.grid_mode,
    )
    if args.watch_flow_inbox:
        if not args.run_id or args.dry_run:
            parser.error("--watch-flow-inbox needs --run-id and cannot be combined with --dry-run")
        from iciv.watch import watch_flow_inbox

        return watch_flow_inbox(args, settings)
    if args.watch_inbox:
        if not args.run_id or args.dry_run or args.stage not in ("images", "all"):
            parser.error(
                "--watch-inbox needs --run-id and --stage all or images, without --dry-run"
            )
        if args.upload and (args.skip_qc or args.preview):
            parser.error("A watched upload requires full resolution and quality checks")
        from iciv.watch import watch_inbox

        return watch_inbox(args, replace(settings, image_provider="batch_drop", qc_max_retries=1))
    logger.info("ICIV temp_work_dir=%s | runs_dir=%s", settings.temp_work_dir, settings.runs_dir)

    if args.select_character:
        chosen = select_character_sheet(args.select_character, settings)
        print(f"[OK] Promoted '{args.select_character}' -> {chosen}")
        return 0

    if args.generate_character_sheet:
        candidates = generate_character_sheet(settings, force=args.force, count=3)
        print("[OK] Generated 3 character sheet candidates:")
        for path in candidates:
            print(f"  - {path}")
        print(
            "Inspect them and promote your favorite with:\n"
            "  .venv\\Scripts\\python.exe -m iciv.pipeline --select-character assets/candidates/axiom_v1.png"
        )
        return 0

    run_id = args.run_id or _default_run_id()
    video_format: FormatType = args.video_format
    video_mode: VideoModeType = args.video_mode
    stage: str = args.stage

    if args.sync_analytics or stage == "analytics":
        ctx = sync_curioaxiom_analytics(dry_run=args.dry_run, settings=settings)
        print(
            f"[OK] Analytics Sync -> source={ctx['source']} | analyzed={ctx['total_videos_analyzed']} | "
            f"top={len(ctx['top_5'])} | bottom={len(ctx['bottom_5'])}"
        )
        if stage == "analytics":
            return 0

    if args.prepare_autopilot:
        sheet_ok, sheet_path = check_character_sheet(settings)
        if not sheet_ok:
            print(f"[BLOCKED] Missing reference image: {sheet_path}")
            return 2
        prep_settings = replace(settings, image_provider="batch_drop")
        idea = run_stage1_idea(
            run_id,
            video_format=video_format,
            topic_hint=args.topic_hint,
            dry_run=args.dry_run,
            settings=prep_settings,
        )
        storyboard = run_stage2_concept(
            run_id,
            video_format=video_format,
            video_mode=video_mode,
            dry_run=args.dry_run,
            settings=prep_settings,
        )
        if video_mode == "25d_stills":
            run_stage3_images(run_id, force=args.force, settings=prep_settings)
        pkg = run_stage5_package(
            run_id,
            thumbnail_text_override=args.thumbnail_text,
            no_thumb_text=args.no_thumb_text,
            metadata_only=True,
            settings=prep_settings,
        )
        handover_path = write_autopilot_handover(
            run_id,
            video_format=video_format,
            video_mode=video_mode,
            privacy=args.privacy,
            image_provider=args.image_provider or settings.image_provider,
            settings=prep_settings,
        )
        print(
            f"[OK] Autopilot prepared -> run_id={run_id} | mode={video_mode} | topic='{idea.winner.title}' | "
            f"units={len(storyboard.flow_clips) or len(storyboard.scenes)} | title='{pkg.selected_title}'"
        )
        print(f"[HANDOVER] {handover_path}")
        return 0

    def waiting(*kinds):
        queue = BatchDropProvider(settings.run_dir(run_id))
        pending = queue.pending(*kinds)
        if pending:
            print(
                f"[WAITING] {len(pending)} image request(s). See {queue.run_dir / 'pending_prompts.md'} "
                f"and place the results in {queue.inbox}. Rerun this stage to import."
            )
        return bool(pending)

    # A second --stage all invocation must keep the exact storyboard whose
    # prompts were issued, including when grids arrived out of order.
    resume = False
    resume_package = False
    if stage == "all" and not args.dry_run:
        queue = BatchDropProvider(settings.run_dir(run_id))
        resume = bool(queue.pending())
        resume_package = resume and not queue.pending("scene", "grid", "retry")

    if stage in ("all", "idea") and not resume:
        idea = run_stage1_idea(
            run_id,
            video_format=video_format,
            topic_hint=args.topic_hint,
            dry_run=args.dry_run,
            settings=settings,
        )
        print(
            f"[OK] Stage 1 Idea -> run_id={run_id} | Winner: '{idea.winner.title}' "
            f"(score={idea.winner.total_score:.2f}/100)"
        )

    if stage in ("all", "concept") and not resume:
        storyboard = run_stage2_concept(
            run_id,
            video_format=video_format,
            video_mode=video_mode,
            dry_run=args.dry_run,
            settings=settings,
        )
        if video_mode == "flow_continuous":
            print(
                f"[OK] Stage 2 Concept (flow_continuous) -> {len(storyboard.flow_clips)} clips | "
                f"~{storyboard.estimated_total_duration_sec:.1f}s | {storyboard.aspect_ratio}"
            )
        else:
            print(
                f"[OK] Stage 2 Concept -> {len(storyboard.scenes)} scenes | "
                f"~{storyboard.estimated_total_duration_sec:.1f}s | {storyboard.aspect_ratio}"
            )

    if stage == "all" and args.dry_run:
        manifest = prepare_render_manifest(run_id, settings=settings)
        print(
            f"[OK] Dry-run stopped before image generation. Artifacts ready under runs/{run_id}/ "
            f"(RenderManifest status={manifest.status})."
        )
        sheet_ok, sheet_path = check_character_sheet(settings)
        if not sheet_ok:
            print(
                f"[INFO] Character sheet missing at {sheet_path}. "
                "Run `python -m iciv.pipeline --generate-character-sheet` before Stage 3."
            )
        return 0

    if stage in ("all", "images") and not resume_package and video_mode != "flow_continuous":
        if video_mode != "cloud_puppet":
            sheet_ok, sheet_path = check_character_sheet(settings)
            if not sheet_ok:
                print(
                    f"[BLOCKED] Missing reference image: {sheet_path}\n"
                    "Generate it first with: python -m iciv.pipeline --generate-character-sheet\n"
                    "or place your approved mascot turnaround PNG at assets/character_sheet.png."
                )
                return 2
        img_manifest = run_stage3_images(run_id, force=args.force, settings=settings)
        print(f"[OK] Stage 3 Images -> {len(img_manifest.scenes)} scenes saved.")
        if waiting("scene", "grid", "retry"):
            return 0

        if not args.skip_qc and video_mode != "cloud_puppet":
            qc_results = run_stage3b_vision_qc(run_id, settings=settings)
            print(f"[OK] Stage 3b Vision QC -> {len(qc_results)} evaluations completed.")

    elif stage == "qc":
        sheet_ok, sheet_path = check_character_sheet(settings)
        if not sheet_ok:
            print(f"[BLOCKED] Missing reference image: {sheet_path}")
            return 2
        qc_results = run_stage3b_vision_qc(run_id, settings=settings)
        print(f"[OK] Stage 3b Vision QC -> {len(qc_results)} evaluations completed.")

    if stage in ("all", "qc", "images") and waiting("retry"):
        return 0

    if stage in ("all", "video") and not resume_package:
        if args.dry_run:
            manifest = prepare_render_manifest(run_id, settings=settings)
            print(
                f"[OK] Stage 4 manifest prepared (status={manifest.status}) -> "
                f"{settings.run_dir(run_id) / 'render_manifest.json'}"
            )
        else:
            manifest = run_stage4_video(run_id, settings=settings)
            print(f"[OK] Stage 4 Video -> {manifest.output_video_path} ({manifest.status})")
            if manifest.status != "completed":
                return 1

    if stage in ("all", "package"):
        pkg = run_stage5_package(
            run_id,
            thumbnail_text_override=args.thumbnail_text,
            no_thumb_text=args.no_thumb_text,
            metadata_only=args.dry_run,
            skip_qc=args.skip_qc,
            settings=settings,
        )
        if not args.dry_run and waiting("thumbnail"):
            return 0
        print(
            f"[OK] Stage 5 Package -> title='{pkg.selected_title}' ({len(pkg.selected_title)} chars) | "
            f"hook='{pkg.thumbnail_hook_text}' | thumb={pkg.thumbnail_16x9_path or 'metadata-only'}"
        )

    should_upload = (stage == "upload") or (stage == "all" and args.upload)
    if should_upload:
        if args.dry_run:
            print("[OK] Dry-run: skipped live YouTube upload and history sync.")
        else:
            receipt = run_stage5_upload(
                run_id,
                privacy_status=args.privacy,
                publish_at_ist=args.publish_at_ist,
                post_comment=args.post_comment,
                settings=settings,
            )
            print(
                f"[OK] Stage 5 Upload -> {receipt.video_url} (privacy={receipt.privacy_status}, "
                f"publishAt={receipt.publish_at_utc or 'immediate'}) | "
                f"thumb_applied={receipt.thumbnail_applied} | comment_posted={receipt.comment_posted}"
            )
    elif stage == "all":
        print(
            "[SAFEGUARD] --stage all stopped after Stage 5 packaging. "
            "Pass --upload explicitly (and optionally --privacy private|unlisted|public) to publish."
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
