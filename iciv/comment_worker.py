"""Deferred first-comment queue & worker for scheduled CurioAxiom YouTube uploads.

YouTube rejects `commentThreads.insert` while a scheduled video is still `private`.
Scheduled uploads append an entry to `state/curioaxiom/pending_comments.json`; this
worker runs at 10:05 AM and 10:15 AM IST via Windows Task Scheduler and posts any
comment whose video passed `publish_at_utc + 2 minutes`.

Usage:
  .venv\\Scripts\\python.exe -m iciv.comment_worker
  .venv\\Scripts\\python.exe -m iciv.comment_worker --dry-run
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from iciv.config import ICIVSettings, get_settings

logger = logging.getLogger("iciv.comment_worker")


def pending_comments_path(settings: ICIVSettings | None = None) -> Path:
    cfg = settings or get_settings()
    return cfg.legacy_history_path.parent / "pending_comments.json"


def _load_queue(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save_queue(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def enqueue_pending_comment(
    *,
    video_id: str,
    comment_text: str,
    publish_at_utc: str,
    settings: ICIVSettings | None = None,
) -> Path:
    """Append a deferred pinned comment to `state/curioaxiom/pending_comments.json`."""
    path = pending_comments_path(settings)
    entries = _load_queue(path)
    if not any(str(e.get("video_id") or "") == video_id for e in entries):
        entries.append(
            {
                "video_id": video_id,
                "comment_text": comment_text.strip(),
                "publish_at_utc": publish_at_utc,
                "posted": False,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
    _save_queue(path, entries)
    logger.info(
        "[Comment Queue] Queued comment for video_id=%s (publish_at_utc=%s) -> %s",
        video_id,
        publish_at_utc,
        path,
    )
    return path


def _parse_utc(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def process_pending_comments(
    *,
    dry_run: bool = False,
    now_utc: datetime | None = None,
    post_fn=None,
    settings: ICIVSettings | None = None,
) -> dict[str, int]:
    """Post all due unposted comments where `now >= publish_at_utc + 2 minutes`."""
    cfg = settings or get_settings()
    path = pending_comments_path(cfg)
    entries = _load_queue(path)
    if not entries:
        logger.info("[Comment Worker] Queue empty (%s).", path)
        return {"checked": 0, "posted": 0, "skipped_not_due": 0, "failed": 0}

    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    checked = posted = skipped = failed = 0
    uploader = None

    for entry in entries:
        if entry.get("posted") is True:
            continue
        checked += 1
        vid = str(entry.get("video_id") or "").strip()
        text = str(entry.get("comment_text") or "").strip()
        pub_raw = str(entry.get("publish_at_utc") or "").strip()
        if not vid or not text or not pub_raw:
            entry["last_error"] = "Missing video_id, comment_text, or publish_at_utc"
            failed += 1
            continue
        try:
            due_at = _parse_utc(pub_raw) + timedelta(minutes=2)
        except ValueError:
            entry["last_error"] = f"Invalid publish_at_utc: {pub_raw}"
            failed += 1
            continue

        if now < due_at:
            logger.info("[Comment Worker] %s not due until %s (now=%s).", vid, due_at.isoformat(), now.isoformat())
            skipped += 1
            continue

        if dry_run:
            logger.info("[Comment Worker] Dry-run: would post comment for %s.", vid)
            posted += 1
            continue

        try:
            if post_fn is not None:
                ok = bool(post_fn(vid, text))
            else:
                if uploader is None:
                    from autopilot.config import Settings
                    from autopilot.youtube import YouTubeUploader

                    uploader = YouTubeUploader(
                        Settings(
                            channel_profile="curioaxiom",
                            expected_youtube_channel_id="UCpddoAgL5DCidscCMx4WMHQ",
                            youtube_category_id="28",
                            enable_uploads=False,
                        )
                    )
                if not uploader.auth.has_force_ssl():
                    entry["last_error"] = "OAuth token lacks youtube.force-ssl scope."
                    failed += 1
                    continue
                ok = bool(uploader.post_first_comment(vid, text))

            if ok:
                entry["posted"] = True
                entry["posted_at"] = now.isoformat()
                entry.pop("last_error", None)
                posted += 1
                logger.info("[Comment Worker] Posted comment on %s.", vid)
            else:
                entry["last_error"] = "YouTube API returned False (will retry)."
                failed += 1
        except Exception as exc:
            entry["last_error"] = str(exc)[:300]
            failed += 1
            logger.warning("[Comment Worker] Failed posting comment on %s: %s", vid, exc)

    if not dry_run:
        _save_queue(path, entries)

    return {
        "checked": checked,
        "posted": posted,
        "skipped_not_due": skipped,
        "failed": failed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m iciv.comment_worker",
        description="Post due deferred first comments from state/curioaxiom/pending_comments.json.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Inspect due items without posting or mutating queue.")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    stats = process_pending_comments(dry_run=args.dry_run)
    print(
        f"[OK] Comment Worker -> checked={stats['checked']} posted={stats['posted']} "
        f"not_due={stats['skipped_not_due']} failed={stats['failed']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
