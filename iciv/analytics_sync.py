"""Closed-loop YouTube analytics sync & learning_context builder for CurioAxiom ICIV.

Reuses CurioAxiom's existing OAuth client (`secrets/youtube_token_curioaxiom.json`) and
`AnalyticsClient` from `src/autopilot/` without breaking `state/curioaxiom/learning.json`.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from iciv.config import ICIVSettings, get_settings

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _performance_score(item: dict[str, Any]) -> float:
    """Balanced score prioritizing real views + engagement + retention without 80-view loop spikes."""
    m = item.get("metrics") or {}
    views = float(m.get("views", 0) or 0)
    likes = float(m.get("likes", 0) or 0)
    comments = float(m.get("comments", 0) or 0)
    subs = float(m.get("subscribersGained", 0) or 0)
    retention = float(m.get("averageViewPercentage", 0) or 0)
    # Cap retention multiplier so tiny-view looped Shorts don't outrank proven 1,000+ view winners.
    capped_ret = min(150.0, max(0.0, retention))
    ret_bonus = (capped_ret / 100.0) * min(views, 1200.0) * 0.35
    return round(views + likes * 20.0 + comments * 35.0 + subs * 250.0 + ret_bonus, 2)


def _classify_hook_pattern(title: str) -> str:
    low = (title or "").strip().lower()
    if re.search(r"\b\d[\d,]*[- ](?:year|second|foot|mile|degree|g)\b", low):
        return "Concrete-number marvel ('The [Number]-[Unit] [Unexpected Object]')"
    if re.search(r"\b(?:paradox|broke|defies|must|never|had to)\b", low):
        return "Counterintuitive contradiction ('Why [Subject] Must/Defies/Never [Action]')"
    if low.startswith("why "):
        return "Direct 'Why' mystery targeting a concrete physical mechanism"
    if low.startswith("how "):
        return "Direct 'How' mechanism reveal"
    return "Tight curiosity-gap reveal"


def _infer_domains(titles: list[str]) -> list[str]:
    buckets = {
        "engineering paradoxes & extreme structures": (
            "bridge", "jet", "sr-71", "helicopter", "aerogel", "flight", "concrete", "computer", "f1", "tire",
        ),
        "ancient history & lost engineering": (
            "roman", "qin", "terracotta", "pyramid", "2,000-year", "ancient", "bronze",
        ),
        "counterintuitive physics & materials": (
            "aerogel", "boiling", "ice", "helium", "gravity", "physics", "paradox", "sway",
        ),
        "deep space & planetary extremes": (
            "venus", "saturn", "mars", "moon", "planet", "orbit", "space", "solar",
        ),
        "mathematics & abstract puzzles": (
            "prime", "math", "theorem", "proof", "four color",
        ),
    }
    counts: Counter[str] = Counter()
    for t in titles:
        low = t.lower()
        for domain, keywords in buckets.items():
            if any(kw in low for kw in keywords):
                counts[domain] += 1
    return [dom for dom, _ in counts.most_common(4)]


def _compact_entry(item: dict[str, Any]) -> dict[str, Any]:
    m = item.get("metrics") or {}
    return {
        "title": str(item.get("title") or "").strip(),
        "format": str(item.get("format") or "short"),
        "views": int(round(float(m.get("views", 0) or 0))),
        "likes": int(round(float(m.get("likes", 0) or 0))),
        "comments": int(round(float(m.get("comments", 0) or 0))),
        "avg_view_pct": round(float(m.get("averageViewPercentage", 0) or 0), 1),
        "avg_view_sec": round(float(m.get("averageViewDuration", 0) or 0), 1),
        "subs_gained": int(round(float(m.get("subscribersGained", 0) or 0))),
        "score": _performance_score(item),
        "hook_pattern": _classify_hook_pattern(str(item.get("title") or "")),
    }


def build_learning_context(
    learning_data: dict[str, Any],
    *,
    source: str = "local_cache_fallback",
) -> dict[str, Any]:
    """Extract top 5 winners, bottom 5 underperformers, and prompt-ready guidance."""
    raw_pool: dict[str, dict[str, Any]] = {}
    for bucket_name in ("own_analytics", "own_winners"):
        for item in learning_data.get(bucket_name) or []:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            key = title.lower()
            existing = raw_pool.get(key)
            if existing is None or _performance_score(item) > _performance_score(existing):
                raw_pool[key] = item

    # Prefer Shorts for hook/topic comparisons when enough Shorts exist.
    all_entries = [_compact_entry(v) for v in raw_pool.values()]
    shorts_entries = [e for e in all_entries if e["format"] == "short"]
    ranked_pool = shorts_entries if len(shorts_entries) >= 8 else all_entries
    ranked = sorted(ranked_pool, key=lambda e: (e["score"], e["views"]), reverse=True)

    top_5 = ranked[:5]
    # Pick bottom 5 strictly from entries below median (avoid duplicating top 5 on tiny sets).
    bottom_5 = list(reversed(ranked[max(len(top_5), len(ranked) - 5) :]))[:5]

    winning_titles = [e["title"] for e in top_5]
    losing_titles = [e["title"] for e in bottom_5]

    pattern_counts = Counter(e["hook_pattern"] for e in top_5)
    winning_patterns = [p for p, _ in pattern_counts.most_common(3)]
    preferred_domains = _infer_domains(winning_titles)

    avoid_domains = [
        d for d in _infer_domains(losing_titles) if d not in preferred_domains
    ]
    avoid_patterns = [
        f"Avoid repeating low-traction angle: '{e['title']}' ({e['views']} views)"
        for e in bottom_5
        if e["views"] < 350
    ][:3]
    if avoid_domains:
        avoid_patterns.insert(
            0,
            f"Deprioritize lower-retention sub-topics unless given a hyper-concrete visual hook: {', '.join(avoid_domains)}",
        )

    lines: list[str] = []
    if top_5:
        lines.append("PROVEN TOP PERFORMERS ON CURIOAXIOM:")
        for e in top_5:
            lines.append(
                f"- \"{e['title']}\" ({e['views']} views, {e['likes']} likes, "
                f"{e['avg_view_pct']}% retention)"
            )
    if preferred_domains:
        lines.append(f"WINNING SUB-TOPICS: {', '.join(preferred_domains)}")
    if winning_patterns:
        lines.append(f"WINNING HOOK STRUCTURES: {'; '.join(winning_patterns)}")
    if avoid_patterns:
        lines.append("UNDERPERFORMERS / PATTERNS TO AVOID:")
        for a in avoid_patterns:
            lines.append(f"- {a}")

    return {
        "updated_at": _utc_now_iso(),
        "source": source,
        "total_videos_analyzed": len(all_entries),
        "top_5": top_5,
        "bottom_5": bottom_5,
        "preferred_domains": preferred_domains,
        "winning_hook_patterns": winning_patterns,
        "avoid_patterns": avoid_patterns,
        "summary_for_llm": "\n".join(lines),
    }


def _fetch_live_curioaxiom_analytics(
    cfg: ICIVSettings,
    *,
    limit: int = 50,
    dry_run: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Pull live CurioAxiom stats via existing YouTubeUploader & Analytics v2 (read-only on history.json)."""
    from datetime import date, timedelta
    from googleapiclient.discovery import build
    from autopilot.config import Settings
    from autopilot.state import StateStore
    from autopilot.youtube import YouTubeUploader

    legacy_settings = Settings(
        channel_profile="curioaxiom",
        expected_youtube_channel_id="UCpddoAgL5DCidscCMx4WMHQ",
        state_file=cfg.legacy_history_path,
        learning_file=cfg.learning_file_path,
        youtube_category_id="28",
        enable_uploads=False,
    )
    if not legacy_settings.youtube_token_file.exists():
        logger.warning(
            "[Analytics Sync] OAuth token not found at %s; using cached learning.json.",
            legacy_settings.youtube_token_file,
        )
        return [], "local_cache_fallback"

    state = StateStore(cfg.legacy_history_path)
    uploader = YouTubeUploader(legacy_settings)

    # 1. Read-only YouTube Analytics API v2 query (retention %, avgViewDuration, subs)
    analytics_by_id: dict[str, dict[str, float]] = {}
    try:
        creds = uploader.auth.credentials(interactive=False)
        ya = build("youtubeAnalytics", "v2", credentials=creds)
        end = date.today()
        start = end - timedelta(days=legacy_settings.analytics_lookback_days)
        report = ya.reports().query(
            ids="channel==MINE",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics=(
                "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
                "likes,comments,shares,subscribersGained"
            ),
            dimensions="video",
            sort="-views",
            maxResults=200,
        ).execute()
        headers = [item["name"] for item in report.get("columnHeaders", [])]
        for row in report.get("rows", []) or []:
            row_map = dict(zip(headers, row, strict=False))
            vid = str(row_map.pop("video", ""))
            if vid:
                analytics_by_id[vid] = {k: float(v or 0) for k, v in row_map.items()}
        logger.info("[Analytics Sync] YouTube Analytics v2 fetched %d videos (dry_run=%s).", len(analytics_by_id), dry_run)
    except Exception as exc:
        logger.warning("[Analytics Sync] YouTube Analytics v2 unavailable (%s); falling back to Data API stats.", exc)

    # 2. Fetch live Data API statistics for recent uploads so fresh uploads have views/likes/comments.
    stats_by_id: dict[str, dict[str, float]] = {}
    recent: list[dict[str, str]] = []
    try:
        recent = uploader.recent_uploads(limit=limit)
        video_ids = [r["video_id"] for r in recent if r.get("video_id")]
        youtube = uploader._service()
        for start in range(0, len(video_ids), 50):
            batch = video_ids[start : start + 50]
            resp = youtube.videos().list(part="statistics", id=",".join(batch)).execute(num_retries=2)
            for item in resp.get("items", []) or []:
                vid = str(item.get("id") or "")
                st = item.get("statistics") or {}
                stats_by_id[vid] = {
                    "views": float(st.get("viewCount", 0) or 0),
                    "likes": float(st.get("likeCount", 0) or 0),
                    "comments": float(st.get("commentCount", 0) or 0),
                }
    except Exception as exc:
        logger.warning("[Analytics Sync] Live Data API stats fetch failed (%s).", exc)
        return [], "local_cache_fallback"

    # Merge Analytics v2 retention metrics (live + cached StateStore) and live Data API counts.
    state_videos = {
        str(v.get("video_id") or ""): v for v in state.data.get("videos", []) if isinstance(v, dict)
    }
    merged: list[dict[str, Any]] = []
    for item in recent:
        vid = item["video_id"]
        st_rec = state_videos.get(vid, {})
        base_metrics = dict(st_rec.get("analytics") or {})
        ya_metrics = analytics_by_id.get(vid, {})
        live_counts = stats_by_id.get(vid, {})
        metrics = {
            "views": max(float(base_metrics.get("views", 0) or 0), float(ya_metrics.get("views", 0) or 0), live_counts.get("views", 0.0)),
            "estimatedMinutesWatched": max(float(base_metrics.get("estimatedMinutesWatched", 0) or 0), float(ya_metrics.get("estimatedMinutesWatched", 0) or 0)),
            "averageViewDuration": float(ya_metrics.get("averageViewDuration") or base_metrics.get("averageViewDuration") or 0),
            "averageViewPercentage": float(ya_metrics.get("averageViewPercentage") or base_metrics.get("averageViewPercentage") or 0),
            "likes": max(float(base_metrics.get("likes", 0) or 0), float(ya_metrics.get("likes", 0) or 0), live_counts.get("likes", 0.0)),
            "comments": max(float(base_metrics.get("comments", 0) or 0), float(ya_metrics.get("comments", 0) or 0), live_counts.get("comments", 0.0)),
            "shares": max(float(base_metrics.get("shares", 0) or 0), float(ya_metrics.get("shares", 0) or 0)),
            "subscribersGained": max(float(base_metrics.get("subscribersGained", 0) or 0), float(ya_metrics.get("subscribersGained", 0) or 0)),
        }
        merged.append(
            {
                "video_id": vid,
                "title": item["title"],
                "format": item.get("format") or str(st_rec.get("format") or "short"),
                "metrics": metrics,
            }
        )
    return merged, "youtube_api_live" if merged else "local_cache_fallback"


