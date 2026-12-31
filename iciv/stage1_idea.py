"""Stage 1 (Idea): Generate, score, deduplicate, and select the #1 mind-blowing fact."""

from __future__ import annotations

import logging
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from iciv.analytics_sync import load_learning_context
from iciv.config import ICIVSettings, get_settings
from iciv.gemini_client import GeminiClient
from iciv.history import append_used_topic, load_used_topics, similarity_against_history
from iciv.schemas import FormatType, IdeaCandidate, IdeaSpec

logger = logging.getLogger(__name__)


class _IdeaBatchResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    candidates: list[IdeaCandidate] = Field(..., min_length=5, max_length=5)
    selection_rationale: str = Field(..., min_length=15)


_SYSTEM_INSTRUCTION = (
    "You are the Lead Viral Science & History Editor for CurioAxiom, a high-retention YouTube "
    "explainer channel. You reject clichés, textbook facts, and topics already covered by the "
    "channel. You obsess over mind-blowing, lesser-known, factually verified science, history, "
    "and psychology phenomena that have an unmistakable physical visual anchor in the very first "
    "two seconds. Zero clickbait lies, zero generic intros."
)


def _build_idea_prompt(
    *,
    used_topics: list[str],
    video_format: FormatType,
    topic_hint: str | None = None,
    learning_context: dict | None = None,
) -> str:
    recent_history = used_topics[-120:]
    history_block = "\n".join(f"- {t}" for t in recent_history) if recent_history else "(empty)"
    hint_line = (
        f"Optional editorial domain/angle hint: {topic_hint}\n"
        if topic_hint
        else "Mix domains freely across lesser-known science, history, psychology, space, engineering, and nature.\n"
    )
    learning_block = ""
    if learning_context and learning_context.get("summary_for_llm"):
        learning_block = (
            "\nCLOSED-LOOP CHANNEL PERFORMANCE FEEDBACK (use to bias sub-topics, curiosity structures, and scoring—NEVER repeat past topics):\n"
            f"{learning_context['summary_for_llm']}\n"
        )
    format_guidance = (
        "Target format: 45-58 second YouTube Short (9:16). Must hook visually within 2 seconds."
        if video_format == "shorts"
        else "Target format: 16:9 Long-form deep dive (6-8 min). Needs a striking hook AND layered mechanisms."
    )
    return (
        f"{format_guidance}\n"
        f"{hint_line}"
        f"{learning_block}\n"
        "Generate EXACTLY 5 candidate mind-blowing, lesser-known, REAL and verifiable facts "
        "(science, history, psychology, engineering, or space).\n\n"
        "Strict rules:\n"
        "1. NO generic/overused facts (no 'lightning is hotter than the sun', 'bananas are radioactive', "
        "'octopuses have three hearts', 'Cleopatra lived closer to the iPhone', 'honey never spoils', "
        "'why airplane windows are round', 'why the ocean is salty').\n"
        "2. NO overlap or paraphrased repeats of ANY topic in ALREADY_USED_TOPICS below.\n"
        "3. Every `opening_hook_line` must start MID-HOOK (no 'Did you know', no 'Have you ever wondered', "
        "no 'What if I told you').\n"
        "4. Every `opening_visual_concept` must describe a CONCRETE, drawable physical object or dramatic "
        "action—never abstract words like 'concept of time' or 'mystery of the mind'.\n"
        "5. Provide honest, calibrated 1-10 scores for each candidate on:\n"
        "   - hook_2s_strength: Would a scrolling viewer freeze on frame 1?\n"
        "   - concrete_visualizability: Can an illustrator draw the exact mechanism vividly without text?\n"
        "   - curiosity_gap: Does the opening create an urgent unanswered tension?\n"
        "   - novelty_vs_history: How fresh and completely distinct is this from ALREADY_USED_TOPICS?\n"
        "6. Number `candidate_id` strictly 1 through 5. Provide realistic `suggested_sources` "
        "(e.g., NASA, NOAA, NIST, Smithsonian, peer-reviewed journals).\n\n"
        f"ALREADY_USED_TOPICS ({len(recent_history)} items):\n{history_block}\n"
    )


