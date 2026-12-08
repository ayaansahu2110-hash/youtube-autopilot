"""AI Gaming Creator Clipper for GTA6Hub (ClipForge / Opus-style + Cloud Fallback).

Finds viral GTA moments from clip-friendly creators (IShowSpeed, Live Speedy,
Techno Gamerz, DarkViperAU, plus targeted GTA search queries), locates
Most-Replayed heatmap peaks, runs ClipForge AI clipping (``http://127.0.0.1:4820``)
or headless FFmpeg+OpenCV fallback in CI, applies transformative 9:16 framing,
hook banner pill, kinetic captions, @GTA6Hub watermark, SEO packaging,
Watch-Next cross-links, first comment, and peak-hour ``publishAt`` scheduling.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import cv2

from autopilot.config import PROFILE_CONFIGS, Settings
from autopilot.models import VideoPlan
from autopilot.next_toppers_clipper import (
    NextToppersTrioPipeline,
    _fetch_heatmap_peaks,
    _pick_comedy_bgm,
    _yt_dlp_bin,
    _yt_dlp_cookie_args,
    find_best_face_window,
)
from autopilot.providers.clipflow import ClipflowProvider
from autopilot.state import StateStore
from autopilot.youtube import YouTubeUploader

logger = logging.getLogger(__name__)

# Official channels & creator handles verified for GTA / gaming clip sourcing (with credit).
GTA_CREATOR_SOURCES: list[dict[str, str]] = [
    {
        "id": "UCX8pnu3DYUnx8qy8V_c6oHg",
        "name": "Techno Gamerz",
        "handle": "@TechnoGamerzOfficial",
        "key": "techno",
        "lang": "hinglish",
    },
    {
        "id": "UCWsDFcIhY2DBi3GB5uykGXA",
        "name": "IShowSpeed",
        "handle": "@IShowSpeed",
        "key": "speed",
        "lang": "en",
    },
    {
        "id": "UC2bW_AY9BlbYLGJSXAbjS4Q",
        "name": "Live Speedy",
        "handle": "@LiveSpeedy",
        "key": "speed",
        "lang": "en",
    },
    {
        "id": "UCV6mNrW8CrmWtcxWfQXy11g",
        "name": "DarkViperAU",
        "handle": "@DarkViperAU",
        "key": "darkviper",
        "lang": "en",
    },
]

GTA_CLIP_SEARCH_QUERIES: list[tuple[str, str, str]] = [
    ("IShowSpeed GTA funny rage moment", "IShowSpeed", "@IShowSpeed"),
    ("Techno Gamerz GTA 5 funny heist moment", "Techno Gamerz", "@TechnoGamerzOfficial"),
    ("DarkViperAU GTA chaos funny moment", "DarkViperAU", "@DarkViperAU"),
]

_GTA_RELEVANCE_TERMS: tuple[str, ...] = (
    "gta",
    "grand theft",
    "vice city",
    "leonida",
    "rockstar",
    "heist",
    "robbing",
    "robbery",
    "supercar",
    "chaos",
    "franklin",
    "trevor",
    "michael",
    "police",
    "dream car",
    "rp",
)

GTA_HOOK_PRESETS: dict[str, list[dict[str, str]]] = {
    "speed": [
        {
            "pill": "SPEED LOST HIS MIND IN GTA 💀🔥",
            "title": "IShowSpeed LOSES IT in GTA Moment 💀🔥 #GTA #IShowSpeed #Shorts",
        },
        {
            "pill": "WHEN SPEED MEETS GTA CHAOS 😭⚡",
            "title": "IShowSpeed Funniest GTA Rage Moment 😭 #GTA #IShowSpeed #GTAV #Shorts",
        },
    ],
    "techno": [
        {
            "pill": "TECHNO GAMERZ INSANE GTA CLUTCH 🚨🔥",
            "title": "Techno Gamerz INSANE GTA Escape 🔥 #GTA #TechnoGamerz #GTA6 #Shorts",
        },
        {
            "pill": "UJJWAL BHAI IN FULL GTA MODE 😂👑",
            "title": "Techno Gamerz Funniest GTA Moment 😂 #TechnoGamerz #GTA5 #GTA6 #Shorts",
        },
    ],
    "darkviper": [
        {
            "pill": "1 IN A MILLION GTA CHAOS MOMENT 🤯",
            "title": "DarkViperAU 1-in-a-Million GTA Moment 🤯 #GTA #DarkViperAU #Shorts",
        },
    ],
    "default": [
        {
            "pill": "NOBODY EXPECTED THIS GTA MOMENT 🤯🔥",
            "title": "This Viral GTA Moment Broke Everything 🤯 #GTA6 #GTA #Gaming #Shorts",
        },
    ],
}


def _clip_slug(text: str, fallback: str = "gta6-viral-clip") -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:56].strip("-") or fallback


def fetch_gta_clip_candidates(
    *,
    creator_filter: str = "all",
    limit_per_source: int = 8,
    include_search: bool = True,
) -> list[dict]:
    """Fetch GTA-relevant creator videos via yt-dlp without consuming YouTube API quota."""
    yt_dlp = _yt_dlp_bin()
    cookie_args = _yt_dlp_cookie_args()
    candidates: list[dict] = []
    seen: set[str] = set()
    wanted = creator_filter.strip().lower()

    sources = [
        src for src in GTA_CREATOR_SOURCES
        if wanted in {"", "all"} or wanted in src["key"] or wanted in src["name"].lower()
    ]
    feeds: list[tuple[str, str, str, str, str]] = [
        (
            f"https://www.youtube.com/channel/{src['id']}/videos",
            src["name"],
            src["handle"],
            src["key"],
            src["lang"],
        )
        for src in sources
    ]
    if include_search:
        for query, cname, chandle in GTA_CLIP_SEARCH_QUERIES:
            if wanted not in {"", "all"} and wanted not in cname.lower():
                continue
            feeds.append(
                (f"ytsearch{max(3, limit_per_source)}:{query}", cname, chandle, "speed" if "Speed" in cname else "techno", "en")
            )

    for feed_url, cname, chandle, ckey, clang in feeds:
        try:
            proc = subprocess.run(
                [
                    yt_dlp,
                    "--dump-single-json",
                    "--flat-playlist",
                    "--playlist-end", str(limit_per_source),
                    *cookie_args,
                    feed_url,
                ],
                capture_output=True,
                text=True,
                timeout=35,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                continue
            data = json.loads(proc.stdout)
            for entry in (data.get("entries") or []):
                vid = str(entry.get("id") or "")
                title = str(entry.get("title") or "").strip()
                if not vid or len(vid) != 11 or vid in seen or not title:
                    continue
                dur = float(entry.get("duration") or 0)
                if 0 < dur < 25 or dur > 5400:
                    continue
                tl = title.lower()
                is_channel_feed = not feed_url.startswith("ytsearch")
                if is_channel_feed and not any(term in tl for term in _GTA_RELEVANCE_TERMS):
                    continue
                views = int(entry.get("view_count") or 0)
                seen.add(vid)
                candidates.append({
                    "video_id": vid,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "title": title,
                    "view_count": views,
                    "duration": dur,
                    "creator_name": cname,
                    "creator_handle": chandle,
                    "creator_key": ckey,
                    "language": clang,
                })
        except Exception as exc:
            logger.debug("GTA candidate fetch skipped %s: %s", feed_url, exc)

    candidates.sort(key=lambda item: int(item.get("view_count") or 0), reverse=True)
    return candidates


class GTACreatorClipper:
    """Cut transformative GTA gaming Shorts using ClipForge AI (or standalone fallback)."""

    def __init__(self, *, watermark: str = "@GTA6Hub") -> None:
        cfg = PROFILE_CONFIGS["gta6hub"]
        self.settings = Settings(
            channel_profile="gta6hub",
            channel_display_name=cfg["display_name"],
            expected_youtube_channel_id=cfg["expected_channel_id"],
            youtube_token_file=Path(cfg["token_file"]),
        )
        self.watermark = watermark
        self.artifacts_dir = self.settings.artifacts_dir / "clips"
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.history_file = self.settings.state_file.parent / "clip_history.json"
        self.history_file.parent.mkdir(parents=True, exist_ok=True)
        self.clipflow = ClipflowProvider(
            base_url=self.settings.clipflow_base_url,
            api_key=self.settings.clipflow_api_key,
            enabled=True,
        )
        # Reuse download/probe/standalone-render helpers cleanly from NextToppersTrioPipeline.
        self._io_helper = NextToppersTrioPipeline()

    def _load_history(self) -> dict:
        if self.history_file.exists():
            try:
                return json.loads(self.history_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"processed_sources": [], "produced_clips": []}

    def _save_history(self, data: dict) -> None:
        self.history_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _download_peak_section(url: str, video_id: str, peak_s: float, window_sec: float = 210.0, out_mp4: Path | None = None) -> Path | None:
        """Fast-path: fetch only the ~3.5m window around the YouTube heatmap peak via yt-dlp --download-sections."""
        if out_mp4 is None:
            return None
        start_s = max(0, int(peak_s - window_sec * 0.35))
        end_s = int(start_s + window_sec)
        yt_dlp = _yt_dlp_bin()
        cookie_args = _yt_dlp_cookie_args()
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                yt_dlp,
                "--no-playlist",
                "--no-part",
                *cookie_args,
                "--js-runtimes", "node",
                "--remote-components", "ejs:github",
                "--download-sections", f"*{start_s}-{end_s}",
                "-f", "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/b",
                "--merge-output-format", "mp4",
                "-o", str(out_mp4),
                url,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 20_000:
            return out_mp4
        return None

    @staticmethod
    def _extract_peak_window(src_mp4: Path, peak_sec: float, window_sec: float = 210.0, out_mp4: Path | None = None) -> tuple[Path, int]:
        """Slice a 3-4 min window around the heatmap peak so ClipForge scores fast and cleanly."""
        total = NextToppersTrioPipeline._probe_duration_sec(src_mp4)
        if total <= window_sec + 15 or out_mp4 is None:
            return src_mp4, 0
        start_s = max(0.0, min(total - window_sec, peak_sec - (window_sec * 0.35)))
        dur_s = min(window_sec, max(30.0, total - start_s))
        subprocess.run(
            [
                "ffmpeg", "-y", "-ss", f"{start_s:.2f}", "-t", f"{dur_s:.2f}",
                "-i", str(src_mp4),
                "-c", "copy",
                str(out_mp4), "-loglevel", "error",
            ],
            check=True,
        )
        return out_mp4, int(start_s * 1000)

    def _watch_next_lines(self) -> list[str]:
        state = StateStore(self.settings.state_file)
        candidates = state.top_performers(limit=2) or list(reversed(state.data.get("videos", [])))[:2]
        lines: list[str] = []
        for item in candidates:
            vid = item.get("video_id")
            if vid:
                lines.append(f"- {str(item.get('title') or 'GTA 6 Guide')[:60]}: https://youtube.com/watch?v={vid}")
        return lines

    def run_batch(
        self,
        *,
        count: int = 1,
        creator: str = "all",
        video_url_override: str | None = None,
        clip_duration_sec: int = 28,
        upload: bool = False,
    ) -> list[dict]:
        """Find top GTA moments from creators, cut with ClipForge (or FFmpeg fallback), and upload."""
        history = self._load_history()
        used_ids = set(history.get("processed_sources", []))

        if video_url_override:
            vid = video_url_override.split("v=")[-1].split("/shorts/")[-1].split("?")[0][:11]
            candidates = [{
                "video_id": vid or "manual_gta",
                "url": video_url_override,
                "title": "Manual GTA Creator Source",
                "creator_name": "Featured Creator" if creator == "all" else creator,
                "creator_handle": "",
                "creator_key": "default",
                "language": "en",
            }]
        else:
            candidates = fetch_gta_clip_candidates(creator_filter=creator, limit_per_source=10, include_search=True)
            candidates = [c for c in candidates if c["video_id"] not in used_ids] or candidates

        bgm = _pick_comedy_bgm(Path("assets/bgm"))
        watch_next = self._watch_next_lines()
        results: list[dict] = []
        cursor = 0

        for idx in range(max(1, count)):
            chosen = None
            while cursor < len(candidates):
                src = candidates[cursor]
                cursor += 1
                peaks = _fetch_heatmap_peaks(src["url"], max_peaks=2)
                peak_s = peaks[0][0] if peaks else 45.0
                section_dir = self.artifacts_dir / "_tmp_dl"
                section_file = self._download_peak_section(
                    src["url"], src["video_id"], peak_s, window_sec=210.0, out_mp4=section_dir / f"{src['video_id']}.mp4"
                )
                if section_file is not None:
                    local_src = section_file
                    peak_s = 70.0
                else:
                    local_src = self._io_helper._download_to_cache(src["url"], src["video_id"])
                    if not local_src or not local_src.exists():
                        continue
                    peak_s = peaks[0][0] if peaks else max(5.0, NextToppersTrioPipeline._probe_duration_sec(local_src) * 0.25)

                presets = GTA_HOOK_PRESETS.get(src.get("creator_key", ""), GTA_HOOK_PRESETS["default"])
                hook_cfg = presets[(len(history.get("produced_clips", [])) + idx) % len(presets)]

                rendered_info = None
                if self.clipflow.is_available():
                    with tempfile.TemporaryDirectory(prefix="gta_slice_") as td:
                        slice_path, _ = self._extract_peak_window(
                            local_src, peak_s, window_sec=210.0, out_mp4=Path(td) / "window.mp4"
                        )
                        job = self.clipflow.clip_video(
                            file_path=slice_path,
                            title=src["title"][:80],
                            aspect_ratio="9:16",
                            clip_count=1,
                            clip_duration_sec=clip_duration_sec,
                            caption_preset="hormozi-bold",
                            resolution="1080p",
                            provider="gemini",
                            llm_provider="gemini",
                            prompt=(
                                f"Pick the single funniest, loudest, or highest-energy GTA gaming moment from "
                                f"{src['creator_name']}. Start directly on the action or shock hook and end cleanly "
                                f"right after the payoff."
                            ),
                            language=src.get("language", "en"),
                            layout_mode="fit-blur",
                            color_grade="viral-warm",
                            crop_offset_x=0.5,
                            bgm_path=bgm,
                            bgm_volume=0.08 if bgm else 0.0,
                            speed_factor=1.02,
                            top_text=hook_cfg["pill"],
                            top_pill=True,
                            watermark_text=self.watermark,
                            auto_emoji=True,
                            burn_captions=True,
                        )
                        if job and job.get("outputs"):
                            rendered_info = job["outputs"][0]

                if not rendered_info:
                    s_ms, e_ms, _, cx = find_best_face_window(
                        local_src,
                        target_sec=float(clip_duration_sec),
                        preferred_peaks=peaks,
                    )
                    tmp_out = self.artifacts_dir / "_tmp" / f"{src['video_id']}_{idx}.mp4"
                    rendered_info = self._io_helper._standalone_render_short(
                        local_src=local_src,
                        start_ms=s_ms,
                        end_ms=e_ms,
                        face_cx=cx,
                        is_vertical=self._io_helper._is_vertical_video(local_src),
                        hook_pill=hook_cfg["pill"],
                        bgm_path=bgm,
                        out_mp4=tmp_out,
                        speed_factor=1.02,
                    )

                if rendered_info and rendered_info.get("filePath") and Path(rendered_info["filePath"]).exists():
                    chosen = (src, hook_cfg, rendered_info)
                    break

            if not chosen:
                break

            src, hook_cfg, out0 = chosen
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            out_dir = self.artifacts_dir / f"{stamp}_{idx+1}"
            out_dir.mkdir(parents=True, exist_ok=True)
            title = (out0.get("title") or "").strip()
            cname = src["creator_name"]
            if not title or "custom cut" in title.lower():
                title = hook_cfg["title"]
            else:
                if cname.lower() not in title.lower() and src.get("creator_key") != "default":
                    title = f"{cname}: {title}"
                if "gta" not in title.lower():
                    title = f"{title[:52].strip()} | GTA Moment 🔥 #GTA6 #Shorts"
                elif "#shorts" not in title.lower():
                    title = f"{title[:82].strip()} #GTA #Shorts"
            title = title[:98]

            final_mp4 = out_dir / f"{_clip_slug(title)}.mp4"
            final_mp4.write_bytes(Path(out0["filePath"]).read_bytes())

            credit_line = (
                f"Original creator / stream credit: {src['creator_name']} "
                f"({src['creator_handle'] or src['url']})"
            )
            watch_block = ("\n\nWatch next:\n" + "\n".join(watch_next)) if watch_next else ""
            desc = (
                f"{title}\n\n"
                f"Drop a comment: What would you do in this exact GTA moment? "
                f"Subscribe to GTA6Hub for daily GTA 6 secrets, chaos highlights & breakdowns!\n"
                f"{watch_block}\n\n"
                f"{credit_line}\n"
                f"#GTA6 #GTA #GTAV #GamingShorts #{src['creator_name'].replace(' ', '')} #Shorts"
            )
            tags = [
                "GTA 6",
                "GTA V",
                "GTA moments",
                src["creator_name"],
                "GTA6Hub",
                "gaming shorts",
                "funny gaming clips",
                "Rockstar Games",
                "Shorts",
            ]

            record = {
                "source_video_id": src["video_id"],
                "source_url": src["url"],
                "creator": src["creator_name"],
                "title": title,
                "file_path": str(final_mp4),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "uploaded_video_id": None,
                "engine": "clipforge" if self.clipflow.is_available() else "standalone_ffmpeg",
            }

            if upload and Path(self.settings.youtube_token_file).exists():
                up_settings = self.settings.model_copy(
                    update={
                        "enable_uploads": True,
                        "upload_privacy_status": "public",
                        "allow_public_uploads": True,
                    }
                )
                uploader = YouTubeUploader(up_settings)
                plan = VideoPlan(
                    topic=src["title"] or title,
                    angle="Transformative GTA gaming highlight with hook banner and burned captions",
                    format="short",
                    title=title,
                    description=desc,
                    tags=tags,
                    hook=hook_cfg["pill"],
                    script=out0.get("transcript") or title,
                    thumbnail_brief="High-energy neon Vice City gaming reaction thumbnail",
                    thumbnail_text=hook_cfg["pill"][:28],
                )
                first_comment = f"Did {src['creator_name']} survive this or get busted? Rate 1-10 below 👇🔥"
                if watch_next:
                    first_comment += "\n\nWatch next:\n" + "\n".join(watch_next)
                vid_id = uploader.upload(final_mp4, plan, first_comment=first_comment)
                record["uploaded_video_id"] = vid_id
                if vid_id and vid_id != "UPLOAD_LIMIT_EXCEEDED":
                    record["uploaded_url"] = f"https://youtube.com/shorts/{vid_id}"

            (out_dir / "metadata.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
            results.append(record)
            if src["video_id"] not in used_ids:
                history.setdefault("processed_sources", []).append(src["video_id"])
                used_ids.add(src["video_id"])
            history.setdefault("produced_clips", []).append(record)
            self._save_history(history)

        return results
