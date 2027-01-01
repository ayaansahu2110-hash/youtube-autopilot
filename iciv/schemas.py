"""Strict Pydantic schemas for the CurioAxiom ICIV pipeline."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FormatType = Literal["shorts", "long"]
VideoModeType = Literal["25d_stills", "flow_continuous", "cloud_puppet"]
CameraShotType = Literal["wide", "medium", "close-up", "macro", "dutch-angle"]
MotionPresetType = Literal[
    "zoom_in_fast",
    "zoom_out_slow",
    "pan_left",
    "pan_right",
    "impact_shake",
    "static_pop",
]
SfxCueType = Literal["whoosh", "pop", "bass_drop", "riser", "ding", "none"]
FactCategoryType = Literal[
    "science",
    "history",
    "psychology",
    "space",
    "engineering",
    "nature",
    "mathematics",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Stage 1: Idea schemas
# ---------------------------------------------------------------------------


class IdeaScores(BaseModel):
    """Normalized 1-10 scoring breakdown for candidate selection."""

    model_config = ConfigDict(extra="ignore")

    hook_2s_strength: float = Field(
        ..., ge=1.0, le=10.0, description="2-second visual hook strength (1-10)."
    )
    concrete_visualizability: float = Field(
        ...,
        ge=1.0,
        le=10.0,
        description="How concretely and vividly the mechanism can be drawn (1-10).",
    )
    curiosity_gap: float = Field(
        ..., ge=1.0, le=10.0, description="Unresolved tension / why-not-obvious pull (1-10)."
    )
    novelty_vs_history: float = Field(
        ..., ge=1.0, le=10.0, description="Freshness against history/used_topics.json (1-10)."
    )

    @property
    def weighted_total(self) -> float:
        """Weighted total out of 100 (hook & visualizability heavily weighted for Shorts)."""
        return round(
            (
                self.hook_2s_strength * 0.30
                + self.concrete_visualizability * 0.25
                + self.curiosity_gap * 0.25
                + self.novelty_vs_history * 0.20
            )
            * 10.0,
            2,
        )


class IdeaCandidate(BaseModel):
    """A single candidate mind-blowing fact generated in Stage 1."""

    model_config = ConfigDict(extra="ignore")

    candidate_id: int = Field(..., ge=1, le=5)
    title: str = Field(..., min_length=5, max_length=120)
    category: FactCategoryType
    core_fact: str = Field(
        ...,
        min_length=20,
        max_length=600,
        description="Accurate, verifiable core explanation without fluff.",
    )
    opening_hook_line: str = Field(
        ...,
        min_length=10,
        max_length=220,
        description="Mid-hook opening line (no 'Did you know').",
    )
    opening_visual_concept: str = Field(
        ...,
        min_length=10,
        max_length=320,
        description="Exact frame-1 visual phenomenon that stops scrolling in 2 seconds.",
    )
    key_mechanism: str = Field(
        ...,
        min_length=10,
        max_length=400,
        description="Concrete physical/historical/psychological mechanism to visualize.",
    )
    why_mind_blowing: str = Field(..., min_length=10, max_length=300)
    suggested_sources: list[str] = Field(
        default_factory=list,
        description="Authoritative institutions/papers that document this fact (e.g. NASA, NOAA, NIST).",
    )
    scores: IdeaScores
    total_score: float = Field(default=0.0, ge=0.0, le=100.0)
    novelty_notes: str = Field(default="")

    @model_validator(mode="after")
    def _sync_total_score(self) -> "IdeaCandidate":
        self.total_score = self.scores.weighted_total
        return self


class IdeaSpec(BaseModel):
    """Persisted output artifact for Stage 1 (`runs/<run_id>/idea.json`)."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    format: FormatType = "shorts"
    created_at: str = Field(default_factory=_utc_now_iso)
    model_used: str = ""
    dry_run: bool = False
    history_topics_checked: int = 0
    candidates: list[IdeaCandidate] = Field(..., min_length=5, max_length=5)
    winner_candidate_id: int = Field(..., ge=1, le=5)
    winner: IdeaCandidate
    selection_rationale: str = Field(..., min_length=10)

    @model_validator(mode="after")
    def _verify_winner_matches(self) -> "IdeaSpec":
        match = next(
            (c for c in self.candidates if c.candidate_id == self.winner_candidate_id),
            None,
        )
        if match is None:
            raise ValueError(
                f"winner_candidate_id={self.winner_candidate_id} not found in candidates."
            )
        return self


# ---------------------------------------------------------------------------
# Stage 2: Concept / Storyboard schemas
# ---------------------------------------------------------------------------


