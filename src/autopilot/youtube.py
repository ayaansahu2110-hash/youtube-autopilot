from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import time

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from autopilot.config import Settings
from autopilot.models import VideoPlan


BASE_YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
FORCE_SSL_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
YOUTUBE_SCOPES = [*BASE_YOUTUBE_SCOPES, FORCE_SSL_SCOPE]


class YouTubeAuth:
    def __init__(self, settings: Settings):
        self.settings = settings

    def has_force_ssl(self) -> bool:
        """Return True if the stored OAuth token already grants youtube.force-ssl."""
        token_path = self.settings.youtube_token_file
        if not token_path.exists():
            return False
        try:
            creds = Credentials.from_authorized_user_file(str(token_path))
        except (ValueError, OSError):
            return False
        scopes = set(creds.scopes or [])
        return FORCE_SSL_SCOPE in scopes or bool(creds.has_scopes(YOUTUBE_SCOPES))

    def credentials(self, *, interactive: bool) -> Credentials:
        token_path = self.settings.youtube_token_file
        credentials: Credentials | None = None
        if token_path.exists():
            try:
                credentials = Credentials.from_authorized_user_file(str(token_path))
            except (ValueError, OSError):
                credentials = None

        if credentials:
            if interactive and not credentials.has_scopes(YOUTUBE_SCOPES):
                credentials = None
            elif not interactive and not (
                credentials.has_scopes(YOUTUBE_SCOPES) or credentials.has_scopes(BASE_YOUTUBE_SCOPES)
            ):
                credentials = None
        if credentials and credentials.expired and credentials.refresh_token:
            try:
                credentials.refresh(Request())
            except Exception:
                credentials = None
        if credentials and credentials.valid:
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(credentials.to_json(), encoding="utf-8")
            return credentials

        if not interactive:
            raise RuntimeError("YouTube OAuth token is missing/invalid; run `youtube-autopilot auth-youtube` locally.")

        secrets_path = self.settings.youtube_client_secrets_file
        if not secrets_path.exists():
            raise FileNotFoundError(
                f"YouTube OAuth client file not found: {secrets_path}. Download a Desktop OAuth client JSON from Google Cloud."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(secrets_path), YOUTUBE_SCOPES)
        credentials = flow.run_local_server(port=0, access_type="offline", prompt="consent")
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(credentials.to_json(), encoding="utf-8")
        return credentials

    def authorize(self) -> Path:
        secrets_path = self.settings.youtube_client_secrets_file
        if not secrets_path.exists():
            raise FileNotFoundError(
                f"YouTube OAuth client file not found: {secrets_path}. Download a Desktop OAuth client JSON from Google Cloud."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(secrets_path), YOUTUBE_SCOPES)
        credentials = flow.run_local_server(port=0, access_type="offline", prompt="consent")
        token_path = self.settings.youtube_token_file
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(credentials.to_json(), encoding="utf-8")
        return token_path


def compute_next_publish_at(channel_profile: str, now_utc: datetime | None = None) -> str:
    """Return an ISO-8601 UTC publishAt timestamp aligned to peak viewer hours.

    Scheduling public uploads at least ~2 hours ahead gives YouTube time to index
    title, description, tags, and spoken transcript before pushing to viewers.
    """
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    min_ready = now + timedelta(minutes=90)
    india_slots = ((2, 30), (7, 30), (12, 30), (15, 0))   # 08:00, 13:00, 18:00, 20:30 IST
    global_slots = ((2, 30), (13, 30), (17, 30), (22, 0))  # 08:00 IST / 08:30 EST / 12:30 EST / 17:00 EST
    slots = india_slots if channel_profile in {"mokshavani", "nexttoppers"} else global_slots
    candidates: list[datetime] = []
    for day_offset in (0, 1):
        day = (now + timedelta(days=day_offset)).date()
        for hour, minute in slots:
            dt = datetime(day.year, day.month, day.day, hour, minute, 0, tzinfo=timezone.utc)
            if dt >= min_ready:
                candidates.append(dt)
    chosen = min(candidates) if candidates else (now + timedelta(hours=2))
    return chosen.strftime("%Y-%m-%dT%H:%M:%SZ")