def _apply_local_novelty_audit(
    candidates: list[IdeaCandidate],
    used_topics: list[str],
) -> list[IdeaCandidate]:
    """Cross-check LLM novelty claims locally against history/used_topics.json."""
    audited: list[IdeaCandidate] = []
    for cand in candidates:
        sim, match = similarity_against_history(cand.title, used_topics)
        scores = cand.scores.model_copy()
        notes = cand.novelty_notes.strip()

        if sim >= 0.72:
            capped = min(scores.novelty_vs_history, 2.0)
            scores = scores.model_copy(update={"novelty_vs_history": capped})
            notes = f"HIGH OVERLAP ({sim:.2f}) with '{match}'. {notes}".strip()
        elif sim >= 0.50:
            capped = min(scores.novelty_vs_history, 5.5)
            scores = scores.model_copy(update={"novelty_vs_history": capped})
            notes = f"Moderate similarity ({sim:.2f}) with '{match}'. {notes}".strip()
        elif not notes:
            notes = f"Verified fresh (max similarity {sim:.2f})."

        audited.append(
            cand.model_copy(
                update={
                    "scores": scores,
                    "total_score": scores.weighted_total,
                    "novelty_notes": notes,
                }
            )
        )
    return audited


def run_stage1_idea(
    run_id: str,
    *,
    video_format: FormatType = "shorts",
    topic_hint: str | None = None,
    dry_run: bool = False,
    record_history: bool | None = None,
    settings: ICIVSettings | None = None,
    client: GeminiClient | None = None,
) -> IdeaSpec:
    """Execute Stage 1 and persist `runs/<run_id>/idea.json`."""
    cfg = settings or get_settings()
    used_topics = load_used_topics(cfg)
    learning_context = load_learning_context(cfg)
    gemini = client or GeminiClient(cfg)

    prompt = _build_idea_prompt(
        used_topics=used_topics,
        video_format=video_format,
        topic_hint=topic_hint,
        learning_context=learning_context,
    )
    logger.info(
        "[Stage 1] Generating 5 candidates for run_id=%s (format=%s, history=%d topics, learning_ctx=%s)...",
        run_id,
        video_format,
        len(used_topics),
        bool(learning_context),
    )
    batch, model_used = gemini.generate_structured(
        prompt=prompt,
        response_schema=_IdeaBatchResponse,
        system_instruction=_SYSTEM_INSTRUCTION,
        temperature=0.85,
    )

    audited_candidates = _apply_local_novelty_audit(batch.candidates, used_topics)
    # Normalize candidate_ids 1..5 in case the model shuffled them.
    normalized: list[IdeaCandidate] = [
        cand.model_copy(update={"candidate_id": idx})
        for idx, cand in enumerate(audited_candidates, start=1)
    ]

    # Deterministically pick the #1 winner by audited weighted total (tie-break: hook_2s_strength).
    winner = max(
        normalized,
        key=lambda c: (c.total_score, c.scores.hook_2s_strength, c.scores.concrete_visualizability),
    )

    rationale = (
        f"Selected candidate #{winner.candidate_id} '{winner.title}' "
        f"(weighted score {winner.total_score:.2f}/100: hook={winner.scores.hook_2s_strength}, "
        f"visual={winner.scores.concrete_visualizability}, gap={winner.scores.curiosity_gap}, "
        f"novelty={winner.scores.novelty_vs_history}). {batch.selection_rationale}"
    )

    spec = IdeaSpec(
        run_id=run_id,
        format=video_format,
        model_used=model_used,
        dry_run=dry_run,
        history_topics_checked=len(used_topics),
        candidates=normalized,
        winner_candidate_id=winner.candidate_id,
        winner=winner,
        selection_rationale=rationale,
    )

    out_path = cfg.run_dir(run_id) / "idea.json"
    out_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")
    logger.info("[Stage 1] Winner saved to %s -> '%s' (%.2f/100)", out_path, winner.title, winner.total_score)

    should_record = (not dry_run) if record_history is None else record_history
    if should_record:
        append_used_topic(winner.title, run_id=run_id, video_format=video_format, settings=cfg)
        logger.info("[Stage 1] Recorded '%s' in %s", winner.title, cfg.used_topics_path)

    return spec


def load_idea(run_id: str, settings: ICIVSettings | None = None) -> IdeaSpec:
    """Load `runs/<run_id>/idea.json`."""
    cfg = settings or get_settings()
    path: Path = cfg.run_dir(run_id) / "idea.json"
    if not path.exists():
        raise FileNotFoundError(f"Stage 1 artifact not found: {path}. Run --stage idea first.")
    return IdeaSpec.model_validate_json(path.read_text(encoding="utf-8"))
