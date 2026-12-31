"""Tests for Google Flow continuous clip stitcher, frame extractors, and handover."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from PIL import Image

from iciv.config import ICIVSettings
from iciv.handover import write_autopilot_handover
from iciv.schemas import FlowClipSpec, SceneSpec, StoryboardSpec
from iciv.video_tools.extract_last_frame import extract_last_frame
from iciv.video_tools.flow_stitcher import (
    extract_hero_frame_from_clip,
    stitch_flow_clips,
)


def _make_synthetic_clip(out_mp4: Path, *, color: str, freq: int, dur: float = 2.0, size: str = "720x1280") -> None:
    """Create a 720p vertical clip with a spoken-level synthetic tone + tiny leading silence."""
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=30:d={dur:.2f}",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={dur:.2f}",
        "-af", f"volume=0.35,adelay=90|90,atrim=0:{dur:.2f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_flow_stitcher_3_synthetic_clips_no_edgetts(tmp_path: Path) -> None:
    clips_dir = tmp_path / "flow_clips"
    clips_dir.mkdir(parents=True)
    c1 = clips_dir / "clip_01.mp4"
    c2 = clips_dir / "clip_02.mp4"
    c3 = clips_dir / "clip_03.mp4"
    _make_synthetic_clip(c1, color="0x1C1F26", freq=260, dur=2.0, size="720x1280")
    _make_synthetic_clip(c2, color="0x0F2B38", freq=330, dur=2.0, size="720x1280")
    _make_synthetic_clip(c3, color="0x2B2110", freq=390, dur=2.0, size="720x1280")

    # Verify last-frame extractor & hero-frame extractor.
    last_png = extract_last_frame(c1, tmp_path / "clip_01_last.png")
    assert last_png.is_file() and last_png.stat().st_size > 1000
    hero_png = extract_hero_frame_from_clip(c1, tmp_path / "hero.png")
    assert hero_png.is_file()
    with Image.open(hero_png) as im:
        assert im.size == (720, 1280)

    flow_clips = [
        FlowClipSpec(
            clip_id=i,
            filename=f"clip_{i:02d}.mp4",
            target_duration_sec=2.0 if False else 6.0,
            spoken_dialogue=f"Liquid helium climbs right up solid glass walls in clip number {i} without stopping.",
            fact_visual_anchor="clear glass beaker with shimmering liquid helium",
            camera_motion="slow tracking dolly push-in",
            environmental_action="helium film rising up glass wall",
            bridge_end_pose="Axiom facing camera pointing upward",
            sfx_cue="whoosh" if i == 1 else "none",
            start_frame_source="assets/character_sheet.png" if i == 1 else f"clip_{i-1:02d}_last.png",
            flow_prompt="A" * 50,
        )
        for i in range(1, 4)
    ]
    compat_scenes = [
        SceneSpec(
            scene_id=i,
            spoken_line=flow_clips[i - 1].spoken_dialogue,
            estimated_duration_sec=6.0,
            fact_visual_anchor="clear glass beaker",
            character_action="pointing upward",
            character_expression="curious wide eyes",
            camera_shot="medium",
            motion_preset="zoom_in_fast",
            sfx_cue="none",
            image_prompt="Crisp stylized illustration of Axiom pointing at glass beaker with zero text.",
        )
        for i in range(1, 4)
    ]
    board = StoryboardSpec(
        run_id="flow_unit",
        format="shorts",
        video_mode="flow_continuous",
        aspect_ratio="9:16",
        idea_title="Flow Synthetic Test",
        youtube_title="Flow Synthetic Test",
        description="Synthetic test for Flow stitcher verification.",
        estimated_total_duration_sec=18.0,
        full_script=" ".join(c.spoken_dialogue for c in flow_clips),
        scenes=compat_scenes,
        flow_clips=flow_clips,
    )

    cfg = ICIVSettings(
        runs_dir=tmp_path / "runs",
        temp_work_dir=tmp_path / "temp",
        assets_dir=Path("assets").resolve(),
        keep_temp=True,
    )
    out_mp4 = tmp_path / "final.mp4"
    meta = stitch_flow_clips(
        board,
        [c1, c2, c3],
        out_mp4,
        tmp_path / "work",
        settings=cfg,
        fps=30,
        size=(1080, 1920),
    )

    assert meta["engine_name"] == "flow_continuous_stitcher"
    assert out_mp4.is_file() and out_mp4.stat().st_size > 10_000
    assert -16.5 <= meta["loudness_lufs"] <= -11.5, f"LUFS out of range: {meta['loudness_lufs']}"

    probe = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out_mp4)],
            text=True,
        )
    )
    streams = {s["codec_type"]: s for s in probe["streams"]}
    assert streams["video"]["width"] == 1080
    assert streams["video"]["height"] == 1920
    assert streams["video"]["codec_name"] == "h264"
    assert streams["audio"]["codec_name"] == "aac"
    # Verify native speech WAV was extracted and crossfaded (~5.5-6.0s from 3x2s clips).
    assert (tmp_path / "work" / "native_speech.wav").is_file()
    assert 4.8 <= meta["duration_sec"] <= 6.2


def test_flow_handover_manifest(tmp_path: Path) -> None:
    cfg = ICIVSettings(runs_dir=tmp_path / "runs")
    run_dir = cfg.run_dir("flow_demo")
    flow_clips = [
        FlowClipSpec(
            clip_id=i,
            filename=f"clip_{i:02d}.mp4",
            target_duration_sec=8.0,
            spoken_dialogue="This liquid defies gravity right inside a sealed glass jar without stopping once.",
            fact_visual_anchor="clear glass beaker",
            camera_motion="push-in dolly",
            environmental_action="liquid creeping upward",
            bridge_end_pose="Axiom facing camera",
            start_frame_source="assets/character_sheet.png" if i == 1 else f"clip_{i-1:02d}_last.png",
            flow_prompt="B" * 60,
        )
        for i in range(1, 6)
    ]
    compat_scenes = [
        SceneSpec(
            scene_id=i,
            spoken_line=flow_clips[i - 1].spoken_dialogue,
            estimated_duration_sec=8.0,
            fact_visual_anchor="clear glass beaker",
            character_action="pointing",
            character_expression="shocked",
            camera_shot="medium",
            motion_preset="zoom_in_fast",
            sfx_cue="none",
            image_prompt="Clean 2.5D illustration of Axiom pointing at glass beaker.",
        )
        for i in range(1, 6)
    ]
    sb = StoryboardSpec(
        run_id="flow_demo",
        format="shorts",
        video_mode="flow_continuous",
        aspect_ratio="9:16",
        idea_title="Flow Demo",
        youtube_title="Flow Demo",
        description="Flow demo storyboard description.",
        estimated_total_duration_sec=40.0,
        full_script=" ".join(c.spoken_dialogue for c in flow_clips),
        scenes=compat_scenes,
        flow_clips=flow_clips,
    )
    (run_dir / "storyboard.json").write_text(sb.model_dump_json(indent=2), encoding="utf-8")
    out = write_autopilot_handover("flow_demo", video_mode="flow_continuous", privacy="public", settings=cfg)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["video_mode"] == "flow_continuous"
    assert data["privacy"] == "public"
    assert data["pending_clip_count"] == 5
    assert len(data["clips"]) == 5
