"""Stage 2 (Concept): Turn winning IdeaSpec + character_bible.json into StoryboardSpec JSON."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from iciv.analytics_sync import load_learning_context
from iciv.character import format_character_style_lock, load_character_bible
from iciv.config import ICIVSettings, get_settings
from iciv.gemini_client import GeminiClient
from iciv.schemas import (
    FlowClipSpec,
    FormatType,
    IdeaSpec,
    SceneSpec,
    SfxCueType,
    StoryboardSpec,
    VideoModeType,
)
from iciv.stage1_idea import load_idea

DEFAULT_VOICE_PROFILE = (
    "energetic, curious young adult male science host, crisp clear neutral voice, "
    "natural conversational pacing, clean studio dialogue, zero background music"
)

logger = logging.getLogger(__name__)

_BANNED_INTRO_PATTERNS = (
    r"^\s*did\s+you\s+know\b",
    r"^\s*have\s+you\s+ever\s+wondered\b",
    r"^\s*what\s+if\s+i\s+told\s+you\b",
    r"^\s*in\s+this\s+video\b",
    r"^\s*today\s+we(?:'re|\s+are|\s+will)\b",
    r"^\s*welcome\s+back\b",
    r"^\s*hey\s+(?:guys|everyone)\b",
    r"^\s*fun\s+fact\b",
)


class _StoryboardLLMResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    youtube_title: str = Field(..., min_length=5, max_length=100)
    description: str = Field(..., min_length=25, max_length=4500)
    tags: list[str] = Field(..., min_length=4, max_length=15)
    scenes: list[SceneSpec] = Field(..., min_length=1, max_length=60)


class _FlowClipLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")

    clip_id: int = Field(..., ge=1, le=12)
    target_duration_sec: float = Field(default=8.0, ge=6.0, le=8.0)
    spoken_dialogue: str = Field(..., min_length=10, max_length=500)
    fact_visual_anchor: str = Field(..., min_length=5, max_length=600)
    camera_motion: str = Field(..., min_length=5, max_length=400)
    environmental_action: str = Field(..., min_length=5, max_length=500)
    bridge_end_pose: str = Field(..., min_length=5, max_length=500)
    sfx_cue: SfxCueType = "none"
    setting_and_lighting: str = Field(default="", max_length=600)


class _FlowStoryboardLLMResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    youtube_title: str = Field(..., min_length=5, max_length=100)
    description: str = Field(..., min_length=25, max_length=4500)
    tags: list[str] = Field(..., min_length=4, max_length=15)
    clips: list[_FlowClipLLM] = Field(..., min_length=5, max_length=5)


_SYSTEM_INSTRUCTION = (
    "You are a World-Class YouTube Shorts Director & Visual Storyboard Architect for CurioAxiom. "
    "You write razor-tight, conversational, mid-hook scripts with zero fluff and zero generic intros. "
    "Every 2.5 to 3.5 seconds cuts to a vivid, concrete visual phenomenon starring the mascot Axiom. "
    "You strictly enforce character consistency from the Character Bible and NEVER ask the image "
    "generator to render text, letters, numbers, labels, or watermarks."
)


def _format_targets(video_format: FormatType) -> dict[str, Any]:
    if video_format == "shorts":
        return {
            "aspect_ratio": "9:16",
            "duration_min": 45.0,
            "duration_max": 58.0,
            "scenes_min": 14,
            "scenes_max": 18,
            "words_target": "125-155",
            "scene_avg": "2.5-3.5 seconds",
        }
    return {
        "aspect_ratio": "16:9",
        "duration_min": 180.0,
        "duration_max": 480.0,
        "scenes_min": 28,
        "scenes_max": 42,
        "words_target": "500-950",
        "scene_avg": "6.0-10.0 seconds",
    }


def _build_storyboard_prompt(
    idea: IdeaSpec,
    bible: dict[str, Any],
    video_format: FormatType,
    repair_issues: list[str] | None = None,
    learning_context: dict[str, Any] | None = None,
    *,
    cloud_puppet: bool = False,
) -> str:
    t = _format_targets(video_format)
    style_lock = (
        "CHARACTER NOTE (CLOUD PUPPET MODE):\n"
        "- Axiom himself is animated LIVE in the foreground using his reusable talking puppet rig.\n"
        "- Therefore, EVERY `image_prompt` MUST depict ONLY the concrete scientific/historical "
        "phenomenon, apparatus, place, or diagram-free visual metaphor — DO NOT draw Axiom inside `image_prompt`!\n"
        "- Set `character_expression` using one of these exact moods so the live rig picks the best pose: "
        "'shocked', 'curious', 'explaining', or 'smirk'.\n"
        if cloud_puppet
        else format_character_style_lock(bible)
    )
    w = idea.winner
    repair_block = ""
    if repair_issues:
        bullets = "\n".join(f"- {issue}" for issue in repair_issues)
        repair_block = f"\nFIX THESE CONTRACT VIOLATIONS FROM THE PREVIOUS DRAFT:\n{bullets}\n"

    hook_learning_block = ""
    if learning_context:
        patterns = learning_context.get("winning_hook_patterns") or []
        top_titles = [e.get("title", "") for e in (learning_context.get("top_5") or [])[:3] if e.get("title")]
        if patterns or top_titles:
            hook_learning_block = (
                "\nPROVEN 2-SECOND HOOK PHRASING PATTERNS FROM CURIOAXIOM ANALYTICS:\n"
                + (f"- Structures: {'; '.join(patterns)}\n" if patterns else "")
                + (f"- Top viewer hooks for tone/pacing inspiration (do NOT copy topic): {', '.join(top_titles)}\n" if top_titles else "")
                + "- Apply this contradiction-first tension immediately inside Scene 1's first 1.5 seconds.\n"
            )

    return (
        f"Create a complete, production-ready {video_format.upper()} storyboard ({t['aspect_ratio']}) "
        f"for the winning CurioAxiom fact below.\n\n"
        f"WINNING IDEA:\n"
        f"- Title: {w.title}\n"
        f"- Category: {w.category}\n"
        f"- Core Verified Fact: {w.core_fact}\n"
        f"- Opening Hook Line Seed: {w.opening_hook_line}\n"
        f"- Opening Visual Concept: {w.opening_visual_concept}\n"
        f"- Key Mechanism: {w.key_mechanism}\n"
        f"- Why Mind-Blowing: {w.why_mind_blowing}\n"
        f"- Suggested Sources: {', '.join(w.suggested_sources) or 'authoritative science/history institutions'}\n\n"
        f"{style_lock}\n"
        f"{hook_learning_block}\n"
        f"SCRIPT & PACING CONTRACT:\n"
        f"- Total spoken duration target: {t['duration_min']:.0f} to {t['duration_max']:.0f} seconds "
        f"({t['words_target']} total spoken words at ~2.7 words/sec conversational pace).\n"
        f"- ZERO generic intros: NEVER start with 'Did you know', 'Have you ever wondered', "
        f"'In this video', 'Welcome back', 'Today we', or 'Fun fact'.\n"
        f"- Start MID-HOOK in the first 1.5 seconds with a punchy concrete image/statement.\n"
        f"- Keep phrasing tight, punchy, conversational, and rhythmically varied. End with a crisp "
        f"mind-bending payoff (and for Shorts, loop naturally back to scene 1's curiosity).\n\n"
        f"SCENE BREAKDOWN CONTRACT:\n"
        f"- Generate BETWEEN {t['scenes_min']} AND {t['scenes_max']} sequential micro-scenes "
        f"(average {t['scene_avg']} each).\n"
        f"- `scene_id` must be sequential starting at 1.\n"
        f"- EVERY scene MUST include:\n"
        f"  * `spoken_line`: exact narrated sentence/phrase for that beat.\n"
        f"  * `estimated_duration_sec`: realistic spoken duration matching word count (2.5-3.5s average for Shorts).\n"
        f"  * `fact_visual_anchor`: the EXACT concrete physical object, apparatus, creature, place, or "
        f"phenomenon being described—NEVER generic stock concepts like 'brain glowing' or 'science background'.\n"
        f"  * `character_action`: specific physical pose/interaction Axiom performs with the anchor.\n"
        f"  * `character_expression`: crisp readable emotion matching the beat.\n"
        f"  * `camera_shot`: MUST be one of ['wide', 'medium', 'close-up', 'macro', 'dutch-angle']. Vary consecutively!\n"
        f"  * `motion_preset`: MUST be one of ['zoom_in_fast', 'zoom_out_slow', 'pan_left', 'pan_right', 'impact_shake', 'static_pop'].\n"
        f"  * `sfx_cue`: MUST be one of ['whoosh', 'pop', 'bass_drop', 'riser', 'ding', 'none'].\n"
        f"  * `image_prompt`: vivid, complete self-contained illustration prompt synthesizing the scene's "
        f"`fact_visual_anchor`, `character_action`, `character_expression`, `camera_shot`, environment, "
        f"lighting, AND Axiom's visual identity from the Character Bible. Explicitly state "
        f"'no text, no letters, no numbers, no watermark, vertical 9:16 composition with lower 20% uncluttered' "
        f"(or 16:9 widescreen for long-form).\n"
        f"{repair_block}"
    )


def _normalize_durations(scenes: list[SceneSpec], video_format: FormatType) -> list[SceneSpec]:
    """Re-derive realistic spoken durations from word count (conversational ~2.75 words/sec)."""
    wps = 2.75 if video_format == "shorts" else 2.55
    normalized: list[SceneSpec] = []
    for idx, scene in enumerate(scenes, start=1):
        word_count = max(1, len(scene.spoken_line.split()))
        # Tight conversational pacing with tiny pause cushion.
        est = round(max(1.8, min(11.0, (word_count / wps) + 0.35)), 2)
        if video_format == "shorts":
            est = round(max(2.0, min(4.5, est)), 2)
        normalized.append(
            scene.model_copy(
                update={
                    "scene_id": idx,
                    "estimated_duration_sec": est,
                }
            )
        )
    return normalized


def validate_storyboard_rules(storyboard: _StoryboardLLMResponse, video_format: FormatType) -> list[str]:
    """Check strict editorial & structural rules; return list of violations (empty = pass)."""
    issues: list[str] = []
    t = _format_targets(video_format)
    n_scenes = len(storyboard.scenes)

    if not (t["scenes_min"] <= n_scenes <= t["scenes_max"]):
        issues.append(
            f"Scene count {n_scenes} outside required range {t['scenes_min']}-{t['scenes_max']}."
        )

    first_line = storyboard.scenes[0].spoken_line.strip().lower() if storyboard.scenes else ""
    for pat in _BANNED_INTRO_PATTERNS:
        if re.search(pat, first_line):
            issues.append(
                f"Scene 1 uses a banned generic intro ('{storyboard.scenes[0].spoken_line}'). Start mid-hook."
            )
            break

    total_sec = sum(s.estimated_duration_sec for s in storyboard.scenes)
    if video_format == "shorts" and not (t["duration_min"] <= total_sec <= t["duration_max"]):
        issues.append(
            f"Estimated total duration {total_sec:.1f}s outside required {t['duration_min']:.0f}-{t['duration_max']:.0f}s."
        )

    # Flag weak/generic or text-tempting visual anchors (screens/gauges cause Stage 3 OCR failures).
    generic_terms = ("generic background", "abstract concept", "stock photo", "placeholder")
    text_tempting_terms = (
        "digital gauge", "temperature gauge", "digital readout", "text label",
        "screen displaying", "sign reading", "printed chart", "labeled diagram",
    )
    for s in storyboard.scenes:
        anchor_low = s.fact_visual_anchor.lower()
        if any(term in anchor_low for term in generic_terms):
            issues.append(f"Scene {s.scene_id} has a generic fact_visual_anchor: '{s.fact_visual_anchor}'.")
        if any(term in anchor_low for term in text_tempting_terms):
            issues.append(
                f"Scene {s.scene_id} fact_visual_anchor ('{s.fact_visual_anchor}') includes a text-tempting "
                "gauge/screen/label. Replace with a purely physical text-free visual cue (e.g., frost crystals, glowing coil)."
            )

    # Encourage camera variety (no 3 identical consecutive shots).
    for i in range(2, n_scenes):
        if (
            storyboard.scenes[i].camera_shot
            == storyboard.scenes[i - 1].camera_shot
            == storyboard.scenes[i - 2].camera_shot
        ):
            issues.append(
                f"Scenes {i-1}-{i+1} repeat camera_shot '{storyboard.scenes[i].camera_shot}' 3 times in a row."
            )
            break

    return issues


def _assemble_flow_prompt(
    clip: _FlowClipLLM,
    *,
    bible: dict[str, Any],
    voice_profile: str,
    aspect_ratio: str,
    is_continuation: bool,
) -> str:
    """Build a self-contained Google Flow Veo 3.1 Lite lip-synced continuous prompt."""
    app = bible.get("appearance", {})
    outfit = bible.get("outfit", {})
    pal = bible.get("color_palette", {})
    style = bible.get("art_style", {})
    continuity = (
        "Continue seamlessly in motion from the provided start frame (last frame of the previous clip). "
        if is_continuation
        else "Start directly from the provided character reference image (Axiom). "
    )
    dialogue = " ".join(clip.spoken_dialogue.replace('"', "'").split()).strip()
    return (
        f"{continuity}"
        f"Vertical {aspect_ratio} stylized 2.5D editorial animation matching Axiom exactly: "
        f"{outfit.get('outerwear', 'matte charcoal explorer jacket (#1C1F26)')}, "
        f"{app.get('signature_accessory', 'electric cyan glowing visor pushed up on forehead (#00E5FF)')}, "
        f"{app.get('distinguishing_mark', 'soft gold lapel emblem and strap buckles (#F5C542)')}, "
        f"clean warm skin tone ({pal.get('skin_warm', '#E8B896')}), "
        f"{style.get('linework', 'crisp dark outlines and cinematic rim lighting')}. "
        f"Hero subject: {clip.fact_visual_anchor}. "
        f"Setting & lighting: {clip.setting_and_lighting or 'high-contrast cinematic lab/environment with electric cyan and warm rim light, uncluttered lower 20%'}. "
        f"Camera movement: {clip.camera_motion}. "
        f"Continuous physical action: {clip.environmental_action}. "
        f"Axiom looks at the camera and says enthusiastically: \"{dialogue}\" "
        f"with clear, natural lip-sync and expressive brows/eyes. "
        f"Voice profile: {voice_profile}. "
        f"End pose for seamless cut: {clip.bridge_end_pose}. "
        "no on-screen text, no captions, no background music, clean dialogue audio only."
    )


def _write_flow_prompts_md(
    run_dir: Path,
    *,
    idea: IdeaSpec,
    flow_clips: list[FlowClipSpec],
    voice_profile: str,
    aspect_ratio: str,
) -> Path:
    lines = [
        f"# Google Flow Continuous Storyboard — {idea.winner.title}",
        "",
        f"- **Mode:** `flow_continuous` (Google Flow / Veo 3.1 Lite, `{aspect_ratio}`, 1080p free upscale)",
        f"- **Clips:** `{len(flow_clips)}` clips (~{sum(c.target_duration_sec for c in flow_clips):.0f}s total)",
        f"- **Voice Profile Lock:** `{voice_profile}`",
        "",
        "## Workflow Per Clip",
        "1. **Clip 01:** Attach `assets/character_sheet.png` as reference / start frame.",
        "2. **Clip 02..05:** Extract the previous clip's last frame via:",
        "   ```powershell",
        "   .venv\\Scripts\\python.exe -m iciv.video_tools.extract_last_frame runs/<run_id>/flow_clips/clip_0N.mp4 runs/<run_id>/flow_clips/clip_0N_last.png",
        "   ```",
        "   and attach that PNG as the **Start Frame** of the next clip for seamless continuity.",
        "3. Save each downloaded clip as `runs/<run_id>/flow_clips/clip_01.mp4` .. `clip_05.mp4`.",
        "",
    ]
    for clip in flow_clips:
        lines.extend(
            [
                f"## flow_clips/{clip.filename} · {aspect_ratio} · {clip.target_duration_sec:.0f}s",
                f"- **Start Frame:** `{clip.start_frame_source}`",
                f"- **Dialogue ({len(clip.spoken_dialogue.split())} words):** \"{clip.spoken_dialogue}\"",
                f"- **End Bridge Pose:** {clip.bridge_end_pose}",
                f"- **SFX Cue:** `{clip.sfx_cue}`",
                "",
                clip.flow_prompt,
                "",
            ]
        )
    out = run_dir / "flow_prompts.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def _build_flow_storyboard_prompt(
    idea: IdeaSpec,
    bible: dict[str, Any],
    video_format: FormatType,
    voice_profile: str,
    learning_context: dict[str, Any] | None = None,
    repair_issues: list[str] | None = None,
) -> str:
    w = idea.winner
    aspect_ratio = "9:16" if video_format == "shorts" else "16:9"
    hook_block = ""
    if learning_context and learning_context.get("winning_hook_patterns"):
        patterns = learning_context["winning_hook_patterns"]
        hook_block = (
            "\nPROVEN 2-SECOND HOOK PHRASING PATTERNS:\n"
            + f"- {'; '.join(patterns)}\n"
        )
    repair_block = ""
    if repair_issues:
        repair_block = "\nFIX THESE VIOLATIONS:\n" + "\n".join(f"- {i}" for i in repair_issues) + "\n"

    return (
        f"Create a 5-CLIP CONTINUOUS LIP-SYNCED VIDEO STORYBOARD ({aspect_ratio}, Google Flow / Veo 3.1 Lite) "
        f"for the CurioAxiom Short below. Total target length: 34 to 40 seconds (5 clips × 6-8 seconds each).\n\n"
        f"WINNING IDEA:\n"
        f"- Title: {w.title}\n"
        f"- Category: {w.category}\n"
        f"- Core Verified Fact: {w.core_fact}\n"
        f"- Opening Hook Line Seed: {w.opening_hook_line}\n"
        f"- Opening Visual Concept: {w.opening_visual_concept}\n"
        f"- Key Mechanism: {w.key_mechanism}\n"
        f"- Why Mind-Blowing: {w.why_mind_blowing}\n\n"
        f"CHARACTER VOICE LOCK (embedded in every clip): {voice_profile}\n"
        f"CHARACTER VISUAL LOCK: {bible['name']} — {bible['outfit']['outerwear']}, "
        f"{bible['appearance']['signature_accessory']}, {bible['appearance']['distinguishing_mark']}.\n"
        f"{hook_block}\n"
        "STRICT FLOW CONTINUITY & LIP-SYNC RULES:\n"
        "1. Output EXACTLY 5 sequential clips (`clip_id` 1 to 5, `target_duration_sec` 6.0 to 8.0, aim for 7-8s each).\n"
        "2. Clip 1 starts MID-HOOK (zero 'Did you know', zero 'Have you ever wondered', zero 'In this video').\n"
        "3. `spoken_dialogue`: MUST be EXACTLY 14 to 19 spoken words per clip (natural enthusiastic on-camera speech "
        "so Axiom's lip-sync reads clearly without rushing or dead air). Do NOT include quotes or speaker tags inside `spoken_dialogue`.\n"
        "4. `camera_motion`: Continuous cinema motion (tracking dolly, slow orbit, push-in, crane reveal — NO static slideshows).\n"
        "5. `environmental_action`: Active physical phenomenon happening right behind/around Axiom (liquid climbing, glass shattering, glowing particles flowing).\n"
        "6. `bridge_end_pose`: Exact final pose, hand position, and framing at the end of the clip so the next clip starts seamlessly from its last frame.\n"
        "7. `fact_visual_anchor`: Concrete physical object/phenomenon — NO digital gauges, NO text labels, NO screens.\n"
        "8. `sfx_cue`: One of ['whoosh', 'pop', 'bass_drop', 'riser', 'ding', 'none'].\n"
        f"{repair_block}"
    )


def _validate_flow_response(resp: _FlowStoryboardLLMResponse) -> list[str]:
    issues: list[str] = []
    if len(resp.clips) != 5:
        issues.append(f"Expected exactly 5 clips, got {len(resp.clips)}.")
    first_low = resp.clips[0].spoken_dialogue.strip().lower() if resp.clips else ""
    for pat in _BANNED_INTRO_PATTERNS:
        if re.search(pat, first_low):
            issues.append(f"Clip 1 uses banned generic intro: '{resp.clips[0].spoken_dialogue}'.")
            break
    for c in resp.clips:
        wc = len(c.spoken_dialogue.split())
        if not (13 <= wc <= 20):
            issues.append(f"Clip {c.clip_id} has {wc} spoken words (target 14-19 for clean 8s lip-sync).")
    total_dur = sum(c.target_duration_sec for c in resp.clips)
    if not (32.0 <= total_dur <= 41.0):
        issues.append(f"Total target duration {total_dur:.1f}s outside 34-40s target.")
    return issues


def _run_stage2_flow_continuous(
    *,
    run_id: str,
    idea: IdeaSpec,
    bible: dict[str, Any],
    chosen_format: FormatType,
    learning_context: dict[str, Any] | None,
    dry_run: bool,
    cfg: ICIVSettings,
    gemini: GeminiClient,
) -> StoryboardSpec:
    aspect_ratio = "9:16" if chosen_format == "shorts" else "16:9"
    voice_profile = str(bible.get("voice_profile") or DEFAULT_VOICE_PROFILE).strip()

    logger.info(
        "[Stage 2 / flow_continuous] Building 5-clip lip-synced storyboard for run_id=%s -> '%s'",
        run_id,
        idea.winner.title,
    )
    draft, model_used = gemini.generate_structured(
        prompt=_build_flow_storyboard_prompt(idea, bible, chosen_format, voice_profile, learning_context),
        response_schema=_FlowStoryboardLLMResponse,
        system_instruction=_SYSTEM_INSTRUCTION,
        temperature=0.65,
        prefer_json_schema_prompt=True,
    )
    issues = _validate_flow_response(draft)
    if issues:
        logger.warning("[Stage 2 / flow_continuous] Repairing violations: %s", issues)
        repaired, model_used = gemini.generate_structured(
            prompt=_build_flow_storyboard_prompt(
                idea, bible, chosen_format, voice_profile, learning_context, repair_issues=issues
            ),
            response_schema=_FlowStoryboardLLMResponse,
            system_instruction=_SYSTEM_INSTRUCTION,
            temperature=0.45,
            prefer_json_schema_prompt=True,
        )
        if len(_validate_flow_response(repaired)) <= len(issues):
            draft = repaired

    flow_clips: list[FlowClipSpec] = []
    compat_scenes: list[SceneSpec] = []
    shot_cycle = ("close-up", "medium", "macro", "dutch-angle", "wide")
    motion_cycle = ("zoom_in_fast", "pan_left", "zoom_in_fast", "impact_shake", "zoom_out_slow")

    for idx, raw in enumerate(sorted(draft.clips, key=lambda c: c.clip_id), start=1):
        filename = f"clip_{idx:02d}.mp4"
        start_src = (
            "assets/character_sheet.png"
            if idx == 1
            else f"runs/{run_id}/flow_clips/clip_{idx-1:02d}_last.png"
        )
        flow_prompt = _assemble_flow_prompt(
            raw,
            bible=bible,
            voice_profile=voice_profile,
            aspect_ratio=aspect_ratio,
            is_continuation=(idx > 1),
        )
        clip = FlowClipSpec(
            clip_id=idx,
            filename=filename,
            target_duration_sec=round(max(6.0, min(8.0, raw.target_duration_sec)), 2),
            spoken_dialogue=" ".join(raw.spoken_dialogue.split()).strip(),
            fact_visual_anchor=raw.fact_visual_anchor.strip(),
            camera_motion=raw.camera_motion.strip(),
            environmental_action=raw.environmental_action.strip(),
            bridge_end_pose=raw.bridge_end_pose.strip(),
            sfx_cue=raw.sfx_cue,
            start_frame_source=start_src,
            flow_prompt=flow_prompt,
        )
        flow_clips.append(clip)
        compat_scenes.append(
            SceneSpec(
                scene_id=idx,
                spoken_line=clip.spoken_dialogue,
                estimated_duration_sec=clip.target_duration_sec,
                fact_visual_anchor=clip.fact_visual_anchor[:290],
                character_action=f"Speaks directly to camera while {clip.environmental_action}",
                character_expression="Enthusiastic, sharp, expressive curiosity",
                camera_shot=shot_cycle[(idx - 1) % len(shot_cycle)],
                motion_preset=motion_cycle[(idx - 1) % len(motion_cycle)],
                sfx_cue=clip.sfx_cue,
                image_prompt=clip.flow_prompt[:1800],
            )
        )

    total_duration = round(sum(c.target_duration_sec for c in flow_clips), 2)
    full_script = " ".join(c.spoken_dialogue for c in flow_clips).strip()

    spec = StoryboardSpec(
        run_id=run_id,
        format=chosen_format,
        video_mode="flow_continuous",
        aspect_ratio=aspect_ratio,
        model_used=model_used,
        dry_run=dry_run,
        idea_title=idea.winner.title,
        youtube_title=draft.youtube_title[:100],
        description=draft.description,
        tags=draft.tags,
        character_id=str(bible.get("character_id", "axiom_v3")),
        voice_profile=voice_profile,
        target_duration_min_sec=34.0,
        target_duration_max_sec=40.0,
        estimated_total_duration_sec=total_duration,
        full_script=full_script,
        scenes=compat_scenes,
        flow_clips=flow_clips,
    )

    run_dir = cfg.run_dir(run_id)
    (run_dir / "flow_clips").mkdir(parents=True, exist_ok=True)
    out_path = run_dir / "storyboard.json"
    out_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")
    md_path = _write_flow_prompts_md(
        run_dir,
        idea=idea,
        flow_clips=flow_clips,
        voice_profile=voice_profile,
        aspect_ratio=aspect_ratio,
    )
    logger.info(
        "[Stage 2 / flow_continuous] Saved %s + %s (%d clips, ~%.1fs est.)",
        out_path,
        md_path.name,
        len(flow_clips),
        total_duration,
    )
    return spec


class _FactConsistencyCheck(BaseModel):
    model_config = ConfigDict(extra="ignore")

    has_mismatch: bool = False
    verified_title: str = Field(..., min_length=5, max_length=140)
    verified_core_fact: str = Field(..., min_length=20, max_length=600)
    verified_opening_hook_line: str = Field(..., min_length=10, max_length=240)
    corrections: list[str] = Field(default_factory=list)


def verify_and_sync_idea_facts(
    run_id: str,
    idea: IdeaSpec,
    *,
    cfg: ICIVSettings,
    gemini: GeminiClient,
    dry_run: bool = False,
) -> tuple[IdeaSpec, list[str]]:
    """Audit numeric/unit/factual accuracy of Stage 1's winner and sync fixes back to idea.json.

    Catches discrepancies like Taipei 101's 660-metric-ton damper vs a drafted '100-ton' figure
    so Stage 2 prompts and Stage 5 packaging stay 100% consistent and factually accurate.
    """
    w = idea.winner
    prompt = (
        "You are a ruthless Science & History Fact-Checker auditing a YouTube Short idea "
        "before scripting and packaging.\n\n"
        f"- Draft Title: {w.title}\n"
        f"- Draft Core Fact: {w.core_fact}\n"
        f"- Draft Opening Hook: {w.opening_hook_line}\n"
        f"- Key Mechanism: {w.key_mechanism}\n"
        f"- Suggested Sources: {', '.join(w.suggested_sources)}\n\n"
        "Check EVERY specific number, weight, ton/kilogram value, temperature, distance, date, "
        "percentage, and named structure/event (for example, Taipei 101's tuned mass damper is "
        "660 metric tons / ~728 short tons, NOT 100 tons).\n"
        "- If ALL numbers and facts are accurate, set `has_mismatch=false` and return the original values.\n"
        "- If ANY number/unit/claim is inaccurate or misleadingly rounded, set `has_mismatch=true`, "
        "return exact corrected `verified_title`, `verified_core_fact`, and `verified_opening_hook_line`, "
        "and list each change concisely in `corrections`."
    )
    try:
        audit, _ = gemini.generate_structured(
            prompt=prompt,
            response_schema=_FactConsistencyCheck,
            system_instruction="Be strictly factual and precise with numbers, units, and historical/scientific records.",
            temperature=0.1,
            prefer_json_schema_prompt=True,
        )
    except Exception as exc:
        logger.warning("[Stage 2 Fact Audit] Skipped due to transient error: %s", exc)
        return idea, []

    if not audit.has_mismatch and not audit.corrections:
        logger.info("[Stage 2 Fact Audit] Verified accurate: '%s'", w.title)
        return idea, []

    updated_winner = w.model_copy(
        update={
            "title": audit.verified_title.strip(),
            "core_fact": audit.verified_core_fact.strip(),
            "opening_hook_line": audit.verified_opening_hook_line.strip(),
        }
    )
    updated_candidates = [
        updated_winner if c.candidate_id == idea.winner_candidate_id else c
        for c in idea.candidates
    ]
    note = " | Fact-check sync: " + "; ".join(audit.corrections[:5]) if audit.corrections else ""
    updated_idea = idea.model_copy(
        update={
            "winner": updated_winner,
            "candidates": updated_candidates,
            "selection_rationale": (idea.selection_rationale + note).strip(),
        }
    )
    out_path = cfg.run_dir(run_id) / "idea.json"
    if not dry_run or out_path.exists():
        out_path.write_text(updated_idea.model_dump_json(indent=2), encoding="utf-8")
    logger.info(
        "[Stage 2 Fact Audit] Synced %d correction(s) back to %s -> '%s' (%s)",
        len(audit.corrections),
        out_path,
        updated_winner.title,
        audit.corrections,
    )
    return updated_idea, audit.corrections


def run_stage2_concept(
    run_id: str,
    *,
    video_format: FormatType | None = None,
    video_mode: VideoModeType = "flow_continuous",
    dry_run: bool = False,
    settings: ICIVSettings | None = None,
    client: GeminiClient | None = None,
) -> StoryboardSpec:
    """Execute Stage 2 and persist `runs/<run_id>/storyboard.json` (+ `flow_prompts.md` in Flow mode)."""
    cfg = settings or get_settings()
    idea = load_idea(run_id, cfg)
    chosen_format: FormatType = video_format or idea.format
    bible = load_character_bible(cfg)
    learning_context = load_learning_context(cfg)
    gemini = client or GeminiClient(cfg)

    # Numeric/fact consistency pass before scripting so Stage 2 & Stage 5 share exact verified numbers.
    idea, _ = verify_and_sync_idea_facts(
        run_id, idea, cfg=cfg, gemini=gemini, dry_run=dry_run
    )

    if video_mode == "flow_continuous":
        return _run_stage2_flow_continuous(
            run_id=run_id,
            idea=idea,
            bible=bible,
            chosen_format=chosen_format,
            learning_context=learning_context,
            dry_run=dry_run,
            cfg=cfg,
            gemini=gemini,
        )

    t = _format_targets(chosen_format)

    logger.info(
        "[Stage 2] Building %s storyboard (%s) for run_id=%s -> '%s' (learning_ctx=%s)",
        chosen_format,
        t["aspect_ratio"],
        run_id,
        idea.winner.title,
        bool(learning_context),
    )

    draft, model_used = gemini.generate_structured(
        prompt=_build_storyboard_prompt(
            idea,
            bible,
            chosen_format,
            learning_context=learning_context,
            cloud_puppet=(video_mode == "cloud_puppet"),
        ),
        response_schema=_StoryboardLLMResponse,
        system_instruction=_SYSTEM_INSTRUCTION,
        temperature=0.65,
        prefer_json_schema_prompt=True,
    )
    draft = draft.model_copy(update={"scenes": _normalize_durations(draft.scenes, chosen_format)})
    issues = validate_storyboard_rules(draft, chosen_format)

    # Single targeted repair pass if any rule failed.
    if issues:
        logger.warning("[Stage 2] Repairing storyboard contract violations: %s", issues)
        repaired, model_used = gemini.generate_structured(
            prompt=_build_storyboard_prompt(
                idea,
                bible,
                chosen_format,
                repair_issues=issues,
                learning_context=learning_context,
                cloud_puppet=(video_mode == "cloud_puppet"),
            ),
            response_schema=_StoryboardLLMResponse,
            system_instruction=_SYSTEM_INSTRUCTION,
            temperature=0.45,
            prefer_json_schema_prompt=True,
        )
        repaired = repaired.model_copy(
            update={"scenes": _normalize_durations(repaired.scenes, chosen_format)}
        )
        repaired_issues = validate_storyboard_rules(repaired, chosen_format)
        if len(repaired_issues) <= len(issues):
            draft = repaired
            issues = repaired_issues

    if issues:
        logger.warning("[Stage 2] Continuing with residual advisory warnings: %s", issues)

    full_script = " ".join(s.spoken_line.strip() for s in draft.scenes).strip()
    total_duration = round(sum(s.estimated_duration_sec for s in draft.scenes), 2)

    spec = StoryboardSpec(
        run_id=run_id,
        format=chosen_format,
        video_mode=video_mode,
        aspect_ratio=t["aspect_ratio"],
        model_used=model_used,
        dry_run=dry_run,
        idea_title=idea.winner.title,
        youtube_title=draft.youtube_title[:100],
        description=draft.description,
        tags=draft.tags,
        character_id=str(bible.get("character_id", "axiom_v1")),
        target_duration_min_sec=t["duration_min"],
        target_duration_max_sec=t["duration_max"],
        estimated_total_duration_sec=total_duration,
        full_script=full_script,
        scenes=draft.scenes,
    )

    out_path = cfg.run_dir(run_id) / "storyboard.json"
    out_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")
    logger.info(
        "[Stage 2] Storyboard saved to %s (%d scenes, ~%.1fs est.)",
        out_path,
        len(spec.scenes),
        spec.estimated_total_duration_sec,
    )
    return spec


def load_storyboard(run_id: str, settings: ICIVSettings | None = None) -> StoryboardSpec:
    """Load `runs/<run_id>/storyboard.json`."""
    cfg = settings or get_settings()
    path: Path = cfg.run_dir(run_id) / "storyboard.json"
    if not path.exists():
        raise FileNotFoundError(
            f"Stage 2 artifact not found: {path}. Run --stage concept first."
        )
    return StoryboardSpec.model_validate_json(path.read_text(encoding="utf-8"))
