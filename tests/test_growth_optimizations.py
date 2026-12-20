from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from autopilot.config import Settings
from autopilot.discovery import TopicDiscovery
from autopilot.models import ResearchPack, ResearchSource, SceneBeat, VideoPlan
from autopilot.pipeline import AutopilotPipeline
from autopilot.quality import QualityGate
from autopilot.state import StateStore
from autopilot.youtube import YouTubeUploader, compute_next_publish_at


def test_compute_next_publish_at_schedules_ahead_in_peak_slots() -> None:
    now = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
    india_ts = compute_next_publish_at("mokshavani", now_utc=now)
    global_ts = compute_next_publish_at("curioaxiom", now_utc=now)

    india_dt = datetime.fromisoformat(india_ts.replace("Z", "+00:00"))
    global_dt = datetime.fromisoformat(global_ts.replace("Z", "+00:00"))

    assert india_dt >= now + timedelta(minutes=90)
    assert global_dt >= now + timedelta(minutes=90)
    assert (india_dt.hour, india_dt.minute) in {(2, 30), (7, 30), (12, 30), (15, 0)}
    assert (global_dt.hour, global_dt.minute) in {(2, 30), (13, 30), (17, 30), (22, 0)}


def test_youtube_uploader_schedules_public_uploads_with_publish_at(tmp_path: Path) -> None:
    video = tmp_path / "tight-short.mp4"
    video.write_bytes(b"mp4-data")
    plan = VideoPlan(
        topic="Test Topic",
        angle="Angle",
        format="short",
        hook="Hook",
        script="Word " * 80,
        title="Test Keyword: Shocking Twist",
        description="Desc",
        tags=["tag1"],
        thumbnail_brief="Brief",
        thumbnail_text="TEXT",
        visual_queries=["query"],
    )
    service = MagicMock()
    req = service.videos.return_value.insert.return_value
    req.next_chunk.return_value = (None, {"id": "vid123"})

    settings = Settings(
        enable_uploads=True,
        upload_privacy_status="public",
        allow_public_uploads=True,
        publish_peak_scheduling=True,
    )
    uploader = YouTubeUploader(settings)
    with patch("autopilot.youtube.build", return_value=service), patch.object(
        uploader.auth, "credentials", return_value=MagicMock()
    ):
        vid = uploader.upload(video, plan)

    assert vid == "vid123"
    body = service.videos.return_value.insert.call_args.kwargs["body"]
    assert body["status"]["privacyStatus"] == "private"
    assert "publishAt" in body["status"]
    assert body["snippet"]["defaultLanguage"] == "en"
    assert body["snippet"]["defaultAudioLanguage"] == "en"


def test_pipeline_seo_slug_chapters_and_watch_next(tmp_path: Path) -> None:
    state_file = tmp_path / "history.json"
    state = StateStore(state_file)
    state.data["videos"] = [
        {
            "video_id": "win1",
            "title": "Why Heat Shields Burn",
            "format": "short",
            "analytics": {"views": 1200, "averageViewPercentage": 82.0, "likes": 20, "comments": 4, "shares": 2},
        },
        {
            "video_id": "rec2",
            "title": "How Brakes Glow Red",
            "format": "short",
            "analytics": {},
        },
    ]
    state.save()

    pipeline = AutopilotPipeline(Settings(state_file=state_file, artifacts_dir=tmp_path))
    assert pipeline._slugify_filename("GTA 6 Physics: What Nobody Noticed!") == "gta-6-physics-what-nobody-noticed"

    watch_next = pipeline._build_watch_next_section(limit=2)
    assert "https://youtube.com/watch?v=win1" in watch_next
    assert "https://youtube.com/watch?v=rec2" in watch_next

    scenes = [
        SceneBeat(
            narration="Word " * 30,
            visual_query=f"specific scene visual {i}",
            purpose="core",
            visual_mode="motion",
            on_screen_text=f"Chapter {i}",
        )
        for i in range(12)
    ]
    plan = VideoPlan(
        topic="Test",
        angle="A",
        format="long",
        hook="H",
        script=" ".join(s.narration for s in scenes),
        title="Test Title",
        description="D",
        tags=[],
        thumbnail_brief="B",
        thumbnail_text="T",
        visual_queries=[s.visual_query for s in scenes],
        scenes=scenes,
    )
    chapters = pipeline._build_chapters_section(plan, duration=360.0)
    assert chapters.startswith("Chapters:\n00:00 Chapter 0")
    assert len(chapters.splitlines()) >= 4


