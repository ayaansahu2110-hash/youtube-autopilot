"""Rhubarb Lip Sync wrapper with resilient RMS-amplitude fallback."""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

VALID_VISEMES = ("A", "B", "C", "D", "E", "F", "G", "H", "X")


@dataclass(frozen=True)
class MouthCue:
    start: float
    end: float
    value: str


def find_rhubarb_binary() -> Path | None:
    """Locate rhubarb executable via RHUBARB_BINARY, PATH, or repo .tools/rhubarb/."""
    env_bin = os.getenv("RHUBARB_BINARY", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file():
            return p
    on_path = shutil.which("rhubarb")
    if on_path:
        return Path(on_path)
    repo_root = Path(__file__).resolve().parent.parent.parent
    exe = "rhubarb.exe" if platform.system().lower() == "windows" else "rhubarb"
    tools_dir = repo_root / ".tools" / "rhubarb"
    if tools_dir.is_dir():
        direct = tools_dir / exe
        if direct.is_file():
            return direct
        for hit in tools_dir.rglob(exe):
            if hit.is_file():
                return hit
    return None


def _rms_fallback_cues(wav_path: Path, step_sec: float = 0.04) -> list[MouthCue]:
    """Fast amplitude-based viseme approximation used ONLY if rhubarb binary is unavailable."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if sw == 2:
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        samples = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    if ch > 1:
        samples = samples.reshape(-1, ch).mean(axis=1)
    if samples.size == 0:
        return [MouthCue(0.0, 0.1, "X")]

    block = max(1, int(round(sr * step_sec)))
    n_blocks = int(np.ceil(samples.size / block))
    padded = np.pad(samples, (0, n_blocks * block - samples.size))
    rms = np.sqrt(np.mean(padded.reshape(n_blocks, block) ** 2, axis=1))
    peak = max(float(np.percentile(rms, 98)), 0.02)
    norm = np.clip(rms / peak, 0.0, 1.5)

    # Alternate open vowel shapes naturally on sustained loud syllables so it never looks stuck.
    open_cycle = ("C", "E", "G", "B")
    cues: list[MouthCue] = []
    for i, val in enumerate(norm):
        t0 = i * step_sec
        t1 = min(samples.size / sr, (i + 1) * step_sec)
        if val < 0.08:
            v = "X"
        elif val < 0.22:
            v = "A"
        elif val < 0.44:
            v = "F" if (i % 3 == 0) else "B"
        elif val < 0.72:
            v = open_cycle[i % len(open_cycle)]
        else:
            v = "D" if (i % 2 == 0) else "H"
        if cues and cues[-1].value == v:
            cues[-1] = MouthCue(cues[-1].start, t1, v)
        else:
            cues.append(MouthCue(t0, t1, v))
    return cues or [MouthCue(0.0, samples.size / sr, "X")]


def analyze_lip_sync(
    wav_path: Path,
    script_text: str,
    *,
    work_dir: Path | None = None,
    allow_fallback: bool = True,
) -> tuple[list[MouthCue], str]:
    """Run Rhubarb Lip Sync on `wav_path` and return (mouth_cues, engine_name).

    `engine_name` is `"rhubarb"` when the real binary ran, or `"rms_fallback"`.
    """
    wav_path = Path(wav_path)
    if not wav_path.is_file():
        raise FileNotFoundError(f"Audio file not found for lip-sync: {wav_path}")
    work = Path(work_dir) if work_dir else wav_path.parent
    work.mkdir(parents=True, exist_ok=True)
    binary = find_rhubarb_binary()
    if binary is None:
        if not allow_fallback:
            raise RuntimeError(
                "Rhubarb binary not found. Run `python scripts/install_rhubarb.py` or set RHUBARB_BINARY."
            )
        logger.warning("[RhubarbSync] Binary not found; using RMS-amplitude fallback.")
        return _rms_fallback_cues(wav_path), "rms_fallback"

    dialog_file = work / "rhubarb_dialog.txt"
    out_json = work / "rhubarb_cues.json"
    dialog_file.write_text((script_text or "").strip(), encoding="utf-8")

    cmd = [
        str(binary),
        "-f",
        "json",
        "--dialogFile",
        str(dialog_file),
        "--extendedShapes",
        "GHX",
        "-r",
        "phonetic",
        "-o",
        str(out_json),
        str(wav_path),
    ]
    # Try pocketSphinx first for English script alignment; fall back to phonetic if it errors.
    cmd_ps = [
        str(binary),
        "-f",
        "json",
        "--dialogFile",
        str(dialog_file),
        "--extendedShapes",
        "GHX",
        "-o",
        str(out_json),
        str(wav_path),
    ]
    proc = subprocess.run(cmd_ps, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not out_json.is_file():
        logger.warning(
            "[RhubarbSync] Default recognizer returned %s; retrying with phonetic recognizer.",
            proc.returncode,
        )
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not out_json.is_file():
        if not allow_fallback:
            raise RuntimeError(f"Rhubarb failed (rc={proc.returncode}): {proc.stderr[-600:]}")
        logger.warning("[RhubarbSync] Execution failed (%s); falling back to RMS.", proc.stderr[-240:])
        return _rms_fallback_cues(wav_path), "rms_fallback"

    payload = json.loads(out_json.read_text(encoding="utf-8"))
    raw_cues = payload.get("mouthCues") or []
    cues: list[MouthCue] = []
    for item in raw_cues:
        val = str(item.get("value", "X")).upper()
        if val not in VALID_VISEMES:
            val = "X"
        cues.append(MouthCue(float(item["start"]), float(item["end"]), val))
    if not cues:
        return _rms_fallback_cues(wav_path), "rms_fallback"
    logger.info("[RhubarbSync] Generated %d syllable-accurate mouth cues via %s.", len(cues), binary.name)
    return cues, "rhubarb"


def cues_to_frame_visemes(cues: list[MouthCue], total_frames: int, fps: int) -> list[str]:
    """Sample mouth cue list at exact video frame midpoints."""
    if not cues or total_frames <= 0:
        return ["X"] * max(0, total_frames)
    out: list[str] = []
    idx = 0
    n = len(cues)
    for f in range(total_frames):
        t = (f + 0.5) / fps
        while idx + 1 < n and cues[idx].end <= t:
            idx += 1
        cue = cues[idx]
        out.append(cue.value if cue.start <= t < cue.end + 0.05 else "X")
    return out