class SceneSpec(BaseModel):
    """Ultra-detailed specification for one micro-scene."""

    model_config = ConfigDict(extra="ignore")

    scene_id: int = Field(..., ge=1)
    spoken_line: str = Field(..., min_length=3, max_length=400)
    estimated_duration_sec: float = Field(..., ge=1.0, le=12.0)
    fact_visual_anchor: str = Field(
        ...,
        min_length=5,
        max_length=300,
        description="Exact concrete object or phenomenon being described—never generic stock concepts.",
    )
    character_action: str = Field(..., min_length=5, max_length=260)
    character_expression: str = Field(..., min_length=3, max_length=160)
    camera_shot: CameraShotType
    motion_preset: MotionPresetType
    sfx_cue: SfxCueType
    image_prompt: str = Field(
        ...,
        min_length=30,
        max_length=1800,
        description="Complete image prompt synthesized from scene + character_bible.json.",
    )


class FlowClipSpec(BaseModel):
    """One continuous lip-synced Google Flow (Veo 3.1 Lite) video clip specification."""

    model_config = ConfigDict(extra="ignore")

    clip_id: int = Field(..., ge=1, le=20)
    filename: str = Field(..., min_length=5, max_length=64)
    target_duration_sec: float = Field(default=8.0, ge=4.0, le=12.0)
    spoken_dialogue: str = Field(..., min_length=10, max_length=500)
    fact_visual_anchor: str = Field(..., min_length=5, max_length=600)
    camera_motion: str = Field(..., min_length=5, max_length=400)
    environmental_action: str = Field(..., min_length=5, max_length=500)
    bridge_end_pose: str = Field(..., min_length=5, max_length=500)
    sfx_cue: SfxCueType = "none"
    start_frame_source: str = ""
    flow_prompt: str = Field(..., min_length=40, max_length=3200)


class StoryboardSpec(BaseModel):
    """Persisted output artifact for Stage 2 (`runs/<run_id>/storyboard.json`)."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    format: FormatType = "shorts"
    video_mode: VideoModeType = "25d_stills"
    aspect_ratio: Literal["9:16", "16:9"] = "9:16"
    created_at: str = Field(default_factory=_utc_now_iso)
    model_used: str = ""
    dry_run: bool = False

    idea_title: str = Field(..., min_length=5, max_length=140)
    youtube_title: str = Field(..., min_length=5, max_length=100)
    description: str = Field(..., min_length=20, max_length=5000)
    tags: list[str] = Field(default_factory=list)
    character_id: str = "axiom_v3"
    voice_profile: str = ""

    target_duration_min_sec: float = 45.0
    target_duration_max_sec: float = 58.0
    estimated_total_duration_sec: float = Field(..., ge=10.0, le=1200.0)
    full_script: str = Field(..., min_length=40)
    scenes: list[SceneSpec] = Field(..., min_length=1)
    flow_clips: list[FlowClipSpec] = Field(default_factory=list)

    @field_validator("aspect_ratio", mode="before")
    @classmethod
    def _normalize_aspect_ratio(cls, value: Any) -> str:
        return str(value or "9:16").strip()

    @model_validator(mode="after")
    def _validate_contract(self) -> "StoryboardSpec":
        expected_ratio = "9:16" if self.format == "shorts" else "16:9"
        if self.aspect_ratio != expected_ratio:
            raise ValueError(
                f"aspect_ratio '{self.aspect_ratio}' does not match format '{self.format}' (expected {expected_ratio})."
            )
        ids = [s.scene_id for s in self.scenes]
        if ids != list(range(1, len(self.scenes) + 1)):
            raise ValueError(
                f"scene_id values must be sequential 1..{len(self.scenes)}, got {ids}."
            )
        self.estimated_total_duration_sec = round(
            sum(s.estimated_duration_sec for s in self.scenes), 2
        )
        return self


# ---------------------------------------------------------------------------
# Stage 3 & Stage 3b: Image generation + Vision QC schemas
# ---------------------------------------------------------------------------


class SceneQCScores(BaseModel):
    """Gemini Vision QC scores (1-10) for a single generated scene image."""

    model_config = ConfigDict(extra="ignore")

    character_consistency: int = Field(..., ge=1, le=10)
    fact_match: int = Field(..., ge=1, le=10)
    text_watermark_absence: int = Field(..., ge=1, le=10)
    visual_appeal: int = Field(..., ge=1, le=10)

    @property
    def min_score(self) -> int:
        return min(
            self.character_consistency,
            self.fact_match,
            self.text_watermark_absence,
            self.visual_appeal,
        )

    @property
    def average_score(self) -> float:
        return round(
            (
                self.character_consistency
                + self.fact_match
                + self.text_watermark_absence
                + self.visual_appeal
            )
            / 4.0,
            2,
        )


class SceneQCResult(BaseModel):
    """Outcome of running Gemini Vision QC (and any corrective retries) on a scene."""

    model_config = ConfigDict(extra="ignore")

    scene_id: int = Field(..., ge=1)
    attempt: int = Field(..., ge=1)
    image_path: str
    scores: SceneQCScores
    passed: bool
    issues: list[str] = Field(default_factory=list)
    corrective_notes: str = ""
    rewritten_prompt: str | None = None
    model_used: str = ""
    checked_at: str = Field(default_factory=_utc_now_iso)


class SceneAssetRecord(BaseModel):
    """Generated scene asset metadata saved to `runs/<run_id>/images_manifest.json`."""

    model_config = ConfigDict(extra="ignore")

    scene_id: int = Field(..., ge=1)
    image_path: str
    prompt_used: str
    model_used: str = ""
    attempts: int = 1
    qc_passed: bool | None = None
    qc_scores: SceneQCScores | None = None
    qc_notes: str = ""
    generated_at: str = Field(default_factory=_utc_now_iso)


class ImagesManifest(BaseModel):
    """Container written by Stage 3 and updated by Stage 3b."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    format: FormatType = "shorts"
    aspect_ratio: Literal["9:16", "16:9"] = "9:16"
    character_sheet_path: str
    updated_at: str = Field(default_factory=_utc_now_iso)
    scenes: list[SceneAssetRecord] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Stage 4: Render manifest
