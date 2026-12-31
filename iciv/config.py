"""Centralized configuration, path resolution, and TEMP_WORK_DIR management for ICIV."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent

# Load .env once from repo root without overriding explicit shell env vars.
load_dotenv(REPO_ROOT / ".env", override=False)


def configure_temp_work_dir(temp_dir: str | Path | None = None) -> Path:
    """Route Python temporary files to TEMP_WORK_DIR (never bloating C: by default)."""
    raw = temp_dir or os.environ.get("TEMP_WORK_DIR")
    if raw:
        resolved = Path(raw).expanduser().resolve()
    else:
        # Default inside repo drive rather than C:\Users\...\AppData\Local\Temp.
        resolved = (REPO_ROOT / ".temp_work").resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP_WORK_DIR"] = str(resolved)
    os.environ["TMPDIR"] = str(resolved)
    os.environ["TEMP"] = str(resolved)
    os.environ["TMP"] = str(resolved)
    tempfile.tempdir = str(resolved)
    return resolved


@dataclass(frozen=True)
class ICIVSettings:
    """Runtime settings for the ICIV pipeline, isolated from legacy autopilot state."""

    repo_root: Path = REPO_ROOT
    runs_dir: Path = field(default_factory=lambda: REPO_ROOT / "runs")
    config_dir: Path = field(default_factory=lambda: REPO_ROOT / "config")
    assets_dir: Path = field(default_factory=lambda: REPO_ROOT / "assets")
    history_dir: Path = field(default_factory=lambda: REPO_ROOT / "history")
    temp_work_dir: Path = field(default_factory=configure_temp_work_dir)
    preview: bool = False
    keep_temp: bool = False
    image_provider: str = field(default_factory=lambda: os.getenv("ICIV_IMAGE_PROVIDER", "auto"))
    grid_mode: str = field(default_factory=lambda: os.getenv("ICIV_GRID_MODE", "auto"))
    tts_voice: str = field(default_factory=lambda: os.getenv("ICIV_TTS_VOICE", "en-US-AndrewNeural"))
    tts_rate: str = field(default_factory=lambda: os.getenv("ICIV_TTS_RATE", "+8%"))
    whisper_model: str = field(default_factory=lambda: os.getenv("ICIV_WHISPER_MODEL", "base.en"))

    character_bible_path: Path = field(
        default_factory=lambda: REPO_ROOT / "config" / "character_bible.json"
    )
    character_sheet_path: Path = field(
        default_factory=lambda: REPO_ROOT / "assets" / "character_sheet.png"
    )
    used_topics_path: Path = field(
        default_factory=lambda: REPO_ROOT / "history" / "used_topics.json"
    )
    legacy_history_path: Path = field(
        default_factory=lambda: REPO_ROOT / "state" / "curioaxiom" / "history.json"
    )
    learning_file_path: Path = field(
        default_factory=lambda: REPO_ROOT / "state" / "curioaxiom" / "learning.json"
    )

    gemini_api_key: str | None = field(default_factory=lambda: os.environ.get("GEMINI_API_KEY"))

    # Verified live on this workspace's Gemini API key (with graceful fallbacks).
    text_models: tuple[str, ...] = field(
        default_factory=lambda: _env_model_chain(
            "ICIV_TEXT_MODEL",
            (
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3.7-flash",
                os.environ.get("GEMINI_MODEL", "gemini-flash-latest").removeprefix("models/"),
                "gemini-3.5-flash",
            ),
        )
    )
    vision_models: tuple[str, ...] = field(
        default_factory=lambda: _env_model_chain(
            "ICIV_VISION_MODEL",
            (
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3.7-flash",
                os.environ.get("GEMINI_MODEL", "gemini-flash-latest").removeprefix("models/"),
                "gemini-3.5-flash",
            ),
        )
    )
    image_models: tuple[str, ...] = field(
        default_factory=lambda: _env_model_chain(
            "ICIV_IMAGE_MODEL",
            (
                "gemini-3.1-flash-image",
                "gemini-3.1-flash-image-preview",
                "gemini-3-pro-image",
                "gemini-2.5-flash-image",
            ),
        )
    )

    # Vision QC thresholds, retry budget, and image API quota guard.
    qc_min_score: int = field(default_factory=lambda: int(os.environ.get("ICIV_QC_MIN_SCORE", "7")))
    qc_max_retries: int = field(default_factory=lambda: int(os.environ.get("ICIV_QC_MAX_RETRIES", "2")))
    image_delay_sec: float = field(
        default_factory=lambda: max(0.0, float(os.environ.get("ICIV_IMAGE_DELAY_SEC", "2.0")))
    )

    def run_dir(self, run_id: str) -> Path:
        """Return and ensure `runs/<run_id>/` exists."""
        target = self.runs_dir / run_id
        target.mkdir(parents=True, exist_ok=True)
        return target

    def scenes_dir(self, run_id: str) -> Path:
        """Return and ensure `runs/<run_id>/scenes/` exists."""
        target = self.run_dir(run_id) / "scenes"
        target.mkdir(parents=True, exist_ok=True)
        return target

    def run_temp_dir(self, run_id: str) -> Path:
        """Return a scratch temp dir under TEMP_WORK_DIR scoped to a run_id."""
        target = self.temp_work_dir / "iciv" / run_id
        target.mkdir(parents=True, exist_ok=True)
        return target

    def require_gemini_key(self) -> str:
        if not self.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured in .env or environment variables."
            )
        return self.gemini_api_key


def _env_model_chain(env_var: str, defaults: tuple[str, ...]) -> tuple[str, ...]:
    override = os.environ.get(env_var, "").strip().removeprefix("models/")
    ordered = [m for m in (override, *defaults) if m]
    return tuple(dict.fromkeys(ordered))


def get_settings() -> ICIVSettings:
    """Build a fresh ICIVSettings snapshot and configure TEMP_WORK_DIR."""
    return ICIVSettings()
