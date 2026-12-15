import json
import subprocess
from pathlib import Path

import pytest

from autopilot.config import Settings
from autopilot.models import SceneBeat, VideoPlan
from autopilot.providers.tts import EdgeTTSProvider, OpenAITTSProvider, _tighten_voice_pauses, validate_voice_audio
from autopilot.quality import QualityGate
from autopilot.render import FFmpegRenderer
from autopilot.state import StateStore


def test_prepare_text_removes_double_space_blanks_and_handles_devanagari() -> None:
    edge_out = EdgeTTSProvider._prepare_text("First line.\nSecond line — test.\nEarth’s “quote”।\nFourth line")
    assert "  " not in edge_out
    assert "।!" not in edge_out
    assert "—" not in edge_out
    assert "’" not in edge_out
    assert "“" not in edge_out

    oa_out = OpenAITTSProvider._prepare_text("Sentence one.  Sentence two! — [cue] Earth’s three.")
    assert "  " not in oa_out
    assert "[cue]" not in oa_out
    assert "’" not in oa_out


def test_tighten_voice_pauses_eliminates_long_silence_gaps(tmp_path: Path) -> None:
    sample = tmp_path / "gappy.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1.2",
            "-f", "lavfi", "-i", "sine=frequency=520:duration=0.6",
            "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]",
            "-map", "[a]",
            "-codec:a", "libmp3lame",
            "-q:a", "2",
            str(sample),
        ],
        check=True,
        capture_output=True,
    )

    _tighten_voice_pauses(sample, "ffmpeg")

    probe = subprocess.run(
        ["ffmpeg", "-i", str(sample), "-af", "silencedetect=noise=-35dB:d=0.35", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    assert "silence_duration:" not in (probe.stderr or "")


def test_validate_voice_audio_flags_long_dead_gap(tmp_path: Path) -> None:
    broken = tmp_path / "broken.mp3"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=2.2",
            "-f", "lavfi", "-i", "sine=frequency=520:duration=0.6",
            "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]",
            "-map", "[a]", "-codec:a", "libmp3lame", "-q:a", "2", str(broken),
        ],
        check=True,
        capture_output=True,
    )
    gaps = validate_voice_audio(broken, "ffmpeg", max_silence_sec=1.35)
    assert gaps and gaps[0][1] >= 1.8


def test_renderer_fallback_outputs_48khz_stereo_with_zero_pts_gaps(tmp_path: Path) -> None:
    voice = tmp_path / "voice.mp3"
    bgm = tmp_path / "bgm.wav"
    out = tmp_path / "out.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=3.5", "-ar", "24000", "-ac", "1", "-c:a", "libmp3lame", str(voice)],
        check=True,
        capture_output=True,
    )
    renderer = FFmpegRenderer("ffmpeg", "ffprobe")
    renderer._generate_ambient_bgm(bgm, duration=4.0, channel_profile="curioaxiom")
    renderer._fallback(voice, out, 3.5, vertical=True, captions_path=None, bgm_path=bgm, channel_profile="curioaxiom")

    stream_info = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=sample_rate,channels", "-of", "json", str(out)],
        check=True,
        capture_output=True,
        text=True,
    )
    streams = json.loads(stream_info.stdout)["streams"]
    assert streams[0]["sample_rate"] == "48000"
    assert streams[0]["channels"] == 2
    renderer.verify_audio_continuity(out)


def test_renderer_verify_audio_continuity_rejects_silence_hole(tmp_path: Path) -> None:
    broken_mp4 = tmp_path / "hole.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=0x0B1020:s=320x240:r=30:d=3.4",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=2.2",
            "-f", "lavfi", "-i", "sine=frequency=520:duration=0.6",
            "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(broken_mp4),
        ],
        check=True,
        capture_output=True,
    )
    renderer = FFmpegRenderer("ffmpeg", "ffprobe")
    with pytest.raises(RuntimeError, match="silence gap|packet timestamp gap"):
        renderer.verify_audio_continuity(broken_mp4)


def test_quality_gate_allows_gta6hub_gameplay_steal_terms(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "history.json")
    gate = QualityGate(Settings(channel_profile="gta6hub", min_research_sources=1), store)
    scenes = [SceneBeat(narration=f"GTA 6 beat {i} shows fast action on Vice City streets.", visual_query=f"gta6 shot {i}") for i in range(10)]
    plan = VideoPlan(
        topic="GTA 6 car mechanics",
        angle="gameplay",
        format="short",
        hook="Rockstar rebuilt how you steal supercars in GTA 6.",
        script=" ".join(["Rockstar rebuilt how you steal supercars in GTA 6 with realistic hotwiring."] + [s.narration for s in scenes]),
        title="GTA 6: Insane New Car Theft Mechanics!",
        description="Breakdown of GTA 6 vehicle theft mechanics and gameplay upgrades.",
        thumbnail_brief="GTA 6 supercar chase",
        thumbnail_text="NEW CAR TECH",
        visual_queries=[f"gta6 clip {i}" for i in range(10)],
        scenes=scenes,
    )
    from autopilot.models import ResearchPack, ResearchSource
    research = ResearchPack(
        topic="GTA 6 car mechanics",
        category="gaming",
        summary="Vehicle mechanics in GTA 6.",
        research_notes="Vehicle mechanics details.",
        confidence_score=90.0,
        sources=[ResearchSource(title="GTA 6", publisher="Rockstar", url="https://www.rockstargames.com/VI", snippet="GTA 6 trailer details.")],
    )
    result = gate.evaluate(plan, research, strict=True)
    assert not any("Risky" in e for e in result.errors)
