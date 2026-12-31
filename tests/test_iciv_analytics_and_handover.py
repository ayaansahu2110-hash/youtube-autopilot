"""Tests for closed-loop analytics sync, prompt injection, and autopilot handover manifest."""

from __future__ import annotations

import json
from pathlib import Path

from iciv.analytics_sync import build_learning_context, load_learning_context
from iciv.config import ICIVSettings
from iciv.handover import write_autopilot_handover
from iciv.image_providers.batch_drop import BatchDropProvider, Job
from iciv.schemas import IdeaCandidate, IdeaScores, IdeaSpec
from iciv.stage1_idea import _build_idea_prompt
from iciv.stage2_concept import _build_storyboard_prompt


def _sample_learning() -> dict:
    return {
        "generated_at": "2026-12-31T00:00:00+00:00",
        "own_analytics": [
            {
                "title": "Why Bridges Must Sway",
                "format": "short",
                "metrics": {"views": 1050, "likes": 8, "comments": 1, "averageViewPercentage": 137.4},
            },
            {
                "title": "Why Aerogel Defies Heat",
                "format": "short",
                "metrics": {"views": 1060, "likes": 9, "comments": 0, "averageViewPercentage": 53.5},
            },
            {
                "title": "The 2,000-Year-Old Analog Computer",
                "format": "short",
                "metrics": {"views": 1114, "likes": 17, "comments": 0, "averageViewPercentage": 58.2},
            },
            {
                "title": "Why Roman Concrete Gets Stronger Underwater",
                "format": "short",
                "metrics": {"views": 554, "likes": 2, "comments": 1, "averageViewPercentage": 136.5},
            },
            {
                "title": "The Boiling Ice Paradox",
                "format": "short",
                "metrics": {"views": 1223, "likes": 13, "comments": 0, "averageViewPercentage": 50.8},
            },
            {
                "title": "Why Prime Numbers Keep Your Money Safe",
                "format": "short",
                "metrics": {"views": 118, "likes": 1, "comments": 0, "averageViewPercentage": 34.8},
            },
            {
                "title": "Why Saturn's Moon Has Lakes of Liquid Gas",
                "format": "short",
                "metrics": {"views": 60, "likes": 1, "comments": 0, "averageViewPercentage": 51.3},
            },
            {
                "title": "Why Venus Spins Backwards",
                "format": "short",
                "metrics": {"views": 85, "likes": 1, "comments": 0, "averageViewPercentage": 415.8},
            },
            {
                "title": "The Proof That Broke Math",
                "format": "short",
                "metrics": {"views": 326, "likes": 2, "comments": 0, "averageViewPercentage": 60.2},
            },
            {
                "title": "Why Qin's Bronze Weapons Never Rust",
                "format": "short",
                "metrics": {"views": 375, "likes": 1, "comments": 0, "averageViewPercentage": 55.8},
            },
        ],
    }


def _sample_idea() -> IdeaSpec:
    cand = IdeaCandidate(
        candidate_id=1,
        title="Why Glass Shatters at Mach Speed",
        category="science",
        core_fact="A Prince Rupert's Drop holds massive compressive surface stress that explodes when its tail snaps.",
        opening_hook_line="A hydraulic press cannot crack this glass bulb, but snapping its tail vaporizes it.",
        opening_visual_concept="A glowing glass teardrop exploding into glittering dust in slow motion.",
        key_mechanism="Surface compression vs internal tensile stress wave propagation.",
        why_mind_blowing="One end is nearly indestructible while the other is an instant self-destruct trigger.",
        suggested_sources=["University of Cambridge"],
        scores=IdeaScores(
            hook_2s_strength=9,
            concrete_visualizability=9,
            curiosity_gap=9,
            novelty_vs_history=9,
        ),
    )
    cands = [cand.model_copy(update={"candidate_id": i}) for i in range(1, 6)]
    return IdeaSpec(
        run_id="unit_test",
        candidates=cands,
        winner_candidate_id=1,
        winner=cands[0],
        selection_rationale="Top visual contradiction for testing.",
    )


def test_build_learning_context_ranks_top_and_bottom_safely() -> None:
    ctx = build_learning_context(_sample_learning(), source="unit_test")
    assert len(ctx["top_5"]) == 5
    assert len(ctx["bottom_5"]) == 5
    top_titles = {e["title"] for e in ctx["top_5"]}
    bottom_titles = {e["title"] for e in ctx["bottom_5"]}
    assert "The Boiling Ice Paradox" in top_titles
    # 85-view loop spike must NOT outrank 1,000+ view winners.
    assert "Why Venus Spins Backwards" not in top_titles
    assert "Why Saturn's Moon Has Lakes of Liquid Gas" in bottom_titles
    assert ctx["summary_for_llm"]


def test_load_learning_context_gracefully_returns_none_when_missing(tmp_path: Path) -> None:
    cfg = ICIVSettings(learning_file_path=tmp_path / "missing_learning.json")
    assert load_learning_context(cfg) is None


def test_stage1_and_stage2_prompts_inject_learning_context() -> None:
    ctx = build_learning_context(_sample_learning(), source="unit_test")
    p1 = _build_idea_prompt(
        used_topics=["Why is the Ocean Salty?"],
        video_format="shorts",
        learning_context=ctx,
    )
    assert "PROVEN TOP PERFORMERS ON CURIOAXIOM" in p1
    assert "The Boiling Ice Paradox" in p1

    bible = json.loads(Path("config/character_bible.json").read_text(encoding="utf-8"))
    p2 = _build_storyboard_prompt(
        _sample_idea(), bible, "shorts", learning_context=ctx
    )
    assert "PROVEN 2-SECOND HOOK PHRASING PATTERNS" in p2


def test_write_autopilot_handover_manifest(tmp_path: Path) -> None:
    cfg = ICIVSettings(runs_dir=tmp_path / "runs")
    run_dir = cfg.run_dir("demo_01")
    queue = BatchDropProvider(run_dir)
    queue.jobs["scene_01.png"] = Job(
        filename="scene_01.png",
        scene_ids=[1],
        aspect_ratio="9:16",
        prompt="Hook scene prompt",
        kind="scene",
    )
    queue.jobs["thumbnail_raw.png"] = Job(
        filename="thumbnail_raw.png",
        scene_ids=[],
        aspect_ratio="16:9",
        prompt="Thumbnail prompt",
        kind="thumbnail",
    )
    queue.save(cfg.character_sheet_path)

    handover_path = write_autopilot_handover(
        "demo_01",
        video_format="shorts",
        video_mode="25d_stills",
        privacy="unlisted",
        image_provider="batch_drop",
        settings=cfg,
    )
    payload = json.loads(handover_path.read_text(encoding="utf-8"))
    assert payload["run_id"] == "demo_01"
    assert payload["pending_job_count"] == 2
    assert {j["filename"] for j in payload["jobs"]} == {"scene_01.png", "thumbnail_raw.png"}
    assert "scripts/run_curioaxiom_iciv.ps1" in payload["resume_command"]