class YouTubeUploader:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.auth = YouTubeAuth(settings)

    def _service(self):
        service = build("youtube", "v3", credentials=self.auth.credentials(interactive=False))
        self._assert_channel_identity(service)
        return service

    def _assert_channel_identity(self, youtube) -> None:
        """Fail closed if an OAuth token belongs to the other managed channel."""
        expected = (self.settings.expected_youtube_channel_id or "").strip()
        if not expected:
            return
        items = youtube.channels().list(part="id,snippet", mine=True, maxResults=1).execute(num_retries=3).get("items", [])
        actual = str(items[0].get("id") if items else "")
        if actual != expected:
            raise RuntimeError(
                f"Channel isolation lock: {self.settings.channel_display_name} expected "
                f"YouTube channel {expected}, got {actual or 'none'}."
            )

    def verify_channel(self) -> None:
        """Check the OAuth token and channel lock without querying individual videos."""
        self._service()

    def recent_uploads(self, limit: int = 30) -> list[dict[str, str]]:
        """Return the channel's most recent real uploads for cross-run duplicate protection."""
        youtube = self._service()
        channel_items = youtube.channels().list(part="contentDetails", mine=True, maxResults=1).execute(num_retries=3).get("items", [])
        if not channel_items:
            return []
        uploads_playlist = (
            channel_items[0].get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
        )
        if not uploads_playlist:
            return []
        data = youtube.playlistItems().list(
            part="snippet,contentDetails",
            playlistId=uploads_playlist,
            maxResults=max(1, min(50, limit)),
        ).execute(num_retries=3)
        items = data.get("items", []) or []
        video_ids = [
            str(item.get("contentDetails", {}).get("videoId") or "")
            for item in items
            if item.get("contentDetails", {}).get("videoId")
        ]
        durations: dict[str, int] = {}
        if video_ids:
            details = youtube.videos().list(
                part="contentDetails", id=",".join(video_ids)
            ).execute(num_retries=3).get("items", [])
            for video in details:
                seconds = self._duration_seconds(str(video.get("contentDetails", {}).get("duration") or ""))
                durations[str(video.get("id") or "")] = seconds

        output: list[dict[str, str]] = []
        for item in items:
            snippet = item.get("snippet", {})
            video_id = str(item.get("contentDetails", {}).get("videoId") or "")
            title = str(snippet.get("title") or "").strip()
            if video_id and title:
                output.append(
                    {
                        "video_id": video_id,
                        "title": title,
                        "published_at": str(snippet.get("publishedAt") or ""),
                        # Conservative classification keeps long-form watch-hour
                        # reporting honest. Videos beyond a minute are treated as
                        # long-form unless their own production record says otherwise.
                        "format": (
                            "short" if 0 < durations.get(video_id, 0) <= 60
                            else "long" if durations.get(video_id, 0) > 60
                            else "unknown"
                        ),
                    }
                )
        return output

    _PROFILE_HASHTAGS: dict[str, str] = {
        "bytevexa": "#AI #AITools #CodingAgents #Tech",
        "curioaxiom": "#Science #Facts #Engineering #CurioAxiom",
        "wondertales": "#KidsStories #NurseryRhymes #BedtimeStories",
        "mokshavani": "#Mantra #SanatanDharma #Spiritual #MokshaVani",
        "apexstoic": "#Stoicism #MarcusAurelius #Discipline #ApexStoic",
        "chronosenigma": "#AncientMystery #Archaeology #History #ChronosEnigma",
        "empirepulse": "#Wealth #Geopolitics #Economics #EmpirePulse",
        "astrapulse": "#Astrology #Zodiac #Horoscope #AstraPulse",
        "gta6hub": "#GTA6 #GTAVI #RockstarGames #GTA6Hub",
        "nexttoppers": "#NextToppers #PrashantKirad #ShobhitNirwan #Comedy",
    }

    @classmethod
    def _format_upload_description(cls, description: str, video_format: str, channel_profile: str) -> str:
        """Ensure every upload description includes 3-5 clean niche SEO hashtags."""
        desc = (description or "").rstrip()
        if "#" in desc:
            return desc[:5000]
        tags = cls._PROFILE_HASHTAGS.get(channel_profile, "")
        if video_format == "short" and "#shorts" not in tags.lower():
            tags = f"#Shorts {tags}".strip()
        if not tags:
            return desc[:5000]
        return f"{desc}\n\n{tags}".strip()[:5000]

    @staticmethod
    def _format_upload_title(title: str, video_format: str) -> str:
        """Append one clean #Shorts tag on Shorts lacking hashtags (+5% empirical edge, no spam)."""
        clean = " ".join((title or "").split())
        if video_format == "short" and "#" not in clean and len(clean) <= 91:
            return f"{clean} #Shorts"
        return clean[:100]

    @staticmethod
    def _duration_seconds(iso_duration: str) -> int:
        match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_duration)
        if not match:
            return 0
        hours, minutes, seconds = (int(value or 0) for value in match.groups())
        return hours * 3600 + minutes * 60 + seconds

    def delete_video(self, video_id: str) -> None:
        """Delete one owned YouTube upload by ID."""
        if not video_id:
            raise ValueError("video_id is required")
        self._service().videos().delete(id=video_id).execute()

    def upload(
        self,
        video_path: Path,
        plan: VideoPlan,
        thumbnail_path: Path | None = None,
        *,
        captions_path: Path | None = None,
        first_comment: str | None = None,
    ) -> str:
        if not self.settings.enable_uploads:
            raise RuntimeError("Uploads are disabled. Set ENABLE_UPLOADS=true only after testing.")
        if self.settings.upload_privacy_status == "public" and not self.settings.allow_public_uploads:
            raise RuntimeError("Public uploads are locked. Set ALLOW_PUBLIC_UPLOADS=true only after channel/API review.")
        if not video_path.exists():
            raise FileNotFoundError(video_path)

        status_body: dict[str, object] = {
            "privacyStatus": self.settings.upload_privacy_status,
            "selfDeclaredMadeForKids": self.settings.youtube_made_for_kids,
        }
        if (
            self.settings.upload_privacy_status == "public"
            and getattr(self.settings, "publish_peak_scheduling", True)
        ):
            # Schedule via private + publishAt so YouTube finishes indexing metadata & transcript first.
            status_body["privacyStatus"] = "private"
            status_body["publishAt"] = compute_next_publish_at(self.settings.channel_profile)

        audio_lang = getattr(self.settings, "default_audio_language", None) or (
            "hi" if self.settings.channel_profile in {"mokshavani", "nexttoppers"} else "en"
        )
        final_title = self._format_upload_title(plan.title, plan.format)
        final_desc = self._format_upload_description(plan.description, plan.format, self.settings.channel_profile)
        youtube = self._service()
        request = youtube.videos().insert(
            part="snippet,status",
            body={
                "snippet": {
                    "title": final_title,
                    "description": final_desc,
                    "tags": plan.tags[:30],
                    "categoryId": self.settings.youtube_category_id,
                    "defaultLanguage": audio_lang,
                    "defaultAudioLanguage": audio_lang,
                },
                "status": status_body,
            },
            media_body=MediaFileUpload(str(video_path), chunksize=-1, resumable=True),
        )
        response = None
        try:
            while response is None:
                _, response = request.next_chunk()
            video_id = str(response["id"])
        except Exception as exc:
            err_str = str(exc)
            if "uploadLimitExceeded" in err_str or "exceeded the number of videos" in err_str:
                return "UPLOAD_LIMIT_EXCEEDED"
            raise

        if thumbnail_path and thumbnail_path.exists():
            try:
                youtube.thumbnails().set(
                    videoId=video_id,
                    media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg", resumable=False),
                ).execute()
            except HttpError as exc:
                # New/unverified channels may upload videos but cannot set custom
                # thumbnails yet. The video upload is still valid and YouTube
                # provides an automatic thumbnail, so do not create a duplicate
                # by treating this optional packaging step as an upload failure.
                if exc.resp.status != 403:
                    raise

        if self.auth.has_force_ssl():
            should_upload_captions = plan.format == "long" or bool(
                getattr(self.settings, "upload_captions_for_shorts", False)
            )
            if should_upload_captions and captions_path and captions_path.exists() and captions_path.stat().st_size > 0:
                self.upload_captions(video_id, captions_path, language=audio_lang, youtube=youtube)
            if first_comment and not self.settings.youtube_made_for_kids:
                self.post_first_comment(video_id, first_comment, youtube=youtube)
        return video_id

    def upload_captions(
        self,
        video_id: str,
        captions_path: Path,
        *,
        language: str = "en",
        name: str = "Subtitles",
        youtube=None,
    ) -> bool:
        """Upload an .srt caption track using youtube.force-ssl (best-effort)."""
        if not captions_path.exists() or captions_path.stat().st_size == 0:
            return False
        client = youtube or self._service()
        try:
            client.captions().insert(
                part="snippet",
                body={"snippet": {"videoId": video_id, "language": language, "name": name, "isDraft": False}},
                media_body=MediaFileUpload(str(captions_path), mimetype="application/octet-stream", resumable=False),
            ).execute(num_retries=2)
            return True
        except HttpError:
            return False

    def post_first_comment(self, video_id: str, text: str, *, youtube=None) -> bool:
        """Post an engagement/Watch-Next comment thread on a new upload (best-effort)."""
        cleaned = (text or "").strip()[:2000]
        if not cleaned or self.settings.youtube_made_for_kids:
            return False
        client = youtube or self._service()
        try:
            client.commentThreads().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": video_id,
                        "topLevelComment": {"snippet": {"textOriginal": cleaned}},
                    }
                },
            ).execute(num_retries=2)
            return True
        except HttpError:
            return False

    def apply_channel_branding(
        self,
        *,
        keywords: list[str],
        description: str,
        country: str = "US",
        trailer_video_id: str | None = None,
    ) -> dict[str, str]:
        """Update channel keywords, description, country, and trailer via brandingSettings."""
        youtube = self._service()
        resp = youtube.channels().list(part="id,brandingSettings", mine=True).execute(num_retries=3)
        items = resp.get("items", []) or []
        if not items:
            raise RuntimeError("No YouTube channel found for active token.")
        channel = items[0]
        channel_id = str(channel["id"])
        branding = channel.get("brandingSettings") or {}
        ch_settings = dict(branding.get("channel") or {})
        formatted_kw = " ".join(f'"{k}"' if " " in k else k for k in keywords if k.strip())
        ch_settings["keywords"] = formatted_kw[:500]
        ch_settings["description"] = description.strip()[:1000]
        ch_settings["country"] = country.upper()[:2]
        if trailer_video_id:
            ch_settings["unsubscribedTrailer"] = trailer_video_id
        youtube.channels().update(
            part="brandingSettings",
            body={"id": channel_id, "brandingSettings": {"channel": ch_settings}},
        ).execute(num_retries=3)
        return {"channel_id": channel_id, "country": ch_settings["country"], "keywords": ch_settings["keywords"]}

    def upload_subscribe_watermark(self, image_path: Path) -> bool:
        """Set a persistent Subscribe branding watermark across channel videos."""
        if not image_path.exists():
            return False
        youtube = self._service()
        items = youtube.channels().list(part="id", mine=True).execute(num_retries=3).get("items", [])
        if not items:
            return False
        channel_id = str(items[0]["id"])
        try:
            req = youtube.watermarks().set(
                channelId=channel_id,
                body={
                    "timing": {"type": "offsetFromStart", "offsetMs": "5000"},
                    "position": {"type": "corner", "cornerPosition": "bottomRight"},
                },
                media_body=MediaFileUpload(str(image_path), mimetype="image/png", resumable=False),
            )
            if isinstance(getattr(req, "headers", None), dict):
                req.headers["accept-encoding"] = "identity"
            req.execute(num_retries=2)
            return True
        except (HttpError, ValueError):
            return False

    def ensure_best_playlist(
        self,
        *,
        title: str,
        description: str,
        video_ids: list[str],
    ) -> str | None:
        """Create or update a featured playlist with top/recent videos to boost session depth."""
        if not video_ids:
            return None
        youtube = self._service()
        existing = youtube.playlists().list(part="id,snippet", mine=True, maxResults=25).execute(num_retries=3)
        playlist_id: str | None = None
        for item in existing.get("items", []) or []:
            if str(item.get("snippet", {}).get("title") or "").strip().lower() == title.strip().lower():
                playlist_id = str(item["id"])
                break
        created_new = False
        if not playlist_id:
            created = youtube.playlists().insert(
                part="snippet,status",
                body={
                    "snippet": {"title": title[:150], "description": description[:5000]},
                    "status": {"privacyStatus": "public"},
                },
            ).execute(num_retries=3)
            playlist_id = str(created["id"])
            created_new = True
            time.sleep(2.0)

        current_items: list[dict] = []
        if not created_new:
            try:
                current_items = youtube.playlistItems().list(
                    part="snippet", playlistId=playlist_id, maxResults=50
                ).execute(num_retries=3).get("items", []) or []
            except HttpError:
                current_items = []
        present = {
            str(it.get("snippet", {}).get("resourceId", {}).get("videoId") or "")
            for it in current_items
        }
        for vid in video_ids[:20]:
            if vid and vid not in present:
                for attempt in (1, 2):
                    try:
                        youtube.playlistItems().insert(
                            part="snippet",
                            body={
                                "snippet": {
                                    "playlistId": playlist_id,
                                    "resourceId": {"kind": "youtube#video", "videoId": vid},
                                }
                            },
                        ).execute(num_retries=2)
                        present.add(vid)
                        break
                    except HttpError as exc:
                        if attempt == 1 and exc.resp.status == 404:
                            time.sleep(2.0)
                            continue
                        break
        return playlist_id

    def optimize_existing_videos(
        self,
        *,
        watch_next_lines: list[str],
        cta_line: str,
        default_tags: list[str],
        limit: int = 15,
    ) -> int:
        """Retroactively add Watch-Next links, CTA, and tags to recent uploads missing them."""
        uploads = self.recent_uploads(limit=limit)
        ids = [u["video_id"] for u in uploads if u.get("video_id")]
        if not ids:
            return 0
        youtube = self._service()
        updated = 0
        watch_block = ("Watch next:\n" + "\n".join(watch_next_lines)) if watch_next_lines else ""
        details = youtube.videos().list(part="id,snippet", id=",".join(ids[:50])).execute(num_retries=3).get("items", [])
        audio_lang = getattr(self.settings, "default_audio_language", None) or (
            "hi" if self.settings.channel_profile in {"mokshavani", "nexttoppers"} else "en"
        )
        for item in details:
            vid = str(item.get("id") or "")
            sn = dict(item.get("snippet") or {})
            desc = str(sn.get("description") or "")
            tags = list(sn.get("tags") or [])
            changed = False
            if watch_block and "watch next:" not in desc.lower():
                desc = (desc.rstrip() + "\n\n" + watch_block).strip()
                changed = True
            if cta_line and cta_line.lower() not in desc.lower():
                desc = (desc.rstrip() + "\n\n" + cta_line).strip()
                changed = True
            if sn.get("defaultLanguage") != audio_lang:
                sn["defaultLanguage"] = audio_lang
                changed = True
            if sn.get("defaultAudioLanguage") != audio_lang:
                sn["defaultAudioLanguage"] = audio_lang
                changed = True
            for t in default_tags:
                if t and t.lower() not in {x.lower() for x in tags} and len(tags) < 25:
                    tags.append(t)
                    changed = True
            if not changed:
                continue
            sn["description"] = desc[:5000]
            sn["tags"] = tags[:30]
            sn["categoryId"] = str(sn.get("categoryId") or self.settings.youtube_category_id)
            try:
                youtube.videos().update(part="snippet", body={"id": vid, "snippet": sn}).execute(num_retries=2)
                updated += 1
            except HttpError:
                continue
        return updated