def test_quality_gate_allows_tight_high_retention_scripts(tmp_path: Path) -> None:
    settings = Settings(channel_profile="bytevexa", state_file=tmp_path / "h.json", min_research_sources=1)
    gate = QualityGate(settings, StateStore(settings.state_file))
    scenes = [
        SceneBeat(
            narration="Specific mechanism explanation words " * 2 + f"extra context beat{i}",
            visual_query=f"concrete visual beat number {i}",
            purpose="demo" if i == 1 else ("takeaway" if i == 7 else "evidence"),
            visual_mode="motion",
            on_screen_text=f"BEAT {i}",
        )
        for i in range(8)
    ]
    plan = VideoPlan(
        topic="Unique Tech Workflow",
        angle="Angle",
        format="short",
        hook="Why this workflow saves hours?",
        script=" ".join(s.narration for s in scenes),
        title="Tech Workflow: Save Hours Fast",
        description="Desc",
        tags=["tech"],
        thumbnail_brief="Brief",
        thumbnail_text="SAVE HOURS",
        visual_queries=[s.visual_query for s in scenes],
        scenes=scenes,
    )
    research = ResearchPack(
        topic="Unique Tech Workflow",
        sources=[ResearchSource(title="Docs", url="https://example.org", snippet="Evidence " * 20)],
        research_notes="Evidence " * 20,
    )
    report = gate.evaluate(plan, research, strict=True)
    assert not any("word count" in err.lower() for err in report.errors)


def test_discovery_queries_surface_winner_topics(tmp_path: Path) -> None:
    state_file = tmp_path / "history.json"
    state = StateStore(state_file)
    state.data["videos"] = [
        {
            "video_id": "v1",
            "title": "Jerusalem Impossible Tunnel Mystery",
            "format": "short",
            "analytics": {"views": 1200, "averageViewPercentage": 93.0, "likes": 22, "comments": 3, "shares": 1},
        }
    ]
    state.save()
    settings = Settings(channel_profile="chronosenigma", state_file=state_file)
    queries = TopicDiscovery(settings, state)._queries()
    assert any("Jerusalem Impossible Tunnel" in q for q in queries)


def test_force_ssl_compat_and_captions_comments_branding(tmp_path: Path) -> None:
    import json
    from autopilot.youtube import BASE_YOUTUBE_SCOPES, FORCE_SSL_SCOPE, YOUTUBE_SCOPES

    base_token = tmp_path / "base_token.json"
    base_token.write_text(
        json.dumps(
            {
                "token": "abc",
                "refresh_token": "ref",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "cid",
                "client_secret": "csec",
                "scopes": BASE_YOUTUBE_SCOPES,
            }
        ),
        encoding="utf-8",
    )
    base_settings = Settings(youtube_token_file=base_token)
    uploader_base = YouTubeUploader(base_settings)
    assert uploader_base.auth.has_force_ssl() is False

    full_token = tmp_path / "full_token.json"
    full_token.write_text(
        json.dumps(
            {
                "token": "abc",
                "refresh_token": "ref",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "cid",
                "client_secret": "csec",
                "scopes": YOUTUBE_SCOPES,
            }
        ),
        encoding="utf-8",
    )
    full_settings = Settings(
        youtube_token_file=full_token,
        enable_uploads=True,
        upload_privacy_status="public",
        allow_public_uploads=True,
        upload_captions_for_shorts=True,
    )
    uploader_full = YouTubeUploader(full_settings)
    assert FORCE_SSL_SCOPE in YOUTUBE_SCOPES
    assert uploader_full.auth.has_force_ssl() is True

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"mp4")
    srt = tmp_path / "captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello world\n", encoding="utf-8")
    plan = VideoPlan(
        topic="Topic",
        angle="Angle",
        format="short",
        hook="Hook",
        script="Word " * 75,
        title="Title",
        description="Desc",
        tags=["tag"],
        thumbnail_brief="Brief",
        thumbnail_text="TEXT",
        visual_queries=["q"],
    )

    service = MagicMock()
    service.videos.return_value.insert.return_value.next_chunk.return_value = (None, {"id": "vid999"})
    service.channels.return_value.list.return_value.execute.return_value = {
        "items": [{"id": "ch1", "brandingSettings": {"channel": {}}}]
    }
    with patch("autopilot.youtube.build", return_value=service), patch.object(
        uploader_full.auth, "credentials", return_value=MagicMock()
    ):
        vid = uploader_full.upload(video, plan, captions_path=srt, first_comment="What do you think?")
        assert vid == "vid999"
        service.captions.return_value.insert.assert_called_once()
        service.commentThreads.return_value.insert.assert_called_once()

        res = uploader_full.apply_channel_branding(
            keywords=["AI tools", "Tech"],
            description="Channel desc",
            country="US",
            trailer_video_id="vid999",
        )
        assert res["country"] == "US"
        service.channels.return_value.update.assert_called_once()

        wm_png = tmp_path / "wm.png"
        wm_png.write_bytes(b"png")
        assert uploader_full.upload_subscribe_watermark(wm_png) is True
        wm_kwargs = service.watermarks.return_value.set.call_args.kwargs
        assert "body" in wm_kwargs and "invideoBranding" not in wm_kwargs


