"""Unit tests for the $0 cloud-native Axiom talking puppet pipeline."""

from __future__ import annotations

import base64
import io
import json
import wave
from pathlib import Path

import httpx
import numpy as np
from PIL import Image

from iciv.config import ICIVSettings
from iciv.image_providers import ImageSession
from iciv.image_providers.base import ProviderUnavailable
from iciv.image_providers.cloudflare_flux import (
    FALLBACK_MODEL,
    PRIMARY_MODEL,
    CloudflareFluxProvider,
)
from iciv.image_providers.pexels_fallback import PexelsFallbackProvider
from iciv.video_tools.cloud_puppet_renderer import (
    AxiomPuppetRig,
    MovingBackground,
    map_expression_to_pose,
)
from iciv.video_tools.rhubarb_sync import (
    MouthCue,
    analyze_lip_sync,
    cues_to_frame_visemes,
)


def _make_wav(path: Path, duration_sec: float = 1.2, sr: int = 16000) -> Path:
    t = np.linspace(0, duration_sec, int(sr * duration_sec), endpoint=False)
    env = np.where((t > 0.15) & (t < 0.95), 0.55, 0.01)
    pcm = (np.sin(2 * np.pi * 240 * t) * env * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setparams((1, 2, sr, 0, "NONE", "not compressed"))
        wf.writeframes(pcm.tobytes())
    return path


def _png_bytes(size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (0, 229, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_rhubarb_rms_fallback_and_frame_sampling(tmp_path: Path, monkeypatch) -> None:
    wav = _make_wav(tmp_path / "speech.wav")
    monkeypatch.setattr("iciv.video_tools.rhubarb_sync.find_rhubarb_binary", lambda: None)
    cues, engine = analyze_lip_sync(wav, "Hello science world!", work_dir=tmp_path)
    assert engine == "rms_fallback"
    assert len(cues) >= 2
    visemes = cues_to_frame_visemes(cues, total_frames=36, fps=30)
    assert len(visemes) == 36
    assert set(visemes).issubset({"A", "B", "C", "D", "E", "F", "G", "H", "X"})
    # Silence at start -> X; speech in middle -> active non-X viseme
    assert visemes[0] == "X"
    assert any(v != "X" for v in visemes[8:26])


def test_cues_to_frame_visemes_exact_boundaries() -> None:
    cues = [MouthCue(0.0, 0.2, "A"), MouthCue(0.2, 0.5, "D")]
    frames = cues_to_frame_visemes(cues, total_frames=6, fps=10)
    assert frames == ["A", "A", "D", "D", "D", "X"]


def test_cloudflare_flux_missing_secrets_raises(tmp_path: Path) -> None:
    prov = CloudflareFluxProvider(account_id="", api_token="")
    try:
        prov.generate("a prism splitting light", tmp_path / "sheet.png", "4:3", tmp_path / "out.png")
    except ProviderUnavailable:
        return
    raise AssertionError("Expected ProviderUnavailable when Cloudflare secrets are empty")


def test_cloudflare_flux_primary_json_and_fallback(tmp_path: Path) -> None:
    png_b64 = base64.b64encode(_png_bytes((128, 96), (20, 180, 220))).decode("ascii")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if PRIMARY_MODEL in request.url.path:
            return httpx.Response(503, json={"errors": [{"message": "temporary overload"}]})
        assert FALLBACK_MODEL in request.url.path
        return httpx.Response(200, json={"success": True, "result": {"image": png_b64}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    prov = CloudflareFluxProvider(account_id="acct123", api_token="tok456", client=client)
    out = tmp_path / "fact.png"
    used = prov.generate("a superfluid climbing a glass beaker", tmp_path / "sheet.png", "4:3", out)
    prov.close()

    assert used == f"cloudflare:{FALLBACK_MODEL}"
    assert out.is_file()
    with Image.open(out) as im:
        assert im.size == (1024, 768)
    assert any(PRIMARY_MODEL in c for c in calls)
    assert any(FALLBACK_MODEL in c for c in calls)


def test_pexels_fallback_procedural_when_no_key(tmp_path: Path) -> None:
    prov = PexelsFallbackProvider(api_key="")
    out = tmp_path / "proc.png"
    used = prov.generate("quantum tunneling barrier", tmp_path / "sheet.png", "4:3", out)
    prov.close()
    assert used == "procedural:science_card"
    assert out.is_file()
    with Image.open(out) as im:
        assert im.size == (1024, 768)


def test_image_session_prefer_cloud_routing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    cfg = ICIVSettings(runs_dir=tmp_path / "runs", temp_work_dir=tmp_path / "tmp")
    with ImageSession(cfg, "r1", provider="auto", prefer_cloud=True) as sess:
        assert type(sess.backend).__name__ == "PexelsFallbackProvider"

    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
    with ImageSession(cfg, "r2", provider="auto", prefer_cloud=True) as sess:
        assert type(sess.backend).__name__ == "CloudflareFluxProvider"


def test_axiom_puppet_rig_and_moving_background() -> None:
    rig_dir = Path(__file__).resolve().parent.parent / "assets" / "axiom_rig"
    assert (rig_dir / "rig_config.json").is_file()
    assert (rig_dir / "rig_preview.png").is_file()

    rig = AxiomPuppetRig(rig_dir, target_height=400)
    for pose in ("explaining", "shocked", "curious", "smirk"):
        for vis in ("A", "D", "X"):
            sp = rig.sprite(pose, vis, "closed" if vis == "X" else "open")
            assert sp.ndim == 3 and sp.shape[2] == 4
            assert sp.shape[0] == 400
            assert np.any(sp[:, :, 3] > 200)

    assert map_expression_to_pose("mind-blown shock") == "shocked"
    assert map_expression_to_pose("curious examining") == "curious"
    assert map_expression_to_pose("confident smirk") == "smirk"
    assert map_expression_to_pose("neutral host", scene_index=2) == "explaining"

    bg = MovingBackground((270, 480), bg_video=None)
    f0 = bg.frame(0.0)
    f1 = bg.frame(1.5)
    bg.close()
    assert f0.shape == (480, 270, 3)
    # Continuous motion: frames must differ significantly (no static slideshow freeze!).
    assert float(np.mean(np.abs(f1.astype(np.float32) - f0.astype(np.float32)))) > 0.5
