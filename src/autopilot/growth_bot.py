"""Organic Growth & YPP Monetization Accelerator Bot.

100% YouTube ToS-compliant automated optimization loop:
- Syncs full upload history + live YouTube Analytics retention/watch-time across channels
- Extracts real breakout winners vs low-view (<15v, >72h) stalled uploads
- Links viral Shorts directly to top Long-form videos to compound 4,000 watch hours
- Updates stalled upload metadata (never alters high-performing winners)
- Saves concrete sequel topics & YPP progress telemetry into learning.json
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autopilot.config import PROFILE_CONFIGS, Settings
from autopilot.learning import DailyLearningLoop
from autopilot.state import StateStore
from autopilot.youtube import YouTubeUploader


class OrganicGrowthBot:
    """Automated policy-compliant retention, funnel, and SEO optimizer."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.state = StateStore(settings.state_file)
        self.uploader = YouTubeUploader(settings)

    def analyze_and_boost(
        self,
        *,
        optimize_stalled: bool = True,
        max_stalled_updates: int = 3,
    ) -> dict:
        """Refresh real analytics, compute YPP telemetry, inject watch-next funnels, and queue winner sequels."""
        report = DailyLearningLoop(self.settings, self.state).refresh(force_analytics=True)
        videos = list(self.state.data.get("videos", [])) if isinstance(self.state.data, dict) else []

        winners = self.state.top_performers(limit=5)
        long_winners = [
            v for v in videos
            if v.get("format") == "long" and v.get("video_id")
        ]
        long_winners.sort(
            key=lambda v: float((v.get("analytics") or {}).get("views", 0) or 0),
            reverse=True,
        )
        short_winners = [
            v for v in videos
            if v.get("format") == "short" and v.get("video_id")
        ]
        short_winners.sort(
            key=lambda v: float((v.get("analytics") or {}).get("views", 0) or 0),
            reverse=True,
        )

        # Build Watch-Next funnel prioritizing #1 Long-form (watch hours) + #1 Short (velocity)
        watch_next_targets: list[str] = []
        if long_winners:
            lw = long_winners[0]
            watch_next_targets.append(f"- Full Deep Dive: {str(lw.get('title') or '')[:55]} -> https://youtube.com/watch?v={lw['video_id']}")
        if short_winners:
            sw = short_winners[0]
            watch_next_targets.append(f"- Trending Short: {str(sw.get('title') or '')[:55]} -> https://youtube.com/shorts/{sw['video_id']}")

        stalled_updated = 0
        if optimize_stalled and max_stalled_updates > 0 and self.settings.youtube_token_file.exists():
            stalled_updated = self._rescue_stalled_videos(
                videos=videos,
                watch_next_lines=watch_next_targets,
                limit=max_stalled_updates,
            )

        sequels = self._extract_sequel_topics(winners)
        short_retentions = [
            float((v.get("analytics") or {}).get("averageViewPercentage", 0) or 0)
            for v in short_winners
            if float((v.get("analytics") or {}).get("views", 0) or 0) >= 20
        ]
        avg_short_ret = round(sum(short_retentions) / len(short_retentions), 1) if short_retentions else None

        mon = dict(report.get("monetization") or {})
        summary = {
            "profile": self.settings.channel_profile,
            "channel": self.settings.channel_display_name,
            "subscribers": mon.get("subscribers", 0),
            "est_long_watch_hours_365d": mon.get("estimated_long_watch_hours_365d"),
            "est_shorts_views_90d": mon.get("estimated_shorts_views_90d"),
            "bottleneck": mon.get("bottleneck", "unknown"),
            "avg_short_retention_pct": avg_short_ret,
            "top_winner_title": winners[0].get("title") if winners else None,
            "top_winner_views": int(float((winners[0].get("analytics") or {}).get("views", 0) or 0)) if winners else 0,
            "stalled_videos_upgraded": stalled_updated,
            "sequel_topics": sequels,
        }

        # Persist sequel suggestions into learning.json for future script/topic prompts.
        if sequels and isinstance(report, dict):
            report["sequel_topics"] = sequels
            if watch_next_targets:
                report["watch_next_funnel"] = watch_next_targets
            learn_path = Path(self.settings.learning_file)
            learn_path.parent.mkdir(parents=True, exist_ok=True)
            learn_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

        return summary

    def _rescue_stalled_videos(
        self,
        *,
        videos: list[dict],
        watch_next_lines: list[str],
        limit: int,
    ) -> int:
        """Per @akshverma 2J7_e6hOlnM: never edit winners; only upgrade stalled (<15v, >72h) videos."""
        cutoff = datetime.now(timezone.utc) - timedelta(hours=72)
        stalled_ids: list[str] = []
        for v in videos:
            vid = str(v.get("video_id") or "")
            if not vid:
                continue
            views = float((v.get("analytics") or {}).get("views", 0) or 0)
            if views >= 15:
                continue
            created_raw = str(v.get("created_at") or "").strip()
            if not created_raw:
                continue
            try:
                created_dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                if created_dt.tzinfo is None:
                    created_dt = created_dt.replace(tzinfo=timezone.utc)
                if created_dt > cutoff:
                    continue
            except ValueError:
                continue
            stalled_ids.append(vid)

        if not stalled_ids:
            return 0

        cfg = PROFILE_CONFIGS.get(self.settings.channel_profile, {})
        default_tags = [t.strip() for t in str(cfg.get("topic_queries") or "").split(",") if t.strip()][:8]
        watch_block = ("Watch next:\n" + "\n".join(watch_next_lines)) if watch_next_lines else ""
        cta_line = f"Subscribe to {self.settings.channel_display_name} and tell us your thoughts in the comments!"
        lang = self.settings.default_audio_language

        try:
            youtube = self.uploader._service()
            details = youtube.videos().list(part="id,snippet", id=",".join(stalled_ids[:limit])).execute(num_retries=2).get("items", [])
        except Exception:
            return 0
        updated = 0
        for item in details:
            vid = str(item.get("id") or "")
            sn = dict(item.get("snippet") or {})
            desc = str(sn.get("description") or "")
            tags = list(sn.get("tags") or [])
            changed = False
            if watch_block and "watch next:" not in desc.lower():
                desc = (desc.rstrip() + "\n\n" + watch_block).strip()
                changed = True
            if cta_line.lower() not in desc.lower():
                desc = (desc.rstrip() + "\n\n" + cta_line).strip()
                changed = True
            for tag in default_tags:
                if tag.lower() not in {t.lower() for t in tags} and len(tags) < 25:
                    tags.append(tag)
                    changed = True
            if sn.get("defaultLanguage") != lang:
                sn["defaultLanguage"] = lang
                changed = True
            if sn.get("defaultAudioLanguage") != lang:
                sn["defaultAudioLanguage"] = lang
                changed = True
            if not changed:
                continue
            sn["description"] = desc[:5000]
            sn["tags"] = tags[:30]
            sn["categoryId"] = str(sn.get("categoryId") or self.settings.youtube_category_id)
            try:
                youtube.videos().update(part="snippet", body={"id": vid, "snippet": sn}).execute(num_retries=2)
                updated += 1
            except Exception:
                continue
        return updated

    @staticmethod
    def _extract_sequel_topics(winners: list[dict]) -> list[str]:
        sequels: list[str] = []
        for w in winners[:3]:
            raw = re.sub(r"#\S+", "", str(w.get("title") or "")).strip()
            if raw:
                sequels.append(f"{raw[:65]} — Deeper Secret & Part 2 Breakdown")
        return sequels