def test_daily_learning_loop_uses_48h_cache_without_search_quota(tmp_path: Path) -> None:
    import json
    from autopilot.learning import DailyLearningLoop

    token = tmp_path / "tok.json"
    token.write_text('{"token":"a","refresh_token":"r"}', encoding="utf-8")
    learn_file = tmp_path / "learning.json"
    learn_file.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "competitors_refreshed_at": datetime.now(timezone.utc).isoformat(),
                "competitors": [{"channel_id": "UC123", "channel": "TopRef", "high_performing_recent_videos": []}],
                "own_comments": [],
                "monetization": {"subscribers": 10},
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        channel_profile="gta6hub",
        learning_file=learn_file,
        state_file=tmp_path / "hist.json",
        youtube_token_file=token,
    )
    loop = DailyLearningLoop(settings, StateStore(settings.state_file))
    yt_mock = MagicMock()
    with patch("autopilot.learning.build", return_value=yt_mock), patch.object(
        loop.auth, "credentials", return_value=MagicMock()
    ), patch("autopilot.learning.AnalyticsClient.refresh"):
        report = loop.refresh()
    assert len(report["competitors"]) == 1
    yt_mock.search.return_value.list.assert_not_called()


def test_gta_clipper_uses_clipflow_and_slugged_upload(tmp_path: Path, monkeypatch) -> None:
    from autopilot.gta_clipper import GTACreatorClipper

    monkeypatch.chdir(tmp_path)
    src_mp4 = tmp_path / "source.mp4"
    src_mp4.write_bytes(b"source-video-bytes" * 2000)
    rendered_mp4 = tmp_path / "clipped.mp4"
    rendered_mp4.write_bytes(b"rendered-clip-bytes" * 2000)

    clipper = GTACreatorClipper()
    clipper.clipflow = MagicMock()
    clipper.clipflow.is_available.return_value = True
    clipper.clipflow.clip_video.return_value = {
        "outputs": [{"filePath": str(rendered_mp4), "title": "Techno Gamerz Insane GTA Clutch", "transcript": "Watch this clutch!"}]
    }

    with patch.object(clipper, "_download_peak_section", return_value=None), patch.object(
        clipper._io_helper, "_download_to_cache", return_value=src_mp4
    ), patch(
        "autopilot.gta_clipper._fetch_heatmap_peaks", return_value=[(12.0, 40.0)]
    ), patch.object(clipper, "_extract_peak_window", return_value=(src_mp4, 0)), patch(
        "autopilot.gta_clipper.NextToppersTrioPipeline._probe_duration_sec", return_value=45.0
    ):
        out = clipper.run_batch(count=1, creator="techno", video_url_override="https://www.youtube.com/watch?v=oGzY5wIbEvA", upload=False)

    assert len(out) == 1
    assert out[0]["engine"] == "clipforge"
    assert Path(out[0]["file_path"]).name.endswith(".mp4")
    assert "techno-gamerz-insane-gta-clutch" in Path(out[0]["file_path"]).name
    clipper.clipflow.clip_video.assert_called_once()


