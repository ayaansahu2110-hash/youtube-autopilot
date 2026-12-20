import json
from pathlib import Path
import shutil
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import typer
from apscheduler.schedulers.blocking import BlockingScheduler
from rich.console import Console
from rich.table import Table

from autopilot.analytics import AnalyticsClient
from autopilot.config import Settings
from autopilot.learning import DailyLearningLoop
from autopilot.pipeline import AutopilotPipeline
from autopilot.state import StateStore
from autopilot.youtube import YouTubeAuth
from autopilot.youtube import YouTubeUploader

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

app = typer.Typer(no_args_is_help=True, help="YouTube Autopilot control CLI")
console = Console()


def load_settings() -> Settings:
    return Settings()


def _longform_due(
    settings: Settings,
    state: StateStore | None = None,
    local_today: date | None = None,
) -> bool:
    if not settings.longform_enabled:
        return False
    local_today = local_today or datetime.now(ZoneInfo(settings.schedule_timezone)).date()
    if state is not None:
        latest_long = state.latest_upload_date(
            timezone_name=settings.schedule_timezone,
            video_format="long",
        )
        if latest_long is not None:
            return (local_today - latest_long).days >= max(1, settings.longform_every_days)
    anchor = date.fromisoformat(settings.longform_anchor_date)
    interval = max(1, settings.longform_every_days)
    return (local_today - anchor).days >= 0 and (local_today - anchor).days % interval == 0


ALL_CHANNELS = [
    ("bytevexa", "ByteVexa", "UC09G9D1CBuQBBWa7ZY8fRnQ", Path("secrets/youtube_token.json")),
    ("curioaxiom", "CurioAxiom", "UCpddoAgL5DCidscCMx4WMHQ", Path("secrets/youtube_token_curioaxiom.json")),
    ("wondertales", "WonderTales Kids", "UCgpwDJEsds9CfjR9JJXqI6Q", Path("secrets/youtube_token_wondertales.json")),
    ("mokshavani", "MokshaVani", "UCfLZBTZFO2SfgJJ-iGrlBBA", Path("secrets/youtube_token_mokshavani.json")),
    ("apexstoic", "ApexStoic", "UChPKS0EQQJPnMReTR-2pcvw", Path("secrets/youtube_token_apexstoic.json")),
    ("chronosenigma", "ChronosEnigma", "UCkskXfpnzm8lQnZGHOVMfQQ", Path("secrets/youtube_token_chronosenigma.json")),
    ("empirepulse", "EmpirePulse", "UC6rE9fs_Os6NSXdTN1oBNdw", Path("secrets/youtube_token_empirepulse.json")),
    ("astrapulse", "AstraPulse", "UC9-C8N7q2m8nax0kYWFy9og", Path("secrets/youtube_token_astrapulse.json")),
    ("gta6hub", "GTA6Hub", "UCVo9n-Yun9--4rw3C-ZWoLQ", Path("secrets/youtube_token_gta6hub.json")),
    ("nexttoppers", "NextToppers Roast", "UCrqB8xuwv8CCrS3n_WHIe7Q", Path("secrets/youtube_token_nexttoppers.json")),
]


def _settings_for_format(settings: Settings, video_format: str) -> Settings:
    if video_format == "short" and settings.shorts_public:
        return settings.model_copy(
            update={"upload_privacy_status": "public", "allow_public_uploads": True}
        )
    return settings


@app.command()
def doctor() -> None:
    """Check local prerequisites without exposing secrets."""
    settings = load_settings()
    table = Table(title="YouTube Autopilot Doctor")
    table.add_column("Check")
    table.add_column("Status")
    table.add_row("Channel profile", settings.channel_profile)
    table.add_row("Channel name", settings.channel_display_name)
    table.add_row("Isolation lock", settings.expected_youtube_channel_id or "not configured")
    table.add_row("FFmpeg", "OK" if shutil.which(settings.ffmpeg_binary) else "MISSING")
    table.add_row("FFprobe", "OK" if shutil.which(settings.ffprobe_binary) else "MISSING")
    table.add_row("Gemini API", "configured" if settings.gemini_api_key else "not configured")
    table.add_row("OpenAI API", "configured" if settings.openai_api_key else "optional")
    table.add_row(
        "AI scripting",
        f"configured ({settings.llm_provider_name})" if settings.llm_configured else "fallback only",
    )
    table.add_row("Pexels API", "configured" if settings.pexels_api_key else "optional; fallback visuals")
    table.add_row("YouTube OAuth client", "configured" if settings.youtube_client_secrets_file.exists() else "not configured")
    table.add_row("YouTube token", "configured" if settings.youtube_token_file.exists() else "not authorized")
    table.add_row("Uploads", "ENABLED" if settings.enable_uploads else "disabled (safe default)")
    table.add_row("Upload privacy", settings.upload_privacy_status)
    table.add_row("Shorts per day", str(settings.shorts_per_day))
    table.add_row("Long-form cadence", f"every {settings.longform_every_days} days")
    console.print(table)


