"""Tests for 10:00 AM IST scheduling rollover and deferred first-comment worker."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from iciv.comment_worker import (
    enqueue_pending_comment,
    pending_comments_path,
    process_pending_comments,
)
from iciv.config import ICIVSettings
from iciv.stage5_upload import compute_publish_at_utc


def test_compute_publish_at_utc_same_day_when_15m_ahead() -> None:
    # 09:30 AM IST == 04:00 AM UTC -> 30 min before 10:00 AM IST -> TODAY 04:30:00Z.
    now = datetime(2026, 12, 31, 4, 0, 0, tzinfo=timezone.utc)
    assert compute_publish_at_utc("10:00", now_utc=now) == "2026-12-31T04:30:00Z"


def test_compute_publish_at_utc_boundary_15_minutes() -> None:
    # 09:45 AM IST == 04:15 AM UTC -> exactly 15 min ahead -> TODAY 04:30:00Z.
    now = datetime(2026, 12, 31, 4, 15, 0, tzinfo=timezone.utc)
    assert compute_publish_at_utc("10:00", now_utc=now) == "2026-12-31T04:30:00Z"


def test_compute_publish_at_utc_rolls_over_when_under_15m() -> None:
    # 09:46 AM IST == 04:16 AM UTC -> only 14 min ahead -> TOMORROW 04:30:00Z.
    now = datetime(2026, 12, 31, 4, 16, 0, tzinfo=timezone.utc)
    assert compute_publish_at_utc("10:00", now_utc=now) == "2027-01-01T04:30:00Z"


def test_compute_publish_at_utc_rolls_over_in_evening() -> None:
    # 19:00 PM IST == 13:30 UTC -> TOMORROW 04:30:00Z.
    now = datetime(2026, 12, 31, 13, 30, 0, tzinfo=timezone.utc)
    assert compute_publish_at_utc("10:00", now_utc=now) == "2027-01-01T04:30:00Z"


def test_pending_comments_queue_and_worker(tmp_path: Path) -> None:
    cfg = ICIVSettings(legacy_history_path=tmp_path / "state" / "history.json")
    q_path = enqueue_pending_comment(
        video_id="vid_abc123",
        comment_text="What would happen if it stopped?",
        publish_at_utc="2027-01-01T04:30:00Z",
        settings=cfg,
    )
    # Duplicate enqueue must be ignored.
    enqueue_pending_comment(
        video_id="vid_abc123",
        comment_text="Duplicate text",
        publish_at_utc="2027-01-01T04:30:00Z",
        settings=cfg,
    )
    assert q_path == pending_comments_path(cfg)
    assert len(json.loads(q_path.read_text(encoding="utf-8"))) == 1

    posted_calls: list[tuple[str, str]] = []

    def fake_post(vid: str, text: str) -> bool:
        posted_calls.append((vid, text))
        return True

    # Before publish_at + 2 min -> must skip.
    s1 = process_pending_comments(
        now_utc=datetime(2027, 1, 1, 4, 31, 0, tzinfo=timezone.utc),
        post_fn=fake_post,
        settings=cfg,
    )
    assert s1 == {"checked": 1, "posted": 0, "skipped_not_due": 1, "failed": 0}
    assert posted_calls == []

    # At publish_at + 5 min (10:05 AM IST) -> must post & mark posted=True.
    s2 = process_pending_comments(
        now_utc=datetime(2027, 1, 1, 4, 35, 0, tzinfo=timezone.utc),
        post_fn=fake_post,
        settings=cfg,
    )
    assert s2 == {"checked": 1, "posted": 1, "skipped_not_due": 0, "failed": 0}
    assert posted_calls == [("vid_abc123", "What would happen if it stopped?")]

    # Second run (10:15 AM IST retry) -> already posted, must NOT double-post!
    s3 = process_pending_comments(
        now_utc=datetime(2027, 1, 1, 4, 45, 0, tzinfo=timezone.utc),
        post_fn=fake_post,
        settings=cfg,
    )
    assert s3 == {"checked": 0, "posted": 0, "skipped_not_due": 0, "failed": 0}
    assert len(posted_calls) == 1
