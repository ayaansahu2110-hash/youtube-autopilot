from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from autopilot.analytics import AnalyticsClient
from autopilot.config import Settings
from autopilot.state import StateStore
from autopilot.youtube import YouTubeAuth


class DailyLearningLoop:
    """Collect public competitor signals, ByteVexa feedback and YPP progress.

    This intentionally studies patterns (topics, packaging, cadence, audience response)
    rather than copying scripts, wording, thumbnails or a creator's identity.
    Monetization figures are directional estimates only; YouTube Studio's Earn tab is
    authoritative for qualified public watch hours and qualified Shorts views.
    """

    SEARCHES = (
        "AI tools productivity",
        "best AI tools workflow",
        "AI news tools explained",
    )
    FACT_SEARCHES = (
        "viral science facts shorts",
        "history facts documentary shorts",
        "engineering explained shorts",
        "space facts cinematic documentary",
        "Formula 1 engineering explained",
    )
    PROFILE_COMPETITOR_SEARCHES: dict[str, tuple[str, ...]] = {
        "bytevexa": SEARCHES,
        "curioaxiom": FACT_SEARCHES,
        "wondertales": (
            "nursery rhymes kids songs animated",
            "moral stories for kids bedtime poem",
            "ChuChu TV Cuckoo TV style kids rhymes",
            "preschool learning rhymes animal songs",
        ),
        "gta6hub": (
            "GTA 6 secrets hidden details shorts",
            "GTA 6 trailer breakdown easter eggs",
            "GTA 6 Leonida map secrets",
            "GTA 6 vs GTA 5 comparison",
        ),
        "mokshavani": (
            "hindi bhajan mantra meaning shorts",
            "vedic shloka chanting meaning",
        ),
        "apexstoic": (
            "stoic philosophy motivation shorts",
            "marcus aurelius stoicism discipline",
        ),
        "chronosenigma": (
            "ancient mysteries lost civilizations documentary",
            "unsolved archaeology discoveries shorts",
        ),
        "empirepulse": (
            "how countries got rich economics documentary",
            "geopolitics mega wealth explained",
        ),
        "astrapulse": (
            "zodiac sign personality astrology shorts",
            "daily horoscope birth chart secrets",
        ),
    }

    _COMPETITOR_CACHE_HOURS = 48

    def __init__(self, settings: Settings, state: StateStore):
        self.settings = settings
        self.state = state
        self.auth = YouTubeAuth(settings)

    def _load_cached(self) -> dict:
        path = self.settings.learning_file
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @classmethod
    def _is_recent(cls, iso_ts: str | None, *, hours: int) -> bool:
        if not iso_ts:
            return False
        try:
            parsed = datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - parsed) < timedelta(hours=hours)
        except Exception:
            return False

    def refresh(self, *, force_analytics: bool = False) -> dict:
        cached = self._load_cached()
        AnalyticsClient(self.settings, self.state).refresh()
        report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "competitors_refreshed_at": cached.get("competitors_refreshed_at") or cached.get("generated_at"),
            "competitors": list(cached.get("competitors") or []) if self._is_recent(cached.get("competitors_refreshed_at") or cached.get("generated_at"), hours=self._COMPETITOR_CACHE_HOURS) else [],
            "own_comments": list(cached.get("own_comments") or []),
            "own_analytics": self._own_analytics_snapshot(),
            "own_winners": self._own_winners_snapshot(),
            "monetization": dict(cached.get("monetization") or {}),
        }
        cache_fresh = bool(report["competitors"])
        cached_competitors = list(cached.get("competitors") or [])
        if not self.settings.youtube_token_file.exists():
            return self._write(report)
        try:
            credentials = self.auth.credentials(interactive=False)
            youtube = build("youtube", "v3", credentials=credentials)
            if not (cache_fresh and cached_competitors):
                cached_ids = [str(c.get("channel_id")) for c in cached_competitors if isinstance(c, dict) and c.get("channel_id")]
                refreshed = self._competitor_snapshot(youtube, known_channel_ids=cached_ids)
                if refreshed:
                    report["competitors"] = refreshed
                    report["competitors_refreshed_at"] = report["generated_at"]
            if force_analytics or not self._is_recent(cached.get("generated_at"), hours=24):
                report["own_comments"] = self._own_comments(youtube)
                report["monetization"] = self._monetization_snapshot(youtube, credentials)
        except (HttpError, RuntimeError, FileNotFoundError):
            pass
        return self._write(report)

    def _competitor_snapshot(self, youtube, *, known_channel_ids: list[str] | None = None) -> list[dict]:
        channel_ids: list[str] = [cid for cid in (known_channel_ids or []) if cid]
        if not channel_ids:
            searches = self.PROFILE_COMPETITOR_SEARCHES.get(
                self.settings.channel_profile, self.SEARCHES
            )
            # Run at most 1 search query per cold cache (100 units instead of 300-500 units).
            for query in list(searches)[:1]:
                try:
                    data = youtube.search().list(
                        part="snippet", q=query, type="channel", maxResults=5, order="relevance"
                    ).execute()
                except HttpError:
                    continue
                for item in data.get("items", []):
                    cid = item.get("snippet", {}).get("channelId") or item.get("id", {}).get("channelId")
                    if cid and cid not in channel_ids:
                        channel_ids.append(cid)

        if not channel_ids:
            return []
        channels = youtube.channels().list(
            part="snippet,statistics,contentDetails", id=",".join(channel_ids[:15]), maxResults=15
        ).execute().get("items", [])

        scored = []
        for channel in channels:
            stats = channel.get("statistics", {})
            subscribers = int(stats.get("subscriberCount") or 0)
            views = int(stats.get("viewCount") or 0)
            videos = int(stats.get("videoCount") or 0)
            scored.append((subscribers, views, videos, channel))
        scored.sort(reverse=True, key=lambda row: (row[0], row[1]))

        output: list[dict] = []
        for subscribers, views, videos, channel in scored[:3]:
            uploads = channel.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
            recent = []
            if uploads:
                try:
                    playlist = youtube.playlistItems().list(
                        part="snippet,contentDetails", playlistId=uploads, maxResults=8
                    ).execute()
                    ids = [
                        item.get("contentDetails", {}).get("videoId")
                        for item in playlist.get("items", [])
                        if item.get("contentDetails", {}).get("videoId")
                    ]
                    if ids:
                        details = youtube.videos().list(
                            part="snippet,statistics,contentDetails", id=",".join(ids)
                        ).execute()
                        for video in details.get("items", []):
                            st = video.get("statistics", {})
                            sn = video.get("snippet", {})
                            recent.append(
                                {
                                    "title": sn.get("title", ""),
                                    "views": int(st.get("viewCount") or 0),
                                    "likes": int(st.get("likeCount") or 0),
                                    "comments": int(st.get("commentCount") or 0),
                                    "published_at": sn.get("publishedAt", ""),
                                    "tags": list(sn.get("tags") or [])[:10],
                                    "description_excerpt": (sn.get("description") or "")[:350],
                                }
                            )
                        recent.sort(key=lambda item: item["views"], reverse=True)
                except HttpError:
                    pass
            output.append(
                {
                    "channel_id": str(channel.get("id") or ""),
                    "channel": channel.get("snippet", {}).get("title", ""),
                    "subscribers": subscribers,
                    "channel_views": views,
                    "video_count": videos,
                    "high_performing_recent_videos": recent[:5],
                }
            )
        return output

    def _own_comments(self, youtube) -> list[dict]:
        comments: list[dict] = []
        for video_id in self.state.video_ids(limit=12):
            try:
                data = youtube.commentThreads().list(
                    part="snippet",
                    videoId=video_id,
                    maxResults=20,
                    order="relevance",
                    textFormat="plainText",
                ).execute()
            except HttpError:
                continue
            for item in data.get("items", []):
                top = item.get("snippet", {}).get("topLevelComment", {}).get("snippet", {})
                text = (top.get("textDisplay") or "").strip()
                if text:
                    comments.append(
                        {
                            "video_id": video_id,
                            "text": text[:600],
                            "likes": int(top.get("likeCount") or 0),
                        }
                    )
        comments.sort(key=lambda item: item["likes"], reverse=True)
        return comments[:40]

    def _monetization_snapshot(self, youtube, credentials) -> dict:
        """Estimate progress toward full ad-revenue YPP thresholds.

        The estimate deliberately separates tracked long-form from tracked Shorts.
        It cannot reproduce YouTube's proprietary qualified-watch calculations, so
        it is used only to decide which growth lever deserves more editorial focus.
        """
        snapshot = {
            "subscribers": 0,
            "subscriber_target": 1000,
            "estimated_long_watch_hours_365d": None,
            "watch_hour_target": 4000,
            "estimated_shorts_views_90d": None,
            "shorts_view_target": 10_000_000,
            "bottleneck": "unknown",
            "note": "Directional estimate; YouTube Studio Earn tab is authoritative.",
        }
        try:
            channels = youtube.channels().list(part="statistics", mine=True, maxResults=1).execute()
            items = channels.get("items", [])
            if items:
                snapshot["subscribers"] = int(items[0].get("statistics", {}).get("subscriberCount") or 0)
        except HttpError:
            pass

        formats: dict[str, str] = {}
        data = self.state.data
        videos = data.get("videos", []) if isinstance(data, dict) else []
        for item in videos:
            if isinstance(item, dict) and item.get("video_id"):
                formats[str(item["video_id"])] = str(item.get("format") or "")
        if not formats:
            return snapshot

        try:
            analytics = build("youtubeAnalytics", "v2", credentials=credentials)
            end = date.today()
            long_report = analytics.reports().query(
                ids="channel==MINE",
                startDate=(end - timedelta(days=365)).isoformat(),
                endDate=end.isoformat(),
                metrics="estimatedMinutesWatched",
                dimensions="video",
                sort="-estimatedMinutesWatched",
                maxResults=200,
            ).execute()
            headers = [item["name"] for item in long_report.get("columnHeaders", [])]
            minutes = 0.0
            for row in long_report.get("rows", []) or []:
                values = dict(zip(headers, row, strict=False))
                video_id = str(values.get("video") or "")
                if formats.get(video_id) == "long":
                    minutes += float(values.get("estimatedMinutesWatched") or 0)
            snapshot["estimated_long_watch_hours_365d"] = round(minutes / 60.0, 2)

            short_report = analytics.reports().query(
                ids="channel==MINE",
                startDate=(end - timedelta(days=90)).isoformat(),
                endDate=end.isoformat(),
                metrics="views",
                dimensions="video",
                sort="-views",
                maxResults=200,
            ).execute()
            headers = [item["name"] for item in short_report.get("columnHeaders", [])]
            short_views = 0.0
            for row in short_report.get("rows", []) or []:
                values = dict(zip(headers, row, strict=False))
                video_id = str(values.get("video") or "")
                if formats.get(video_id) == "short":
                    short_views += float(values.get("views") or 0)
            snapshot["estimated_shorts_views_90d"] = round(short_views, 0)
        except HttpError:
            pass

        if snapshot["estimated_long_watch_hours_365d"] is not None and snapshot["estimated_shorts_views_90d"] is not None:
            self._set_bottleneck(snapshot)
        return snapshot

    @staticmethod
    def _set_bottleneck(snapshot: dict) -> None:
        sub_progress = min(1.0, float(snapshot.get("subscribers", 0)) / 1000.0)
        watch_progress = min(1.0, float(snapshot.get("estimated_long_watch_hours_365d", 0)) / 4000.0)
        shorts_progress = min(1.0, float(snapshot.get("estimated_shorts_views_90d", 0)) / 10_000_000.0)
        # Long-form watch hours are the preferred monetization path; Shorts remain
        # the subscriber/reach engine unless Shorts are already outperforming it.
        if sub_progress < min(watch_progress, shorts_progress):
            snapshot["bottleneck"] = "subscribers"
        elif watch_progress <= shorts_progress:
            snapshot["bottleneck"] = "long_form_watch_hours"
        else:
            snapshot["bottleneck"] = "shorts_reach"

    def _own_analytics_snapshot(self) -> list[dict]:
        data = self.state.data
        runs = data.get("videos", []) if isinstance(data, dict) else []
        rows = []
        for run in runs[-30:]:
            if not isinstance(run, dict):
                continue
            metrics = run.get("analytics") or {}
            if metrics:
                rows.append(
                    {
                        "title": run.get("title", ""),
                        "format": run.get("format", ""),
                        "metrics": metrics,
                    }
                )
        return rows[-20:]

    def _own_winners_snapshot(self) -> list[dict]:
        return [
            {
                "title": item.get("title", ""),
                "format": item.get("format", "unknown"),
                "metrics": item.get("analytics") or {},
            }
            for item in self.state.top_performers(limit=5)
        ]

    def _write(self, report: dict) -> dict:
        path = self.settings.learning_file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return report