@app.command("auth-youtube")
def auth_youtube() -> None:
    """Run the one-time browser OAuth flow for upload + analytics access (ByteVexa)."""
    settings = load_settings()
    token = YouTubeAuth(settings).authorize()
    console.print(f"[bold green]YouTube authorized.[/bold green] Token saved to {token}")


@app.command("auth-curioaxiom")
def auth_curioaxiom() -> None:
    """Run browser OAuth flow for CurioAxiom (channel ID: UCpddoAgL5DCidscCMx4WMHQ)."""
    settings = Settings(
        channel_profile="curioaxiom",
        channel_display_name="CurioAxiom",
        expected_youtube_channel_id="UCpddoAgL5DCidscCMx4WMHQ",
        youtube_token_file=Path("secrets/youtube_token_curioaxiom.json"),
    )
    token = YouTubeAuth(settings).authorize()
    console.print(f"[bold green]CurioAxiom authorized.[/bold green] Token saved to {token}")


@app.command("auth-channel")
def auth_channel(
    profile: str = typer.Option(
        ..., "--profile", "-p",
        help="Channel profile: bytevexa, curioaxiom, wondertales, mokshavani, apexstoic, chronosenigma, empirepulse, astrapulse"
    ),
) -> None:
    """Run browser OAuth flow to link and authorize any of the 8 YouTube channels."""
    from autopilot.config import CHANNEL_PROFILES, PROFILE_CONFIGS
    norm_profile = profile.strip().lower()
    if norm_profile not in CHANNEL_PROFILES:
        raise typer.BadParameter(f"Unknown profile: {profile}. Valid options: {', '.join(CHANNEL_PROFILES)}")
    cfg = PROFILE_CONFIGS[norm_profile]
    settings = Settings(
        channel_profile=norm_profile,
        channel_display_name=cfg["display_name"],
        youtube_token_file=Path(cfg["token_file"]),
    )
    token = YouTubeAuth(settings).authorize()
    console.print(f"[bold green]{cfg['display_name']} ({norm_profile}) authorized.[/bold green] Token saved to {token}")


@app.command("verify-youtube")
def verify_youtube() -> None:
    """Verify the OAuth token belongs to the configured isolated channel."""
    settings = load_settings()
    uploader = YouTubeUploader(settings)
    uploader.verify_channel()
    console.print(
        f"[bold green]Channel verified:[/bold green] {settings.channel_display_name} "
        f"({settings.expected_youtube_channel_id or 'identity lock not configured'})"
    )


@app.command("verify-all")
def verify_all() -> None:
    """Verify OAuth tokens and live authorization for all 8 channels."""
    for profile, display_name, expected_id, token_path in ALL_CHANNELS:
        s = Settings(
            channel_profile=profile,
            channel_display_name=display_name,
            expected_youtube_channel_id=expected_id,
            youtube_token_file=token_path,
        )
        if not token_path.exists():
            console.print(f"[yellow]○ {display_name}[/yellow] ({profile}): Token not created yet. Run: python -m autopilot.cli auth-channel --profile {profile}")
            continue
        try:
            uploader = YouTubeUploader(s)
            uploader.recent_uploads(limit=1)
            console.print(f"[bold green]✓ {display_name}[/bold green] ({profile}): Authorized and live on YouTube.")
        except Exception as exc:
            console.print(f"[bold red]✗ {display_name}[/bold red] ({profile}) verification notice: {exc}")


@app.command("reauth-all")
def reauth_all(
    force: bool = typer.Option(False, "--force", help="Re-authorize even channels that already have youtube.force-ssl"),
    profile: str | None = typer.Option(None, "--profile", "-p", help="Optional single channel profile to re-authorize"),
) -> None:
    """Re-authorize channels with youtube.force-ssl scope (keeps upload + analytics + management)."""
    from autopilot.config import PROFILE_CONFIGS

    requested = {p.strip().lower() for p in profile.split(",") if p.strip()} if profile else set()
    targets = [row for row in ALL_CHANNELS if not requested or row[0] in requested]
    if not targets:
        raise typer.BadParameter(f"Unknown profile: {profile}")

    for prof, display_name, expected_id, token_path in targets:
        cfg = PROFILE_CONFIGS.get(prof, {})
        s = Settings(
            channel_profile=prof,
            channel_display_name=display_name,
            expected_youtube_channel_id=expected_id,
            youtube_token_file=token_path,
            channel_niche=cfg.get("niche", ""),
        )
        auth = YouTubeAuth(s)
        if not force and auth.has_force_ssl():
            console.print(f"[green]✓ {display_name}[/green] ({prof}): already has youtube.force-ssl")
            continue
        console.print(f"\n[bold cyan]Authorizing {display_name} ({prof})[/bold cyan] — select channel [bold]{display_name}[/bold] in browser...")
        auth.authorize()
        try:
            YouTubeUploader(s).verify_channel()
            console.print(f"[bold green]✓ {display_name}[/bold green] ({prof}) verified with youtube.force-ssl!")
        except Exception as exc:
            console.print(f"[bold red]✗ {display_name}[/bold red] ({prof}) mismatch/error: {exc}")


