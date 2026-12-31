"""Stage 4 unit checks and opt-in live Edge/Whisper smoke test."""

import json
import os
import subprocess
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from iciv.config import get_settings
from iciv.pipeline import main
from iciv.schemas import ImagesManifest, RenderManifest, SceneAssetRecord, StoryboardSpec
from iciv.stage3_images import save_images_manifest
from iciv.stage4_video import prepare_render_manifest, run_stage4_video

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")
pytest.importorskip("scipy")


def synthetic_run(cfg, run_id, *, landscape=False):
    from PIL import Image, ImageDraw

    src = cfg.repo_root / "runs/dryrun_verify_01/storyboard.json"
    if not src.is_file():
        pytest.skip("Local dryrun_verify_01 storyboard is unavailable")
    data = json.loads(src.read_text(encoding="utf8"))
    scenes = data["scenes"][:3]
    data.update(
        run_id=run_id,
        scenes=scenes,
        full_script=" ".join(s["spoken_line"] for s in scenes),
        format="long" if landscape else "shorts",
        aspect_ratio="16:9" if landscape else "9:16",
    )
    story = StoryboardSpec.model_validate(data)
    folder = cfg.run_dir(run_id)
    (folder / "storyboard.json").write_text(story.model_dump_json(indent=2), encoding="utf8")
    assets = []
    for scene, color in zip(story.scenes, ["#103759", "#61293B", "#134842"], strict=True):
        path = cfg.scenes_dir(run_id) / f"scene_{scene.scene_id:02d}.png"
        im = Image.new("RGB", (720, 1280), color)
        draw = ImageDraw.Draw(im)
        for r in (60, 120, 180, 240):
            draw.ellipse((360 - r, 500 - r, 360 + r, 500 + r), outline="#78D8D0", width=4)
        im.save(path)
        assets.append(
            SceneAssetRecord(scene_id=scene.scene_id, image_path=str(path), prompt_used="fixture")
        )
    save_images_manifest(
        ImagesManifest(
            run_id=run_id,
            format=story.format,
            aspect_ratio=story.aspect_ratio,
            character_sheet_path="",
            scenes=list(reversed(assets)),
        ),
        cfg,
    )
    return folder


@pytest.mark.skipif(
    os.getenv("ICIV_LIVE_TEST") != "1", reason="Opt in to Edge TTS with ICIV_LIVE_TEST=1"
)
def test_live_stage4(tmp_path, monkeypatch):
    cfg = get_settings()
    original = cfg.runs_dir / "dryrun_verify_01" / "final.mp4"
    before = original.stat() if original.exists() else None
    cfg = replace(cfg, runs_dir=tmp_path / "runs")
    monkeypatch.setattr("iciv.pipeline.get_settings", lambda: cfg)
    run_id = f"stage4_verify_{uuid.uuid4().hex[:8]}"
    folder = synthetic_run(cfg, run_id)
    print(f"Verification output: {folder}")
    assert main(["--stage", "video", "--run-id", run_id, "--preview"]) == 0
    manifest = RenderManifest.model_validate_json((folder / "render_manifest.json").read_text())
    assert manifest.status == "completed"
    assert len(manifest.scene_durations_ms) == 3
    assert abs(sum(manifest.scene_durations_ms) / 1000 - manifest.duration_sec) < 0.04
    assert abs(manifest.loudness_lufs + 14) < 0.6
    video = folder / "final.mp4"
    assert Path(manifest.output_video_path) == video
    info = json.loads(
        subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", video])
    )
    v, a = info["streams"]
    assert (v["codec_name"], v["width"], v["height"], v["r_frame_rate"], v["pix_fmt"]) == (
        "h264",
        540,
        960,
        "30/1",
        "yuv420p",
    )
    assert a["codec_name"] == "aac"
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", video, "-f", "null", "-"], check=True)
    assert not list(cfg.run_temp_dir(run_id).iterdir())
    assert (original.stat() if original.exists() else None) == before


def test_manifest_and_custom_engine(tmp_path):
    cfg = replace(
        get_settings(), runs_dir=tmp_path / "runs", temp_work_dir=tmp_path / "work", preview=True
    )
    folder = synthetic_run(cfg, "test", landscape=True)
    manifest = prepare_render_manifest("test", settings=cfg)
    assert manifest.resolution == "960x540"
    assert Path(manifest.scene_image_paths[0]).name == "scene_01.png"

    def injected(board, images, output, work):
        assert board.format == "long" and len(images) == 3
        output.write_bytes(b"fixture")
        return {"duration_sec": 5, "engine_name": "test"}

    assert run_stage4_video("test", settings=cfg, engine=injected).status == "completed"
    (folder / "scenes/scene_02.png").unlink()
    with pytest.raises(RuntimeError, match="expected 3"):
        run_stage4_video("test", settings=cfg, engine=injected)
    assert json.loads((folder / "render_manifest.json").read_text())["status"] == "failed"


def test_alignment_uses_window_and_local_prompts(tmp_path, monkeypatch):
    import wave
    from types import SimpleNamespace
    from unittest.mock import Mock
    from iciv.video_tools import tts_align as aligner

    rate = aligner.HZ
    with wave.open(str(tmp_path / "narration.wav"), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(rate * 4))
    clips = [
        aligner.Clip(SimpleNamespace(scene_id=i + 1, spoken_line=line), i * rate, rate, 30)
        for i, line in enumerate(["Kelvin", "Viscosity"])
    ]

    def response(*tokens):
        words = [SimpleNamespace(word=t, start=i, end=i + 0.8) for i, t in enumerate(tokens)]
        return [SimpleNamespace(words=words)], None

    model = Mock()
    model.transcribe.side_effect = [response("Kevin", "Viscosity"), response("Kelvin")]
    monkeypatch.setattr(aligner, "_load_model", lambda cfg: model)
    words = aligner.align(clips, tmp_path, get_settings())
    assert [call.kwargs["initial_prompt"] for call in model.transcribe.call_args_list] == [
        "Kelvin Viscosity",
        "Kelvin",
    ]
    assert not words[0][0].estimated and words[1][0].start == 1


def test_camera():
    from iciv.video_tools.camera_25d import pose

    for preset, start, end in (
        ("zoom_in_fast", 1, 1.18),
        ("zoom_out_slow", 1.16, 1.02),
        ("static_pop", 1, 1.03),
    ):
        assert pose(preset, 0, 0)[0] == pytest.approx(start)
        assert pose(preset, 1, 1)[0] == pytest.approx(end)
    assert pose("static_pop", 0.08, 0.08)[0] == pytest.approx(1.07)
    assert pose("pan_left", 0, 0)[1] > 0 > pose("pan_right", 0, 0)[1]
    assert pose("impact_shake", 0.35, 0.35)[1:] == (0, 0)


def test_audio(tmp_path):
    from iciv.video_tools.audio_mix import duck_gain, effect
    from iciv.video_tools.tts_align import HZ, clean_voice

    src = np.pad(np.full(HZ, 0.1), (HZ // 2, HZ // 2))
    trimmed = clean_voice(src.copy())
    assert len(trimmed) / HZ == pytest.approx(1.05)
    assert 20 * np.log10(duck_gain(src)[HZ]) == pytest.approx(-22)
    for cue in ("whoosh", "pop", "bass_drop", "riser", "ding"):
        y = effect(cue, tmp_path)
        assert np.isfinite(y).all() and (tmp_path / f"{cue}.wav").is_file()
        assert np.max(np.abs(y)) == pytest.approx(1)