# ---------------------------------------------------------------------------


class RenderManifest(BaseModel):
    """Output contract for Stage 4 (`runs/<run_id>/render_manifest.json`)."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    format: FormatType = "shorts"
    aspect_ratio: Literal["9:16", "16:9"] = "9:16"
    resolution: str = "1080x1920"
    fps: int = 30
    # Retain read compatibility with manifests from the original engine hook.
    status: Literal["prepared", "completed", "failed", "pending_engine", "rendered"] = "prepared"
    storyboard_path: str
    images_manifest_path: str
    scene_image_paths: list[str] = Field(default_factory=list)
    voice_path: str | None = None
    captions_path: str | None = None
    output_video_path: str
    temp_work_dir: str
    duration_sec: float | None = None
    loudness_lufs: float | None = None
    whisper_words: int | None = None
    whisper_aligned_words: int | None = None
    scene_durations_ms: list[float] = Field(default_factory=list)
    engine_name: str = "local_2_5d"
    notes: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now_iso)


# ---------------------------------------------------------------------------
# Stage 5: Packaging & Upload Bridge schemas
# ---------------------------------------------------------------------------

PrivacyStatusType = Literal["private", "unlisted", "public"]


class TitleCandidate(BaseModel):
    """One scored YouTube title candidate generated in Stage 5."""

    model_config = ConfigDict(extra="ignore")

    title: str = Field(..., min_length=5, max_length=100)
    curiosity_score: float = Field(..., ge=1.0, le=10.0)
    char_count: int = Field(default=0, ge=0, le=100)
    rationale: str = Field(default="")

    @model_validator(mode="after")
    def _sync_char_count(self) -> "TitleCandidate":
        self.title = " ".join(self.title.split())
        self.char_count = len(self.title)
        return self


class PackagingSpec(BaseModel):
    """Persisted output artifact for Stage 5 packaging (`runs/<run_id>/packaging.json`)."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    video_format: FormatType = "shorts"
    title_candidates: list[TitleCandidate] = Field(..., min_length=5, max_length=5)
    selected_title: str = Field(..., min_length=5, max_length=55)
    thumbnail_hook_text: str = Field(..., min_length=2, max_length=40)
    thumbnail_prompt: str = Field(..., min_length=20, max_length=1800)
    description: str = Field(..., min_length=20, max_length=5000)
    tags: list[str] = Field(..., min_length=1, max_length=15)
    pinned_comment: str = Field(..., min_length=10, max_length=1000)
    category_id: str = "28"
    thumbnail_16x9_path: str | None = None
    cover_9x16_path: str | None = None
    thumbnail_qc_score: float | None = Field(default=None, ge=1.0, le=10.0)
    thumbnail_qc_min_score: int | None = Field(default=None, ge=1, le=10)
    thumbnail_fact_accuracy: int | None = Field(default=None, ge=1, le=10)
    thumbnail_qc_notes: str = ""
    thumbnail_model_used: str = ""
    metadata_model_used: str = ""
    created_at: str = Field(default_factory=_utc_now_iso)


class UploadReceipt(BaseModel):
    """Persisted output artifact for Stage 5 upload (`runs/<run_id>/upload_receipt.json`)."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    video_id: str
    video_url: str
    privacy_status: PrivacyStatusType
    thumbnail_applied: bool = False
    thumbnail_note: str = ""
    comment_posted: bool = False
    pinned_comment_text: str = ""
    comment_note: str = ""
    publish_at_utc: str | None = None
    uploaded_at: str = Field(default_factory=_utc_now_iso)
    synced_histories: list[str] = Field(default_factory=list)
