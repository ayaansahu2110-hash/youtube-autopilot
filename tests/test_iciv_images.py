"""Offline tests for the Stage 3 queue, providers, grid crops and caption placement."""

import io
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from iciv.config import get_settings
from iciv.image_providers.batch_drop import BatchDropProvider
from iciv.image_tools.grid_slicer import slice_grid
from iciv.pipeline import main
from iciv.stage3_images import run_stage3_images
from iciv.stage3b_vision_qc import _VisionQCPayload, run_stage3b_vision_qc
from iciv.stage5_package import _MetadataLLMResponse, run_stage5_package

COLORS = [(190, 25, 22), (45, 171, 80), (26, 41, 195), (205, 150, 20)]


def grid(colors=COLORS, edge="white"):
    im = Image.new("RGB", (721, 1281), edge)
    draw = ImageDraw.Draw(im)
    for idx, color in enumerate(colors):
        x = 360 * (idx % 2)
        y = 640 * (idx // 2)
        draw.rectangle((x + 6, y + 7, x + 354, y + 635), fill=color)
    return im


@pytest.mark.parametrize(
    "ratio,size,edge", [("9:16", (1080, 1920), "white"), ("16:9", (1920, 1080), "black")]
)
def test_clean_split(ratio, size, edge):
    panes = slice_grid(grid(edge=edge), ratio)
    assert len(panes) == 4
    for pane, color in zip(panes, COLORS, strict=True):
        assert pane.size == size
        # Check every pixel including all edges after sharpening.
        assert pane.getextrema() == tuple((v, v) for v in color)


@pytest.fixture
def cfg(tmp_path):
    config = replace(
        get_settings(),
        runs_dir=tmp_path / "runs",
        temp_work_dir=tmp_path / "scratch",
        image_delay_sec=0,
        image_provider="batch_drop",
        gemini_api_key=None,
    )
    folder = config.run_dir("sample")
    src = config.repo_root / "runs" / "dryrun_verify_01"
    story = json.loads((src / "storyboard.json").read_text(encoding="utf8"))
    story["run_id"] = "sample"
    story["scenes"] = [
        dict(story["scenes"][idx % len(story["scenes"])], scene_id=idx + 1) for idx in range(14)
    ]
    (folder / "storyboard.json").write_text(json.dumps(story), encoding="utf8")
    (folder / "idea.json").write_bytes((src / "idea.json").read_bytes())
    return config


def test_out_of_order_grid_drop_preserves_approved_scenes(cfg, monkeypatch):
    run = cfg.run_dir("sample")
    scenes = cfg.scenes_dir("sample")
    prior = {}
    for i in range(1, 5):
        path = scenes / f"scene_{i:02d}.png"
        Image.new("RGB", (50, 70), "navy").save(path)
        prior[path] = (path.stat().st_mtime_ns, path.read_bytes())
    (run / "qc_report.json").write_text(
        json.dumps({"results": [{"scene_id": i, "passed": True} for i in range(1, 5)]})
    )
    monkeypatch.setattr("iciv.pipeline.get_settings", lambda: cfg)
    assert (
        main(
            [
                "--stage",
                "images",
                "--image-provider",
                "batch_drop",
                "--grid-mode",
                "auto",
                "--run-id",
                "sample",
                "--force",
            ]
        )
        == 0
    )
    queue = BatchDropProvider(run)
    assert [j.scene_ids for j in queue.pending()] == [[5, 6, 7, 8], [9, 10, 11, 12], [13, 14]]
    assert "Panel 4 (Bottom-Right)" in (run / "pending_prompts.md").read_text(encoding="utf8")
    for n in [2, 3, 1]:
        grid([(k + n * 10, 40, 90) for k in range(4)]).save(queue.inbox / f"grid_{n:02d}.png")
        result = run_stage3_images("sample", settings=cfg)
        if n == 2:
            assert not (scenes / "scene_05.png").exists()
            assert (scenes / "scene_09.png").is_file()
    assert len(result.scenes) == 14
    for path, original in prior.items():
        assert original == (path.stat().st_mtime_ns, path.read_bytes())
    for i in range(5, 15):
        with Image.open(scenes / f"scene_{i:02d}.png") as im:
            assert im.size == (1080, 1920)
            assert im.getpixel((0, 0)) == ((1 + (i - 5) // 4) * 10 + (i - 5) % 4, 40, 90)
    assert not BatchDropProvider(run).pending()


def test_hook_single_and_qc_retry(cfg):
    run = cfg.run_dir("sample")
    run_stage3_images("sample", settings=cfg, scene_ids={1, 2, 3, 4, 5})
    q = BatchDropProvider(run)
    assert [j.filename for j in q.pending()] == ["scene_01.png", "grid_01.png"]
    Image.new("RGB", (80, 100), "green").save(q.inbox / "scene_01.png")
    grid().save(q.inbox / "grid_01.png")
    run_stage3_images("sample", settings=cfg, scene_ids={1, 2, 3, 4, 5})
    gemini = Mock()

    def verdict(score):
        return _VisionQCPayload(
            scores=dict(
                character_consistency=score,
                fact_match=9,
                text_watermark_absence=10,
                visual_appeal=9,
            ),
            corrective_notes="Raise visor",
        ), "vision"

    gemini.generate_vision_structured.side_effect = [verdict(x) for x in (9, 9, 4, 9, 9, 10)]
    run_stage3b_vision_qc("sample", settings=cfg, client=gemini)
    pending = BatchDropProvider(run).pending()
    assert len(pending) == 1 and pending[0].scene_ids == [3] and pending[0].kind == "retry"
    assert "Raise visor" in pending[0].prompt
    other = run / "scenes/scene_04.png"
    original = other.read_bytes()
    Image.new("RGB", (100, 150), "purple").save(q.inbox / "scene_03.webp")
    results = run_stage3b_vision_qc("sample", settings=cfg, client=gemini)
    assert [(r.attempt, r.passed) for r in results if r.scene_id == 3] == [(1, False), (2, True)]
    assert gemini.generate_vision_structured.call_count == 6
    assert other.read_bytes() == original
    assert not BatchDropProvider(run).pending()
    gemini.generate_image.assert_not_called()


def test_api_single_mode(cfg):
    client = Mock()
    data = io.BytesIO()
    Image.new("RGB", (100, 120), "gold").save(data, format="PNG")
    client.generate_image.return_value = (data.getvalue(), "test-model")
    result = run_stage3_images(
        "sample",
        settings=cfg,
        client=client,
        scene_ids={1, 2},
        image_provider="gemini_api",
        grid_mode="1x1",
    )
    assert len(result.scenes) == 2 and client.generate_image.call_count == 2
    assert all("Panel 1" not in r.prompt_used for r in result.scenes)


@pytest.mark.parametrize("final_fact", [None, 9, 5])
def test_thumbnail_is_single_and_metadata_reused(cfg, final_fact):
    from iciv.stage5_package import _ThumbnailQCPayload

    client = Mock()
    title = "How does a liquid grow spikes?"
    client.generate_structured.return_value = (
        _MetadataLLMResponse(
            title_candidates=[{"title": title, "curiosity_score": 8}] * 5,
            selected_title=title,
            thumbnail_hook_text="INVISIBLE FORCE",
            thumbnail_prompt="Axiom looks at the ferrofluid in the lab.",
            description="Magnetic fields give ferrofluid its remarkable shape.",
            tags=["physics", "magnet", "science", "fluids"],
            pinned_comment="What would you try?",
        ),
        "test",
    )
    run_stage5_package("sample", settings=cfg, client=client, grid_mode="2x2", metadata_only=True)
    queue = BatchDropProvider(cfg.run_dir("sample"))
    (job,) = queue.pending()
    assert (
        job.filename == "thumbnail_raw.png"
        and job.aspect_ratio == "16:9"
        and job.kind == "thumbnail"
    )
    Image.new("RGB", (640, 360), "purple").save(queue.inbox / "thumbnail_raw.jpg")
    if final_fact == 5:
        from iciv.stage5_package import _HookCorrection

        client.generate_structured.return_value = (
            _HookCorrection(corrected_hook_text="MAGNETIC SPIKES"),
            "test",
        )
    if final_fact:
        client.generate_vision_structured.side_effect = [
            (
                _ThumbnailQCPayload(
                    mobile_legibility=9,
                    character_match=9,
                    visual_pop=9,
                    fact_accuracy=score,
                    corrected_hook_text="" if final_fact == 5 else "MAGNETIC SPIKES",
                ),
                "vision",
            )
            for score in (4, final_fact)
        ]
    spec = run_stage5_package("sample", settings=cfg, client=client, skip_qc=not final_fact)
    if final_fact:
        first, second = client.generate_vision_structured.call_args_list
        assert "INVISIBLE FORCE" in first.kwargs["prompt"]
        assert "MAGNETIC SPIKES" in second.kwargs["prompt"]
        assert "idea.json" in first.kwargs["prompt"] and "storyboard.json" in first.kwargs["prompt"]
        assert spec.thumbnail_hook_text == "MAGNETIC SPIKES"
        assert spec.thumbnail_fact_accuracy == spec.thumbnail_qc_min_score == final_fact
        assert not BatchDropProvider(queue.run_dir).pending()
        if final_fact < 7:
            from iciv.stage5_upload import run_stage5_upload

            (queue.run_dir / "final.mp4").write_bytes(bytes(2048))
            with pytest.raises(RuntimeError, match="factual QC"):
                run_stage5_upload("sample", settings=cfg)
    assert Path(spec.thumbnail_16x9_path).is_file() and Path(spec.cover_9x16_path).is_file()
    assert Path(spec.thumbnail_16x9_path).stat().st_size < 1_800_000
    with Image.open(queue.run_dir / "thumbnail_raw.png") as raw:
        assert raw.mode == "RGB" and raw.format == "PNG"
    assert client.generate_structured.call_count == (2 if final_fact == 5 else 1)
    client.generate_image.assert_not_called()


def test_lower_caption_and_scrim():
    np = pytest.importorskip("numpy")
    from iciv.video_tools.captions import Captions, find_font
    from iciv.video_tools.tts_align import Word

    cap = Captions(
        [Word("STAY", 0, 0.4), Word("CURIOUS", 0.4, 0.8)], (540, 960), find_font(), "cyan"
    )
    blank = np.full((960, 540, 3), 255, dtype=np.uint8)
    frame = blank.copy()
    cap.draw(blank, -1)
    cap.draw(frame, 0.02)
    assert np.all(blank[: round(0.72 * 960)] == 255)
    assert 139 <= blank[-1, 0, 0] <= 141
    assert np.all(np.diff(blank[:, 0, 0].astype(int)) <= 0)
    y, x = np.where(np.any(frame != blank, axis=2))
    assert (min(y) + max(y)) / 2 == pytest.approx(960 * 0.76, abs=6)
    assert max(x) < 0.90 * 540
    assert np.any(np.all(frame == [255, 229, 0], axis=2))


def test_zero_quota_stops_api_and_queues_remaining(cfg):
    from iciv.gemini_client import GeminiClient

    api = object.__new__(GeminiClient)
    api.settings = cfg
    api.client = Mock()
    api.client.models.generate_content.side_effect = RuntimeError("Quota exceeded, limit: 0")
    run_stage3_images(
        "sample", settings=cfg, client=api, image_provider="gemini_api", grid_mode="auto"
    )
    api.client.models.generate_content.assert_called_once()
    jobs = BatchDropProvider(cfg.run_dir("sample")).pending()
    assert [job.scene_ids for job in jobs] == [
        [1],
        [2, 3, 4, 5],
        [6, 7, 8, 9],
        [10, 11, 12, 13],
        [14],
    ]


@pytest.mark.parametrize("ext", ["png", "jpg", "jpeg", "webp"])
def test_drop_format(cfg, ext):
    queue = BatchDropProvider(cfg.run_dir("sample"))
    queue.inbox.mkdir()
    source = queue.inbox / ("grid_02." + ext)
    Image.new("RGB", (80, 90), "red").save(source)
    target = queue.run_dir / "grid_02.png"
    queue.generate("", cfg.character_sheet_path, "9:16", target)
    with Image.open(target) as im:
        assert im.mode == "RGB" and im.format == "PNG"


def test_auto_and_explicit_clipflow(cfg):
    from iciv.image_providers.base import ProviderUnavailable

    run_stage3_images("sample", settings=cfg, image_provider="auto")
    assert len(BatchDropProvider(cfg.run_dir("sample")).pending()) == 5
    with pytest.raises(ProviderUnavailable, match="no verified still-image"):
        run_stage3_images("sample", settings=cfg, image_provider="clipflow")


def test_vertex(cfg, monkeypatch):
    from iciv.gemini_client import GeminiClient

    client = Mock()
    monkeypatch.setattr("iciv.gemini_client.genai.Client", client)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "example")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    GeminiClient(cfg)
    client.assert_called_once_with(vertexai=True, project="example", location="us-central1")


def test_auto_429(cfg):
    client = Mock()
    client.generate_image.side_effect = RuntimeError("429 quota")
    run_stage3_images("sample", settings=cfg, client=client, image_provider="auto")
    client.generate_image.assert_called_once()
    assert len(BatchDropProvider(cfg.run_dir("sample")).pending()) == 5


def test_watcher_upload_once(cfg, monkeypatch):
    import iciv.watch as watch
    from types import SimpleNamespace

    run = cfg.run_dir("sample")
    queue = BatchDropProvider(run)
    from iciv.image_providers.batch_drop import Job

    queue.jobs["grid_01.png"] = Job("grid_01.png", [1, 2], "9:16", "fixture", "grid")
    queue.save(cfg.character_sheet_path)
    grid().save(queue.inbox / "grid_01.jpeg")
    monkeypatch.setattr(watch.time, "sleep", lambda t: None)
    assert watch.wait_for_drop(run, "grid")
    queue.jobs.clear()
    queue.save(cfg.character_sheet_path)
    monkeypatch.setattr(watch, "run_stage3_images", Mock())
    monkeypatch.setattr(watch, "run_stage3b_vision_qc", Mock())
    monkeypatch.setattr(
        watch,
        "load_images_manifest",
        Mock(
            return_value=SimpleNamespace(
                scenes=[SimpleNamespace(scene_id=i, qc_passed=True) for i in range(1, 15)]
            )
        ),
    )
    monkeypatch.setattr(
        watch, "run_stage4_video", Mock(return_value=SimpleNamespace(status="completed"))
    )
    monkeypatch.setattr(
        watch,
        "run_stage5_package",
        Mock(return_value=SimpleNamespace(thumbnail_16x9_path="x", thumbnail_qc_min_score=9)),
    )
    upload = Mock()
    monkeypatch.setattr(watch, "run_stage5_upload", upload)
    monkeypatch.setattr("iciv.pipeline.get_settings", lambda: cfg)
    argv = ["--run-id", "sample", "--watch-inbox", "--upload", "--post-comment"]
    assert main(argv) == 0
    assert upload.call_args.kwargs["privacy_status"] == "unlisted"
    assert upload.call_args.kwargs["post_comment"]
    (run / "upload_receipt.json").write_text("{}")
    with pytest.raises(RuntimeError, match="duplicate"):
        main(argv)
    upload.assert_called_once()
