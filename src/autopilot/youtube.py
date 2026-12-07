from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from autopilot.config import Settings
from autopilot.models import VideoPlan


YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


class YouTubeAuth:
    def __init__(self, settings: Settings):
        self.settings = settings

    def credentials(self, *, interactive: bool) -> Credentials:
        token_path = self.settings.youtube_token_file
        credentials: Credentials | None = None
        if token_path.exists():
            try:
                credentials = Credentials.from_authorized_user_file(str(token_path), YOUTUBE_SCOPES)
            except (ValueError, OSError):
                credentials = None

        if credentials and not credentials.has_scopes(YOUTUBE_SCOPES):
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

    def upload(self, video_path: Path, plan: VideoPlan, thumbnail_path: Path | None = None) -> str:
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

        youtube = self._service()
        request = youtube.videos().insert(
            part="snippet,status",
            body={
                "snippet": {
                    "title": plan.title[:100],
                    "description": plan.description[:5000],
                    "tags": plan.tags[:30],
                    "categoryId": self.settings.youtube_category_id,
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
        return video_id