def test_organic_growth_bot_syncs_monetization_and_writes_sequels(tmp_path: Path) -> None:
    from autopilot.growth_bot import OrganicGrowthBot

    state_file = tmp_path / "hist.json"
    learn_file = tmp_path / "learn.json"
    state = StateStore(state_file)
    state.data["videos"] = [
        {
            "video_id": "win1",
            "title": "The Boiling Ice Paradox",
            "format": "short",
            "created_at": "2026-12-01T10:00:00+00:00",
            "analytics": {"views": 1180, "averageViewPercentage": 84.0, "likes": 30, "comments": 5, "shares": 2},
        },
        {
            "video_id": "long1",
            "title": "Deep Physics Paradoxes",
            "format": "long",
            "created_at": "2026-12-01T10:00:00+00:00",
            "analytics": {"views": 250, "averageViewPercentage": 45.0},
        },
    ]
    state.save()

    settings = Settings(
        channel_profile="curioaxiom",
        state_file=state_file,
        learning_file=learn_file,
        youtube_token_file=tmp_path / "missing_token.json",
    )
    with patch("autopilot.growth_bot.DailyLearningLoop.refresh", return_value={"monetization": {"subscribers": 20, "estimated_long_watch_hours_365d": 12.5, "estimated_shorts_views_90d": 19000}}):
        summary = OrganicGrowthBot(settings).analyze_and_boost(optimize_stalled=False)

    assert summary["top_winner_views"] == 1180
    assert summary["est_long_watch_hours_365d"] == 12.5
    assert summary["sequel_topics"]
    assert learn_file.exists()


def test_vidiq_anti_repetition_hooks_render_hook_overlay_and_tight_quality(tmp_path: Path) -> None:
    from autopilot.providers.llm import ScriptPlanner
    from autopilot.render import FFmpegRenderer

    planner = ScriptPlanner(Settings(channel_profile="curioaxiom"))
    archetypes = {
        planner._short_archetype(t)[0]
        for t in (
            "Why Ice Floats on Water",
            "How F1 Brakes Glow Red",
            "Submarine Sonar Mechanics",
            "Airplane Window Tiny Hole",
            "Boiling Water Freezing Paradox",
            "Spacecraft Heat Shield Reentry",
            "Black Hole Time Dilation",
        )
    }
    assert len(archetypes) >= 3

    renderer = FFmpegRenderer()
    hook_filter = renderer._hook_overlay("STOP BELIEVING THIS", timed_seconds=3.0)
    assert "between(t,0,3.00)" in hook_filter
    assert "STOP BELIEVING THIS" in hook_filter
    cap_filter = renderer._caption_filter(tmp_path / "c.srt", vertical=True, channel_profile="bytevexa")
    assert "MarginV=580" in cap_filter and "FontSize=70" in cap_filter

    gate = QualityGate(Settings(channel_profile="bytevexa", state_file=tmp_path / "h.json", min_research_sources=1), StateStore(tmp_path / "h.json"))
    scenes = [
        SceneBeat(
            narration="Specific concise mechanism words explain how this works beat number " + str(i),
            visual_query=f"concrete robotic laboratory beat {i}",
            purpose="core",
            visual_mode="motion",
            on_screen_text=f"BEAT {i}",
        )
        for i in range(8)
    ]
    tight_plan = VideoPlan(
        topic="Tight Retention Mechanism",
        angle="Angle",
        format="short",
        hook="Stop doing this.",
        script=" ".join(s.narration for s in scenes),
        title="Mechanism: Avoid This Mistake",
        description="Desc",
        tags=["tech"],
        thumbnail_brief="Brief",
        thumbnail_text="STOP THIS",
        visual_queries=[s.visual_query for s in scenes],
        scenes=scenes,
    )
    research = ResearchPack(
        topic="Tight Retention Mechanism",
        sources=[ResearchSource(title="Docs", url="https://example.org", snippet="Evidence " * 15)],
        research_notes="Evidence " * 15,
    )
    report = gate.evaluate(tight_plan, research, strict=True)
    assert not any("word count" in err.lower() for err in report.errors)