def learning_context(settings: Settings, max_chars: int = 9000) -> str:
    path: Path = settings.learning_file
    if not path.exists():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return ""

    lines = ["DAILY CHANNEL LEARNING — use patterns only; never copy wording, footage, audio or creator identity."]
    if settings.channel_profile == "wondertales":
        lines.append(
            "Editorial reference rule (WonderTales Kids): study top kids rhyme/story channels for catchy titles, "
            "bouncy singing cadence, playful sound words, and colorful animal themes — then write 100% original "
            "rhyming verses or bedtime tales. Never include adult history or Wikipedia trivia."
        )
    elif settings.channel_profile == "gta6hub":
        lines.append(
            "Editorial reference rule (GTA6Hub): study top viral GTA 6 channels for curiosity-gap hooks, "
            "title phrasing, and pacing — then deliver original, high-energy commentary over official/original footage."
        )
    else:
        lines.append(
            "Growth & retention rules: open each Short with a 0-2s Zeigarnik open loop (speak main keyword early), "
            "re-hook every 3-5s, hold the payoff until the final 4-6s, and end with a tight value-earned "
            "comment/subscribe trigger that loops cleanly into the opening line. For long-form, skip preambles, "
            "chain open loops every 45-60s with simple analogies, earn ONE subscribe CTA after 60s+ of value, "
            "and never stretch a tight video with filler."
        )
    monetization = data.get("monetization") or {}
    if monetization:
        lines.append(
            "YPP growth estimate: "
            f"subs={monetization.get('subscribers', 0)}/1000; "
            f"long_watch_hours≈{monetization.get('estimated_long_watch_hours_365d') if monetization.get('estimated_long_watch_hours_365d') is not None else 'unknown'}/4000; "
            f"shorts_views_90d≈{monetization.get('estimated_shorts_views_90d') if monetization.get('estimated_shorts_views_90d') is not None else 'unknown'}/10000000; "
            f"current bottleneck={monetization.get('bottleneck', 'unknown')}."
        )
        lines.append(
            "Optimization rule: Shorts should maximize qualified discovery and subscriber conversion; "
            "long-form should maximize satisfied watch time, session depth and return viewing. Never add filler or spam uploads."
        )
    for item in data.get("competitors", [])[:3]:
        lines.append(
            f"Channel: {item.get('channel')} | subs={item.get('subscribers', 0)} | views={item.get('channel_views', 0)}"
        )
        for video in item.get("high_performing_recent_videos", [])[:4]:
            tag_preview = ", ".join(video.get("tags", [])[:5])
            suffix = f" [tags: {tag_preview}]" if tag_preview else ""
            lines.append(f"- {video.get('views', 0)} views: {video.get('title', '')}{suffix}")
    analytics = data.get("own_analytics", [])[-20:]
    eligible = [
        item for item in analytics
        if float((item.get("metrics") or {}).get("views", 0) or 0) >= 20
    ]
    if eligible:
        retention_winner = max(
            eligible,
            key=lambda item: (
                min(
                    100,
                    float((item.get("metrics") or {}).get("averageViewPercentage", 0) or 0),
                )
                * min(1, float((item.get("metrics") or {}).get("views", 0) or 0) / 100),
                float((item.get("metrics") or {}).get("views", 0) or 0),
            ),
        )
        retention_metrics = retention_winner.get("metrics") or {}
        lines.append(
            "Own retention baseline: "
            f"{retention_winner.get('title', '')} at "
            f"{float(retention_metrics.get('averageViewPercentage', 0) or 0):.1f}% average viewed. "
            "Preserve its specificity and pace, but create a new structure and wording."
        )

        conversion_candidates = [
            item for item in eligible
            if float((item.get("metrics") or {}).get("views", 0) or 0) >= 75
        ] or eligible
        conversion_winner = max(
            conversion_candidates,
            key=lambda item: (
                100 * float((item.get("metrics") or {}).get("subscribersGained", 0) or 0)
                / max(1, float((item.get("metrics") or {}).get("views", 0) or 0))
            ),
        )
        conversion_metrics = conversion_winner.get("metrics") or {}
        conversion_rate = (
            100 * float(conversion_metrics.get("subscribersGained", 0) or 0)
            / max(1, float(conversion_metrics.get("views", 0) or 0))
        )
        if conversion_rate > 0:
            lines.append(
                "Own subscriber-conversion baseline: "
                f"{conversion_winner.get('title', '')} at {conversion_rate:.2f} subscribers per 100 views. "
                "Reuse the pattern of a concrete pain point, useful mechanism and honest catch; never reuse its wording."
            )

        long_rows = [item for item in eligible if item.get("format") == "long"]
        if long_rows:
            weighted_views = sum(float((item.get("metrics") or {}).get("views", 0) or 0) for item in long_rows)
            weighted_retention = sum(
                float((item.get("metrics") or {}).get("views", 0) or 0)
                * float((item.get("metrics") or {}).get("averageViewPercentage", 0) or 0)
                for item in long_rows
            ) / max(1, weighted_views)
            if weighted_retention < 30:
                lines.append(
                    f"Long-form intervention: tracked weighted retention is only {weighted_retention:.1f}%. "
                    "Lead with the visible result, deliver proof/demo inside 30 seconds, cut history/setup preambles, "
                    "and introduce a fresh proof, example, comparison, limitation or decision every 30-45 seconds."
                )

    try:
        from autopilot.state import StateStore

        streak = StateStore(settings.state_file).active_winner_streak()
        if streak:
            lines.append(
                f"ACTIVE WINNER STREAK (next 5 Shorts 2x more likely to hit): "
                f"Recent breakout '{streak['title']}' (median={streak['median_views']}). "
                f"Keep the SAME 1-second format and hook energy with a fresh twist on keywords: {', '.join(streak['tokens'][:5])}."
            )
    except Exception:
        pass

    winners = data.get("own_winners", [])[:5]
    if winners:
        lines.append(
            "OUTLIER WINNERS TO REPEAT (double down on these winning formats/topics with fresh angles & twists; never copy wording):"
        )
        for item in winners:
            lines.append(f"- {item.get('title', '')} ({item.get('format', 'unknown')}): {json.dumps(item.get('metrics', {}), ensure_ascii=False)}")
    sequels = data.get("sequel_topics", [])[:3]
    if sequels:
        lines.append("Recommended high-converting sequel angles: " + " | ".join(sequels))
    recent_analytics = analytics[-10:]
    if recent_analytics:
        lines.append(f"{settings.channel_display_name} recent performance:")
        for item in recent_analytics:
            lines.append(f"- {item.get('title', '')}: {json.dumps(item.get('metrics', {}), ensure_ascii=False)}")
    comments = data.get("own_comments", [])[:15]
    if comments:
        lines.append("Viewer feedback themes from our comments:")
        for item in comments:
            lines.append(f"- {item.get('text', '')}")
    else:
        lines.append("No usable viewer-comment text is available yet; do not invent comment-derived preferences.")
    return "\n".join(lines)[:max_chars]