def _build_subscribe_watermark_png(output_path: Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (150, 150), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 42, 142, 108), radius=24, fill=(225, 22, 22, 235), outline=(255, 255, 255, 230), width=4)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 22)
    except OSError:
        font = ImageFont.load_default()
    draw.text((20, 62), "SUBSCRIBE", font=font, fill=(255, 255, 255, 255))
    img.save(output_path, format="PNG")
    return output_path


@app.command("growth-boost")
def growth_boost(
    profile: str = typer.Option("all", "--profile", "-p", help="Comma-separated channel profiles or 'all'"),
    optimize_stalled: bool = typer.Option(True, "--optimize-stalled/--audit-only", help="Upgrade SEO & Watch-Next funnels on stalled (<15v, >72h) videos"),
    max_updates: int = typer.Option(3, "--max-updates", help="Max stalled videos to update per channel"),
) -> None:
    """Sync live analytics/retention, map YPP watch-hour progress, and run legal organic Watch-Next SEO boost."""
    from autopilot.growth_bot import OrganicGrowthBot

    targets = ALL_CHANNELS
    if profile.strip().lower() != "all":
        wanted = {x.strip().lower() for x in profile.split(",") if x.strip()}
        targets = [c for c in ALL_CHANNELS if c[0] in wanted]

    summaries: list[dict] = []
    for prof, name, expected_id, token_path in targets:
        s = Settings(
            channel_profile=prof,
            channel_display_name=name,
            expected_youtube_channel_id=expected_id,
            youtube_token_file=token_path,
        )
        res = OrganicGrowthBot(s).analyze_and_boost(
            optimize_stalled=optimize_stalled,
            max_stalled_updates=max_updates,
        )
        summaries.append(res)
        console.print(
            f"[bold green]✓ {name}[/bold green] ({prof}): subs={res['subscribers']} | "
            f"wh_365d={res['est_long_watch_hours_365d']}h | shorts_90d={res['est_shorts_views_90d']} | "
            f"avg_short_ret={res['avg_short_retention_pct']}% | stalled_upgraded={res['stalled_videos_upgraded']}"
        )
    out = Path("artifacts/growth_report.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summaries, indent=2, ensure_ascii=False), encoding="utf-8")


@app.command("optimize-channels")
def optimize_channels(
    profile: str | None = typer.Option(None, "--profile", "-p", help="Optional single channel profile"),
    reoptimize_videos: bool = typer.Option(True, "--reoptimize-videos/--no-reoptimize-videos", help="Update existing video descriptions/tags"),
    video_limit: int = typer.Option(15, "--video-limit", help="Max recent videos to check per channel"),
) -> None:
    """Apply channel keywords, description, country, trailer, playlist, watermark, and video SEO via API."""
    from autopilot.config import PROFILE_CONFIGS

    requested = {p.strip().lower() for p in profile.split(",") if p.strip()} if profile else set()
    targets = [row for row in ALL_CHANNELS if not requested or row[0] in requested]
    if not targets:
        raise typer.BadParameter(f"Unknown profile: {profile}")

    watermark_path = _build_subscribe_watermark_png(Path("assets/subscribe_watermark.png"))

    for prof, display_name, expected_id, token_path in targets:
        if not token_path.exists():
            console.print(f"[yellow]○ {display_name}[/yellow] ({prof}): token missing, skipped")
            continue
        cfg = PROFILE_CONFIGS.get(prof, {})
        s = Settings(
            channel_profile=prof,
            channel_display_name=display_name,
            expected_youtube_channel_id=expected_id,
            youtube_token_file=token_path,
        )
        uploader = YouTubeUploader(s)
        if not uploader.auth.has_force_ssl():
            console.print(f"[yellow]○ {display_name}[/yellow] ({prof}): missing youtube.force-ssl — run `python -m autopilot.cli reauth-all` first")
            continue

        state = StateStore(s.state_file)
        winners = state.top_performers(limit=3)
        recent = list(reversed(state.load().get("videos", [])))
        raw_queries = [q.strip() for q in str(cfg.get("topic_queries") or s.topic_queries).split(",") if q.strip()]
        keywords = list(dict.fromkeys([display_name, *raw_queries[:8]]))
        niche = str(cfg.get("niche") or s.channel_niche)
        ch_desc = (
            f"Welcome to {display_name}! Dedicated to {niche}.\n\n"
            f"New high-retention Shorts and deep-dive breakdowns uploaded daily.\n"
            f"Subscribe and hit the bell so you never miss the next episode!"
        )
        country = "IN" if prof in {"mokshavani", "nexttoppers"} else "US"
        try:
            if not recent:
                recent = uploader.recent_uploads(limit=20)
            trailer_id = str((winners[0] if winners else (recent[0] if recent else {})).get("video_id") or "") or None
            uploader.apply_channel_branding(
                keywords=keywords,
                description=ch_desc,
                country=country,
                trailer_video_id=trailer_id,
            )
            wm_ok = uploader.upload_subscribe_watermark(watermark_path)
            playlist_ids = [
                str(v.get("video_id"))
                for v in (winners + recent)
                if v.get("video_id")
            ]
            pl_id = uploader.ensure_best_playlist(
                title=f"Best of {display_name}",
                description=f"Top videos and Shorts from {display_name}: {niche}",
                video_ids=list(dict.fromkeys(playlist_ids))[:10],
            )
            updated_count = 0
            if reoptimize_videos:
                watch_lines = [
                    f"- {str(v.get('title') or '').strip()}: https://youtube.com/watch?v={v.get('video_id')}"
                    for v in (winners + recent)[:3]
                    if v.get("video_id") and v.get("title")
                ]
                cta = (
                    f"Subscribe to {display_name} for more!"
                    if s.youtube_made_for_kids
                    else f"What did you think? Drop a comment below and subscribe to {display_name}!"
                )
                updated_count = uploader.optimize_existing_videos(
                    watch_next_lines=list(dict.fromkeys(watch_lines))[:3],
                    cta_line=cta,
                    default_tags=keywords[:8],
                    limit=video_limit,
                )
            console.print(
                f"[bold green]✓ {display_name}[/bold green] ({prof}): branding={country}, "
                f"watermark={'ok' if wm_ok else 'skip'}, playlist={pl_id or 'none'}, videos_updated={updated_count}"
            )
        except Exception as exc:
            console.print(f"[bold red]✗ {display_name}[/bold red] ({prof}): {exc}")


@app.command("run")
def run_once(
    topic: str | None = typer.Option(None, help="Optional topic override"),
    video_format: str | None = typer.Option(None, "--format", help="short or long"),
    dry_run: bool = typer.Option(True, "--dry-run/--render", help="Plan only or render media"),
    profile: str | None = typer.Option(None, "--profile", "-p", help="Channel profile to run"),
) -> None:
    settings = Settings(channel_profile=profile.strip().lower()) if profile else load_settings()
    chosen_format = video_format or settings.default_video_format
    production_settings = _settings_for_format(settings, chosen_format)
    result = AutopilotPipeline(production_settings).run(
        topic=topic, dry_run=dry_run, video_format=chosen_format
    )
    _print_result(result, production_settings)
    if result.status == "failed":
        raise typer.Exit(code=1)


@app.command()
def analytics() -> None:
    settings = load_settings()
    state = StateStore(settings.state_file)
    count = AnalyticsClient(settings, state).refresh()
    console.print(f"Updated analytics for {count} tracked video(s).")


@app.command()
def learn() -> None:
    """Refresh competitor patterns plus ByteVexa analytics/comments."""
    settings = load_settings()
    state = StateStore(settings.state_file)
    report = DailyLearningLoop(settings, state).refresh()
    console.print(
        f"Learning refreshed: {len(report.get('competitors', []))} competitor channels, "
        f"{len(report.get('own_comments', []))} comments."
    )


@app.command()
def daily(
    live: bool = typer.Option(False, "--live", help="Render and publish; otherwise run planning only"),
    slot: str = typer.Option("all", "--slot", help="morning, midday, evening, or all"),
) -> None:
    """Run a scheduled production slot for the selected isolated channel profile."""
    settings = load_settings()
    state = StateStore(settings.state_file)
    DailyLearningLoop(settings, state).refresh()
    dry_run = not live
    slot = slot.strip().lower()
    if slot not in {"morning", "midday", "evening", "all"}:
        raise typer.BadParameter("slot must be morning, midday, evening, or all")

    results = []
    slot_errors = []
    local_today = datetime.now(ZoneInfo(settings.schedule_timezone)).date()
    if live:
        # A queued run can check out old history; consult the actual channel first.
        uploader = YouTubeUploader(settings)
        state.sync_recent_uploads(uploader.recent_uploads(limit=50))
    uploaded_shorts = state.upload_count_on_date(
        local_today,
        timezone_name=settings.schedule_timezone,
        video_format="short",
    )
    remaining_shorts = max(0, max(1, settings.shorts_per_day) - uploaded_shorts)
    short_count = remaining_shorts if slot in {"evening", "all"} else min(1, remaining_shorts)
    if short_count == 0:
        console.print(
            f"Daily Shorts target already met ({uploaded_shorts}/{settings.shorts_per_day}); "
            "skipping duplicate publication."
        )
    short_settings = _settings_for_format(settings, "short")
    rejected_topics: list[str] = []
    short_failed = False
    for _ in range(short_count):
        if live:
            # Each pipeline instance records its canonical topic to disk. Reload
            # before syncing so the slot does not overwrite that fresh memory.
            state = StateStore(settings.state_file)
            state.sync_recent_uploads(uploader.recent_uploads(limit=50))
            if state.upload_count_on_date(local_today, timezone_name=settings.schedule_timezone, video_format="short") >= settings.shorts_per_day:
                break
        for attempt in range(3):
            try:
                short_result = AutopilotPipeline(short_settings).run(
                    dry_run=dry_run, video_format="short", excluded_topics=tuple(rejected_topics)
                )
            except Exception as exc:
                slot_errors.append(type(exc).__name__)
                console.print(f"Short production stopped before rendering: {type(exc).__name__}: {exc}")
                break
            results.append(short_result)
            _print_result(short_result, short_settings)
            if short_result.status != "failed":
                break
            rejected_topics.append(short_result.plan.topic)
            if attempt < 2:
                console.print("Rejected draft; trying a distinct researched topic.")
        if slot_errors or short_result.status == "failed":
            short_failed = True
            break

    state = StateStore(settings.state_file)
    uploaded_longs = state.upload_count_on_date(
        local_today,
        timezone_name=settings.schedule_timezone,
        video_format="long",
    )
    long_due = _longform_due(settings, state, local_today)
    should_make_long = (
        slot in {"evening", "all"}
        and long_due
        and uploaded_longs == 0
    )
    if slot in {"evening", "all"} and long_due and uploaded_longs:
        console.print("Today's long-form upload already exists; skipping duplicate publication.")
    # Treat Shorts and long-form as independent quality-controlled slots. A
    # rejected Short must not starve an otherwise-due long video for days.
    long_failed = False
    if should_make_long:
        for attempt in range(3):
            try:
                long_result = AutopilotPipeline(settings).run(
                    dry_run=dry_run, video_format="long", excluded_topics=tuple(rejected_topics)
                )
            except Exception as exc:
                slot_errors.append(type(exc).__name__)
                console.print(f"Long production stopped before rendering: {type(exc).__name__}: {exc}")
                break
            results.append(long_result)
            _print_result(long_result, settings)
            if long_result.status != "failed":
                break
            rejected_topics.append(long_result.plan.topic)
            if attempt < 2:
                console.print("Rejected long draft; trying a distinct researched topic.")
        if not slot_errors and long_result.status == "failed":
            long_failed = True

    if slot_errors or short_failed or long_failed:
        raise typer.Exit(code=1)


@app.command("zodiac-daily")
def zodiac_daily(
    live: bool = typer.Option(False, "--live", help="Render and publish live; otherwise dry-run"),
    signs: str = typer.Option("all", "--signs", "-s", help="Comma-separated signs or 'all'"),
) -> None:
    """Generate daily horoscope Shorts for AstraPulse across zodiac signs."""
    all_signs = [
        "Aries", "Taurus", "Gemini", "Cancer", "Leo", "Virgo",
        "Libra", "Scorpio", "Sagittarius", "Capricorn", "Aquarius", "Pisces"
    ]
    if signs.strip().lower() == "all":
        target_signs = all_signs
    else:
        chosen = [s.strip().capitalize() for s in signs.split(",") if s.strip()]
        target_signs = [s for s in chosen if s in all_signs]

    settings = Settings(channel_profile="astrapulse")
    short_settings = _settings_for_format(settings, "short")
    today_str = datetime.now(ZoneInfo(settings.schedule_timezone)).strftime("%B %d, %Y")

    console.print(f"[bold cyan]Running AstraPulse Zodiac Forecasts for {today_str}[/bold cyan] ({len(target_signs)} signs)")
    for sign in target_signs:
        topic = f"{sign} Horoscope Today {today_str} - Daily Cosmic Forecast & Luck"
        console.print(f"\n[bold yellow]► Generating {sign} Horoscope Short...[/bold yellow]")
        try:
            res = AutopilotPipeline(short_settings).run(
                topic=topic,
                dry_run=not live,
                video_format="short",
            )
            _print_result(res, short_settings)
        except Exception as exc:
            console.print(f"[bold red]Failed for {sign}:[/bold red] {exc}")


@app.command()
def schedule() -> None:
    """Keep a local machine running and execute two daily production slots."""
    settings = load_settings()
    scheduler = BlockingScheduler(timezone=settings.schedule_timezone)

    def morning_job() -> None:
        state = StateStore(settings.state_file)
        DailyLearningLoop(settings, state).refresh()
        AutopilotPipeline(_settings_for_format(settings, "short")).run(
            dry_run=not settings.enable_uploads,
            video_format="short",
        )

    def evening_job() -> None:
        state = StateStore(settings.state_file)
        DailyLearningLoop(settings, state).refresh()
        result = AutopilotPipeline(_settings_for_format(settings, "short")).run(
            dry_run=not settings.enable_uploads,
            video_format="short",
        )
        if result.status != "failed" and _longform_due(settings, state):
            AutopilotPipeline(settings).run(
                dry_run=not settings.enable_uploads,
                video_format="long",
            )

    scheduler.add_job(
        morning_job,
        "cron",
        hour=12,
        minute=0,
        id=f"{settings.channel_profile}-noon-short",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        evening_job,
        "cron",
        hour=18,
        minute=0,
        id=f"{settings.channel_profile}-evening-short-long",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    console.print(f"Scheduler active at 12:00 and 18:00 ({settings.schedule_timezone})")
    scheduler.start()


@app.command("run-all")
def run_all(
    slot: str = typer.Option("all", "--slot", help="morning, evening, or all"),
    live: bool = typer.Option(False, "--live", help="Render and publish; otherwise planning only"),
) -> None:
    """Run production cycle across both ByteVexa and CurioAxiom."""
    slot = slot.strip().lower()
    dry_run = not live
    for profile, display_name, expected_id, token_path in ALL_CHANNELS:
        if profile == "wondertales":
            # Paused to match wondertales.yml (COPPA Made-for-Kids limits reach).
            continue
        if profile == "nexttoppers":
            try:
                from autopilot.next_toppers_clipper import NextToppersTrioPipeline

                console.print(f"\n[bold cyan]=== Running {display_name} [{profile}] ({slot}) ===[/bold cyan]")
                pipe = NextToppersTrioPipeline()
                trio_count = 1 if slot == "morning" else 2
                should_upload = (not dry_run) and token_path.exists()
                trio_results = pipe.run_batch(count=trio_count, style="both", upload=should_upload)
                for idx, r in enumerate(trio_results, start=1):
                    console.print(f"[bold green][{idx}] NextToppers {r.get('style', '')}:[/bold green] {r.get('title', '')}")
                    if r.get("uploaded_url"):
                        console.print(f"  YouTube URL: {r['uploaded_url']}")
                if slot in {"evening", "all"}:
                    pipe.run_long_compilation_if_due(every_days=4, upload=should_upload)
            except Exception as exc:
                console.print(f"[bold red]Error in automated slot for {display_name}: {exc}[/bold red]")
            continue
        try:
            console.print(f"\n[bold cyan]=== Running {display_name} [{profile}] ({slot}) ===[/bold cyan]")
            s = Settings(
                channel_profile=profile,
                channel_display_name=display_name,
                expected_youtube_channel_id=expected_id,
                youtube_token_file=token_path,
            )
            # If live requested but token does not exist yet, produce full video artifacts safely
            effective_dry = dry_run or not token_path.exists()
            if not dry_run and not token_path.exists():
                console.print(f"[yellow]Notice: {display_name} YouTube token not linked yet; rendering full video to artifacts for review.[/yellow]")

            state = StateStore(s.state_file)
            try:
                DailyLearningLoop(s, state).refresh()
            except Exception:
                pass

            short_count = max(1, s.shorts_per_day) if slot == "all" else 1
            short_settings = _settings_for_format(s, "short")
            for _ in range(short_count):
                short_res = AutopilotPipeline(short_settings).run(dry_run=effective_dry, video_format="short")
                _print_result(short_res, short_settings)

            if slot in {"evening", "all"} and _longform_due(s):
                console.print(f"[cyan]Alternate-day long-form due for {display_name}...[/cyan]")
                long_res = AutopilotPipeline(s).run(dry_run=effective_dry, video_format="long")
                _print_result(long_res, s)
        except Exception as exc:
            console.print(f"[bold red]Error in automated slot for {display_name}: {exc}[/bold red]")


@app.command("schedule-all")
def schedule_all() -> None:
    """Run unified 2-channel background scheduler at 12:00 and 18:00 IST for ByteVexa & CurioAxiom."""
    settings = load_settings()
    scheduler = BlockingScheduler(timezone=settings.schedule_timezone)

    def execute_slot(slot_name: str, is_morning: bool) -> None:
        console.print(f"\n[bold green]Executing {slot_name} production slot across all 7 channels ({settings.schedule_timezone})...[/bold green]")
        for profile, display_name, expected_id, token_path in ALL_CHANNELS:
            if profile == "nexttoppers":
                continue  # Handled by dedicated NextToppersTrioPipeline / schedule-trio
            try:
                s = Settings(
                    channel_profile=profile,
                    channel_display_name=display_name,
                    expected_youtube_channel_id=expected_id,
                    youtube_token_file=token_path,
                )
                state = StateStore(s.state_file)
                try:
                    DailyLearningLoop(s, state).refresh()
                except Exception:
                    pass

                should_upload = s.enable_uploads and token_path.exists()
                short_s = _settings_for_format(s, "short")
                short_res = AutopilotPipeline(short_s).run(
                    dry_run=not should_upload,
                    video_format="short",
                )
                _print_result(short_res, short_s)

                if not is_morning and short_res.status != "failed" and _longform_due(s):
                    long_res = AutopilotPipeline(s).run(
                        dry_run=not should_upload,
                        video_format="long",
                    )
                    _print_result(long_res, s)
            except Exception as exc:
                console.print(f"[bold red]Slot error for {display_name}:[/bold red] {exc}")

    scheduler.add_job(
        lambda: execute_slot("12:00 Noon", True),
        "cron",
        hour=12,
        minute=0,
        id="both-channels-noon-short",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        lambda: execute_slot("18:00 Evening", False),
        "cron",
        hour=18,
        minute=0,
        id="both-channels-evening-short-long",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    console.print(f"[bold green]Unified 8-Channel Scheduler active at 12:00 and 18:00 ({settings.schedule_timezone}) across all channels[/bold green]")
    scheduler.start()


@app.command("clip-gta")
def clip_gta(
    count: int = typer.Option(1, "--count", "-n", help="Number of creator GTA Shorts to cut"),
    creator: str = typer.Option("all", "--creator", "-c", help="all | speed | techno | darkviper"),
    url: str | None = typer.Option(None, "--url", help="Optional specific creator YouTube URL to clip"),
    duration: int = typer.Option(22, "--duration", "-d", help="Target clip length in seconds"),
    watermark: str = typer.Option("@GTA6Hub", "--watermark", help="Watermark handle overlaid on clip"),
    upload: bool = typer.Option(False, "--upload/--no-upload", help="Upload to YouTube using gta6hub token"),
) -> None:
    """Cut viral gaming creator GTA clips (IShowSpeed, Techno Gamerz, etc.) using ClipForge/FFmpeg for GTA6Hub."""
    import logging

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    from autopilot.gta_clipper import GTACreatorClipper

    clipper = GTACreatorClipper(watermark=watermark)
    results = clipper.run_batch(
        count=count,
        creator=creator,
        video_url_override=url,
        clip_duration_sec=duration,
        upload=upload,
    )
    if not results:
        console.print("[bold red]GTA creator clipper produced 0 Shorts.[/bold red]")
        raise typer.Exit(code=1)
    for idx, r in enumerate(results, start=1):
        console.print(f"[bold green][{idx}] GTA Clip ({r['engine']}):[/bold green] {r['title']}")
        console.print(f"  File: {r['file_path']}")
        if r.get("uploaded_url"):
            console.print(f"  YouTube URL: {r['uploaded_url']}")


@app.command("clip-trio")
def clip_trio(
    count: int = typer.Option(2, "--count", "-n", help="Number of Trio Shorts to produce"),
    style: str = typer.Option("both", "--style", "-s", help="both (mix single + 2x2 collage + remix) | roast-live | roast-collage | roast-remix"),
    url: str | None = typer.Option(None, "--url", help="Optional specific YouTube URL to clip"),
    sources: str | None = typer.Option(None, "--sources", help="Comma-separated source YouTube channel IDs"),
    watermark: str = typer.Option("@NextToppersRoast", "--watermark", help="Watermark handle on video"),
    upload: bool = typer.Option(False, "--upload/--no-upload", help="Upload to YouTube using nexttoppers token"),
) -> None:
    """Cut & collage viral Next Toppers Trio (Prashant, Shobhit, Digraj) roasting & comedy Shorts."""
    import logging

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    from autopilot.next_toppers_clipper import NextToppersTrioPipeline

    src_list = [x.strip() for x in sources.split(",") if x.strip()] if sources else None
    pipe = NextToppersTrioPipeline(source_channel_ids=src_list, watermark=watermark)
    results = pipe.run_batch(count=count, style=style, video_url_override=url, upload=upload)
    if not results:
        console.print("[bold red]NextToppers pipeline produced 0 Shorts (check download/face-filter logs above).[/bold red]")
        raise typer.Exit(code=1)
    for idx, r in enumerate(results, start=1):
        console.print(f"[bold green][{idx}] {r['style'].upper()} Ready:[/bold green] {r['title']}")
        console.print(f"  File: {r['file_path']}")
        if r.get("uploaded_url"):
            console.print(f"  YouTube URL: {r['uploaded_url']}")


@app.command("compile-trio-long")
def compile_trio_long(
    min_sec: int = typer.Option(240, "--min-sec", help="Minimum duration in seconds (default 240s = 4m)"),
    max_sec: int = typer.Option(300, "--max-sec", help="Maximum duration in seconds (default 300s = 5m)"),
    watermark: str = typer.Option("@NextToppersRoast", "--watermark", help="Watermark handle"),
    upload: bool = typer.Option(False, "--upload/--no-upload", help="Upload compiled 4-5 min Long video to YouTube"),
) -> None:
    """Club recent NextToppers Roast Shorts into a 4-5 minute 16:9 Long compilation video."""
    from autopilot.next_toppers_clipper import NextToppersTrioPipeline

    pipe = NextToppersTrioPipeline(watermark=watermark)
    res = pipe.build_long_compilation(min_sec=float(min_sec), max_sec=float(max_sec), upload=upload)
    if not res:
        console.print("[yellow]No Shorts ready to compile.[/yellow]")
        return
    console.print(f"[bold green]Long Compilation Ready:[/bold green] {res['title']} ({res['duration_sec']}s, {res['clip_count']} clips)")
    console.print(f"  File: {res['file_path']}")
    if res.get("uploaded_url"):
        console.print(f"  YouTube URL: {res['uploaded_url']}")


@app.command("schedule-trio")
def schedule_trio(
    morning_count: int = typer.Option(1, "--morning-count", help="Shorts uploaded in 10:00 AM IST run"),
    evening_count: int = typer.Option(2, "--evening-count", help="Shorts uploaded in 06:00 PM IST run (default 1+2 = 3/day)"),
    long_every_days: int = typer.Option(4, "--long-every-days", help="Upload 1 clubbed 4-5 min Long video every N days"),
    watermark: str = typer.Option("@NextToppersRoast", "--watermark", help="Watermark handle"),
    upload: bool = typer.Option(True, "--upload/--no-upload", help="Auto-upload when nexttoppers token exists"),
) -> None:
    """Run automated daily scheduler (3 Shorts/day + 4-5 min Long compilation every 4 days)."""
    from autopilot.next_toppers_clipper import NextToppersTrioPipeline

    settings = load_settings()
    scheduler = BlockingScheduler(timezone=settings.schedule_timezone)

    def _morning_job() -> None:
        try:
            pipe = NextToppersTrioPipeline(watermark=watermark)
            pipe.run_batch(count=morning_count, style="both", upload=upload)
        except Exception as exc:
            console.print(f"[bold red]Trio morning scheduler error:[/bold red] {exc}")

    def _evening_job() -> None:
        try:
            pipe = NextToppersTrioPipeline(watermark=watermark)
            pipe.run_batch(count=evening_count, style="both", upload=upload)
            pipe.run_long_compilation_if_due(every_days=long_every_days, upload=upload)
        except Exception as exc:
            console.print(f"[bold red]Trio evening scheduler error:[/bold red] {exc}")

    scheduler.add_job(_morning_job, "cron", hour=10, minute=0, id="trio-morning", replace_existing=True)
    scheduler.add_job(_evening_job, "cron", hour=18, minute=0, id="trio-evening", replace_existing=True)
    console.print(
        f"[bold green]NextToppers Roast Scheduler active:[/bold green] "
        f"{morning_count + evening_count} Shorts/day (10:00 & 18:00 {settings.schedule_timezone}) "
        f"+ 1 Long compilation every {long_every_days} days"
    )
    scheduler.start()


def _print_result(result, settings: Settings) -> None:
    style = "green" if result.status in {"planned", "rendered", "uploaded"} else "red"
    console.print(f"[bold {style}]Run {result.run_id}: {result.status}[/bold {style}]")
    console.print(f"Title: {result.plan.title}")
    if result.quality and result.quality.errors:
        for error in result.quality.errors:
            console.print(f"[red]- {error}[/red]")
    if result.status == "failed":
        for note in result.notes:
            if not result.quality or note not in result.quality.errors:
                console.print(f"[red]- {note}[/red]")
    console.print(f"Artifacts: {settings.artifacts_dir / result.run_id}")


if __name__ == "__main__":
    app()
