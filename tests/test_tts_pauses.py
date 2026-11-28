import subprocess
from pathlib import Path

from autopilot.providers.tts import EdgeTTSProvider, OpenAITTSProvider, _tighten_voice_pauses


def test_prepare_text_removes_double_space_blanks_and_handles_devanagari() -> None:
    edge_out = EdgeTTSProvider._prepare_text("First line.\nSecond line — test.\nThird line।\nFourth line")
    assert "  " not in edge_out
    assert "।!" not in edge_out
    assert "—" not in edge_out

    oa_out = OpenAITTSProvider._prepare_text("Sentence one.  Sentence two! — [cue] Sentence three.")
    assert "  " not in oa_out
    assert "[cue]" not in oa_out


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
