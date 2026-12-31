"""Wait for complete manual deliveries without repeatedly calling Gemini or uploading twice."""

import logging
import time
from PIL import Image
from iciv.image_providers.batch_drop import BatchDropProvider
from iciv.stage2_concept import load_storyboard
from iciv.stage3_images import load_images_manifest, run_stage3_images
from iciv.stage3b_vision_qc import run_stage3b_vision_qc
from iciv.stage4_video import run_stage4_video
from iciv.stage5_package import run_stage5_package
from iciv.stage5_upload import run_stage5_upload

logger = logging.getLogger(__name__)


def wait_for_drop(folder, *kinds):
    queue = BatchDropProvider(folder)
    jobs = queue.pending(*kinds)
    if not jobs:
        return False
    logger.info("Waiting in %s for %s", queue.inbox, [j.filename for j in jobs])
    previous = {}
    while True:
        stable = True
        for job in jobs:
            path = queue.find_source(job.filename)
            if path is None:
                stable = False
                continue
            try:
                stamp = (path.stat().st_size, path.stat().st_mtime_ns)
                if previous.get(path) != stamp:
                    previous[path] = stamp
                    stable = False
                    continue
                with Image.open(path) as im:
                    im.load()
            except (OSError, ValueError):
                stable = False
        if stable:
            return True
        time.sleep(2)


def watch_inbox(args, cfg):
    run = args.run_id
    folder = cfg.run_dir(run)
    if args.upload and (folder / "upload_receipt.json").is_file():
        raise RuntimeError("This run already has an upload receipt. Skipping duplicate upload.")
    board = load_storyboard(run, cfg)
    opts = dict(
        settings=cfg,
        thumbnail_text_override=args.thumbnail_text,
        no_thumb_text=args.no_thumb_text,
        skip_qc=args.skip_qc,
    )
    run_stage3_images(run, settings=cfg, force=args.force)
    run_stage5_package(run, metadata_only=True, **opts)
    while wait_for_drop(folder, "scene", "grid", "retry"):
        run_stage3_images(run, settings=cfg)
    if not args.skip_qc:
        while True:
            run_stage3b_vision_qc(run, settings=cfg)
            if not wait_for_drop(folder, "retry"):
                break
        passed = {r.scene_id for r in load_images_manifest(run, cfg).scenes if r.qc_passed}
        if passed != {s.scene_id for s in board.scenes}:
            raise RuntimeError("Scene QC is incomplete or failed after the correction budget.")
    result = run_stage4_video(run, settings=cfg)
    if result.status != "completed":
        raise RuntimeError("Video render failed")
    while True:
        wait_for_drop(folder, "thumbnail")
        pkg = run_stage5_package(run, **opts)
        if not BatchDropProvider(folder).pending("thumbnail"):
            break
    if args.upload:
        if not pkg.thumbnail_16x9_path or (pkg.thumbnail_qc_min_score or 0) < 7:
            raise RuntimeError("Thumbnail missing or below the QC threshold")
        receipt = run_stage5_upload(
            run,
            privacy_status=args.privacy,
            publish_at_ist=getattr(args, "publish_at_ist", None),
            post_comment=args.post_comment,
            settings=cfg,
        )
        print(receipt.video_url)
    return 0


def watch_flow_inbox(args, cfg):
    """Wait for clip_01.mp4 .. clip_0N.mp4 in runs/<run_id>/flow_clips/, then stitch, package & upload."""
    run = args.run_id
    folder = cfg.run_dir(run)
    flow_dir = folder / "flow_clips"
    flow_dir.mkdir(parents=True, exist_ok=True)
    if args.upload and (folder / "upload_receipt.json").is_file():
        raise RuntimeError("This run already has an upload receipt. Skipping duplicate upload.")
    board = load_storyboard(run, cfg)
    expected = [flow_dir / c.filename for c in board.flow_clips] or [
        flow_dir / f"clip_{i:02d}.mp4" for i in range(1, 6)
    ]
    logger.info("Watching %s for %s", flow_dir, [p.name for p in expected])
    previous: dict = {}
    while True:
        stable = True
        for path in expected:
            if not path.is_file() or path.stat().st_size <= 4096:
                stable = False
                continue
            stamp = (path.stat().st_size, path.stat().st_mtime_ns)
            if previous.get(path) != stamp:
                previous[path] = stamp
                stable = False
        if stable:
            break
        time.sleep(3)

    result = run_stage4_video(run, settings=cfg)
    if result.status != "completed":
        raise RuntimeError(f"Flow video stitch failed: {result.notes}")
    logger.info(
        "[Flow Watcher] Rendered %s (%.2fs, %.2f LUFS)",
        result.output_video_path,
        result.duration_sec or 0.0,
        result.loudness_lufs or 0.0,
    )
    pkg = run_stage5_package(
        run,
        thumbnail_text_override=args.thumbnail_text,
        no_thumb_text=args.no_thumb_text,
        skip_qc=args.skip_qc,
        settings=cfg,
    )
    if args.upload:
        receipt = run_stage5_upload(
            run,
            privacy_status=args.privacy,
            publish_at_ist=getattr(args, "publish_at_ist", None),
            post_comment=args.post_comment,
            settings=cfg,
        )
        print(
            f"[OK] Flow Autopilot Upload -> {receipt.video_url} "
            f"(privacy={receipt.privacy_status}, publishAt={receipt.publish_at_utc or 'immediate'})"
        )
    else:
        print(f"[OK] Flow Autopilot Packaged -> {pkg.selected_title} ({pkg.thumbnail_16x9_path})")
    return 0
