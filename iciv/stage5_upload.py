"""Stage 5 (Upload Bridge): Upload final.mp4 via CurioAxiom's existing YouTubeUploader & sync histories.

Reuses OAuth credential loading, channel identity lock, and `post_first_comment()` from
`src/autopilot/youtube.py` without modifying anything in `src/autopilot/`.

Default privacy: `privacy_status="public"` (override with `--privacy private|unlisted|public`).
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from iciv.comment_worker import enqueue_pending_comment
from iciv.config import ICIVSettings, get_settings
from iciv.history import append_used_topic, normalize_topic
from iciv.schemas import PrivacyStatusType, UploadReceipt
from iciv.stage1_idea import load_idea
from iciv.stage2_concept import load_storyboard
from iciv.stage5_package import load_packaging

logger = logging.getLogger(__name__)


def compute_publish_at_utc(
    ist_hhmm: str = "10:00",
    *,
    now_utc: datetime | None = None,
    min_lead_minutes: int = 15,
) -> str:
    """Compute the next upcoming IST HH:MM slot as UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`.

    If current IST time is at least `min_lead_minutes` before today's slot (e.g., 9:00-9:44 AM IST
    for 10:00), schedules for today. Otherwise rolls over to tomorrow (never fails invalidPublishAt).
    """
    parts = (ist_hhmm or "10:00").strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected HH:MM for publish_at_ist, got {ist_hhmm!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Out-of-range IST time {ist_hhmm!r}")

    ist = ZoneInfo("Asia/Kolkata")
    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(ist)
    candidate_ist = now_ist.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if (candidate_ist - now_ist) < timedelta(minutes=min_lead_minutes):
        candidate_ist = candidate_ist + timedelta(days=1)
    return candidate_ist.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_legacy_uploader(privacy_status: PrivacyStatusType):
    """Instantiate CurioAxiom's existing YouTubeUploader pointing at secrets/youtube_token_curioaxiom.json."""
    from autopilot.config import Settings
    from autopilot.youtube import YouTubeUploader

    legacy_settings = Settings(
        channel_profile="curioaxiom",
        expected_youtube_channel_id="UCpddoAgL5DCidscCMx4WMHQ",
        enable_uploads=True,
        upload_privacy_status=privacy_status,
        allow_public_uploads=(privacy_status == "public"),
        publish_peak_scheduling=False,
        youtube_category_id="28",
    )
    return YouTubeUploader(legacy_settings)


def _sync_legacy_curioaxiom_history(
    *,
    topic: str,
    title: str,
    video_id: str,
    video_format: str,
    script_preview: str,
    publish_at_utc: str | None = None,
    settings: ICIVSettings,
) -> Path:
    """Append upload record into `state/curioaxiom/history.json`, creating a `.bak` on first write."""
    path = settings.legacy_history_path
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = path.with_suffix(path.suffix + ".bak")
    if path.exists() and not backup_path.exists():
        shutil.copy2(path, backup_path)
        logger.info("[Stage 5] Created first-write backup: %s", backup_path)

    data: dict = {"videos": [], "topics": []}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
                data.setdefault("videos", [])
                data.setdefault("topics", [])
        except (OSError, json.JSONDecodeError):
            data = {"videos": [], "topics": []}

    now = datetime.now(timezone.utc).isoformat()
    fmt = "short" if video_format == "shorts" else "long"

    known_topic_norms = {
        normalize_topic(str(item.get("topic") or item.get("title") or ""))
        for item in data["topics"]
        if isinstance(item, dict)
    }
    if normalize_topic(topic) not in known_topic_norms:
        data["topics"].append(
            {
                "topic": topic,
                "title": title,
                "format": fmt,
                "created_at": now,
                "source": "iciv_upload",
            }
        )

    known_video_ids = {str(item.get("video_id") or "") for item in data["videos"] if isinstance(item, dict)}
    if video_id not in known_video_ids:
        record = {
            "video_id": video_id,
            "topic": topic,
            "title": title,
            "format": fmt,
            "script_preview": script_preview[:600],
            "created_at": now,
            "analytics": {},
            "source": "iciv_upload",
        }
        if publish_at_utc:
            record["publish_at"] = publish_at_utc
        data["videos"].append(record)

    data["topics"] = data["topics"][-300:]
    data["videos"] = data["videos"][-300:]
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def run_stage5_upload(
    run_id: str,
    *,
    privacy_status: PrivacyStatusType = "public",
    publish_at_ist: str | None = None,
    post_comment: bool = False,
    settings: ICIVSettings | None = None,
) -> UploadReceipt:
    """Upload `runs/<run_id>/final.mp4` using CurioAxiom's existing OAuth token and save receipt."""
    cfg = settings or get_settings()
    run_dir = cfg.run_dir(run_id)
    video_path = run_dir / "final.mp4"
    packaging_path = run_dir / "packaging.json"

    if not video_path.exists() or video_path.stat().st_size <= 1024:
        raise FileNotFoundError(
            f"Cannot upload: final video not found at {video_path}. Run --stage video --run-id {run_id} first."
        )
    if not packaging_path.exists():
        raise FileNotFoundError(
            f"Cannot upload: packaging manifest not found at {packaging_path}. "
            f"Run --stage package --run-id {run_id} first."
        )

    packaging = load_packaging(run_id, cfg)
    if packaging.thumbnail_fact_accuracy is not None and packaging.thumbnail_fact_accuracy < 7:
        raise RuntimeError("Thumbnail still fails factual QC after rewriting the hook. Upload blocked.")
    idea = load_idea(run_id, cfg)
    storyboard = load_storyboard(run_id, cfg)

    publish_at_utc: str | None = None
    effective_privacy: PrivacyStatusType = privacy_status
    status_body: dict[str, object] = {
        "privacyStatus": privacy_status,
        "selfDeclaredMadeForKids": False,
    }
    if publish_at_ist:
        publish_at_utc = compute_publish_at_utc(publish_at_ist)
        effective_privacy = "private"
        status_body["privacyStatus"] = "private"
        status_body["publishAt"] = publish_at_utc

    uploader = _build_legacy_uploader(effective_privacy)
    youtube = uploader._service()

    logger.info(
        "[Stage 5 Upload] Uploading %s (%s) as privacy=%s publishAt=%s category=%s...",
        video_path.name,
        packaging.selected_title,
        effective_privacy,
        publish_at_utc or "immediate",
        packaging.category_id,
    )
    request = youtube.videos().insert(
        part="snippet,status",
        body={
            "snippet": {
                "title": packaging.selected_title[:100],
                "description": packaging.description[:5000],
                "tags": packaging.tags[:15],
                "categoryId": packaging.category_id or "28",
                "defaultLanguage": "en",
                "defaultAudioLanguage": "en",
            },
            "status": status_body,
        },
        media_body=MediaFileUpload(str(video_path), chunksize=-1, resumable=True),
    )

    response = None
    while response is None:
        _, response = request.next_chunk()
    video_id = str(response["id"])
    video_url = (
        f"https://www.youtube.com/shorts/{video_id}"
        if packaging.video_format == "shorts"
        else f"https://www.youtube.com/watch?v={video_id}"
    )

    # Best-effort custom thumbnail attachment (Shorts/unverified accounts may reject).
    thumbnail_applied = False
    thumbnail_note = ""
    thumb_path = Path(packaging.thumbnail_16x9_path) if packaging.thumbnail_16x9_path else None
    if thumb_path and thumb_path.exists():
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg", resumable=False),
            ).execute()
            thumbnail_applied = True
            thumbnail_note = f"Applied custom thumbnail {thumb_path.name}."
        except HttpError as exc:
            status_code = getattr(getattr(exc, "resp", None), "status", "unknown")
            thumbnail_note = (
                f"YouTube rejected custom thumbnail (HTTP {status_code}): "
                "continuing without crashing (common on vertical Shorts or unverified accounts)."
            )
            logger.warning("[Stage 5 Upload] %s", thumbnail_note)
    else:
        thumbnail_note = "No thumbnail_16x9.jpg present; YouTube auto-thumbnail retained."

    # Optional pinned comment (deferred to pending_comments.json when video is scheduled private).
    comment_posted = False
    comment_note = ""
    if post_comment:
        if publish_at_utc:
            queue_path = enqueue_pending_comment(
                video_id=video_id,
                comment_text=packaging.pinned_comment,
                publish_at_utc=publish_at_utc,
                settings=cfg,
            )
            comment_note = (
                f"Scheduled video is private until {publish_at_utc}; queued first comment in {queue_path} "
                "for iciv.comment_worker (10:05 AM / 10:15 AM IST)."
            )
        elif uploader.auth.has_force_ssl():
            comment_posted = bool(
                uploader.post_first_comment(video_id, packaging.pinned_comment, youtube=youtube)
            )
            comment_note = (
                "Posted pinned comment successfully."
                if comment_posted
                else "YouTube API declined comment insertion (non-fatal)."
            )
        else:
            comment_note = (
                "Skipped comment: existing OAuth token lacks youtube.force-ssl scope. "
                f"Suggested pinned comment preserved: {packaging.pinned_comment}"
            )
            logger.warning("[Stage 5 Upload] %s", comment_note)
    else:
        comment_note = "Skipped (--post-comment not passed)."

    # Dual-history deduplication sync strictly after successful upload.
    synced_paths: list[str] = []
    iciv_hist = append_used_topic(
        idea.winner.title,
        run_id=run_id,
        video_format=packaging.video_format,
        settings=cfg,
    )
    synced_paths.append(str(iciv_hist))

    legacy_hist = _sync_legacy_curioaxiom_history(
        topic=idea.winner.title,
        title=packaging.selected_title,
        video_id=video_id,
        video_format=packaging.video_format,
        script_preview=storyboard.full_script,
        publish_at_utc=publish_at_utc,
        settings=cfg,
    )
    synced_paths.append(str(legacy_hist))

    receipt = UploadReceipt(
        run_id=run_id,
        video_id=video_id,
        video_url=video_url,
        privacy_status=effective_privacy,
        thumbnail_applied=thumbnail_applied,
        thumbnail_note=thumbnail_note,
        comment_posted=comment_posted,
        pinned_comment_text=packaging.pinned_comment,
        comment_note=comment_note,
        publish_at_utc=publish_at_utc,
        synced_histories=synced_paths,
    )
    receipt_path = run_dir / "upload_receipt.json"
    receipt_path.write_text(receipt.model_dump_json(indent=2), encoding="utf-8")
    logger.info(
        "[Stage 5 Upload] Complete -> %s (privacy=%s, publishAt=%s)",
        video_url,
        effective_privacy,
        publish_at_utc or "immediate",
    )
    return receipt