def sync_curioaxiom_analytics(
    *,
    dry_run: bool = False,
    limit: int = 50,
    settings: ICIVSettings | None = None,
) -> dict[str, Any]:
    """Pull recent CurioAxiom performance, preserve learning.json schema, and return learning_context."""
    cfg = settings or get_settings()
    path = cfg.learning_file_path

    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError):
            data = {}

    data.setdefault("generated_at", _utc_now_iso())
    data.setdefault("own_analytics", [])
    data.setdefault("own_winners", [])

    live_rows, source = _fetch_live_curioaxiom_analytics(cfg, limit=limit, dry_run=dry_run)
    if live_rows:
        # Merge by normalized title so we never discard older retention metrics not returned in a short window.
        existing_by_title: dict[str, dict[str, Any]] = {}
        for row in data.get("own_analytics") or []:
            if isinstance(row, dict) and row.get("title"):
                existing_by_title[str(row["title"]).strip().lower()] = row

        for row in live_rows:
            key = row["title"].strip().lower()
            prev = existing_by_title.get(key)
            if prev:
                pm = dict(prev.get("metrics") or {})
                nm = dict(row["metrics"])
                for k in ("views", "likes", "comments", "shares", "subscribersGained", "estimatedMinutesWatched"):
                    nm[k] = max(float(pm.get(k, 0) or 0), float(nm.get(k, 0) or 0))
                if nm.get("averageViewPercentage", 0) <= 0 and float(pm.get("averageViewPercentage", 0) or 0) > 0:
                    nm["averageViewPercentage"] = float(pm["averageViewPercentage"])
                if nm.get("averageViewDuration", 0) <= 0 and float(pm.get("averageViewDuration", 0) or 0) > 0:
                    nm["averageViewDuration"] = float(pm["averageViewDuration"])
                existing_by_title[key] = {
                    "title": row["title"],
                    "format": row["format"] if row["format"] != "unknown" else prev.get("format", "short"),
                    "metrics": nm,
                }
            else:
                existing_by_title[key] = {
                    "title": row["title"],
                    "format": row["format"] if row["format"] != "unknown" else "short",
                    "metrics": row["metrics"],
                }

        merged_list = sorted(existing_by_title.values(), key=_performance_score, reverse=True)
        data["own_analytics"] = merged_list[:60]
        data["own_winners"] = [
            row for row in merged_list if row.get("format") == "short"
        ][:5] or merged_list[:5]

    context = build_learning_context(data, source=source)
    data["generated_at"] = _utc_now_iso()
    data["learning_context"] = context

    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        bak = path.with_suffix(path.suffix + ".bak")
        if path.exists() and not bak.exists():
            shutil.copy2(path, bak)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        logger.info("[Analytics Sync] Updated %s (source=%s, analyzed=%d).", path, source, context["total_videos_analyzed"])
    else:
        logger.info("[Analytics Sync] Dry-run complete (source=%s, analyzed=%d); learning.json unchanged.", source, context["total_videos_analyzed"])

    return context


def load_learning_context(settings: ICIVSettings | None = None) -> dict[str, Any] | None:
    """Load `learning_context` from `state/curioaxiom/learning.json` (gracefully returning None)."""
    cfg = settings or get_settings()
    path = cfg.learning_file_path
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        ctx = data.get("learning_context")
        if isinstance(ctx, dict) and ctx.get("summary_for_llm"):
            return ctx
        # Build on the fly from legacy own_analytics / own_winners if not yet synced.
        if data.get("own_analytics") or data.get("own_winners"):
            built = build_learning_context(data, source="local_cache_fallback")
            return built if built.get("summary_for_llm") else None
    except (OSError, json.JSONDecodeError):
        return None
    return None
