"""Local SFX, speech-triggered music envelope and two-pass mastering."""

import json
import logging
import math
import os
import subprocess
import wave
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.signal import butter, chirp, sosfilt

from .media import FFMPEG, HZ, ffmpeg
from .tts_align import BLOCK, levels

logger = logging.getLogger(__name__)
TARGET = "loudnorm=I=-14:TP=-1.5:LRA=11"


def duck_gain(x):
    """Smooth gain in linear amplitude, with lookahead and a short release."""
    rms = levels(x)
    speaking = (rms > max(0.001, rms.max() * 0.025)).astype(float)
    # Extend activity by 50 ms before and 125 ms after each speech block.
    hold = np.convolve(speaking, np.ones(36), "full")[10 : 10 + len(rms)].clip(0, 1)
    env = np.convolve(np.pad(hold, 6, mode="edge"), np.ones(13) / 13, "valid")
    return np.interp(np.arange(len(x)), np.arange(len(env)) * BLOCK, 10 ** ((-12 - 10 * env) / 20))


def procedural(cue: str) -> np.ndarray:
    length = {"whoosh": 0.34, "pop": 0.145, "bass_drop": 0.58, "riser": 0.65, "ding": 0.48}[cue]
    t = np.arange(round(HZ * length)) / HZ
    u = t / length
    if cue in ("whoosh", "riser"):
        noise = np.random.default_rng(8).standard_normal(t.size)
        band = butter(3, [280, 4200], btype="bandpass", fs=HZ, output="sos")
        y = sosfilt(band, noise)
        if cue == "riser":
            y = (y + 0.35 * chirp(t, 200, length, 1250, method="quadratic")) * u**2
        else:
            y *= np.sin(np.pi * u) ** 2
    elif cue == "ding":
        y = (np.sin(2 * np.pi * 1170 * t) + 0.22 * np.sin(2 * np.pi * 2343 * t)) * np.exp(-9 * t)
    elif cue == "pop":
        y = chirp(t, 830, length, 190) * np.exp(-32 * t)
    else:
        y = chirp(t, 105, length, 36, method="logarithmic") * np.exp(-5 * t)
    y *= np.minimum(t / 0.005, 1) * np.minimum((length - t) / 0.03, 1)
    return (y / np.max(np.abs(y))).astype(np.float32)


def effect(cue, folder):
    path = folder / f"{cue}.wav"
    if path.is_file():
        try:
            raw = ffmpeg(
                "-i",
                path,
                "-t",
                "5",
                "-ar",
                str(HZ),
                "-ac",
                "1",
                "-f",
                "f32le",
                "pipe:1",
                capture=True,
            )
            y = np.frombuffer(raw, dtype="<f4")
            if y.size and np.isfinite(y).all() and np.any(y):
                return y / np.max(np.abs(y))
        except RuntimeError as exc:
            logger.warning("Cannot read %s (%s), synthesizing instead", path, exc)
        return procedural(cue)
    y = procedural(cue)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            wavfile.write(stream, HZ, (y * 28672).astype("<i2"))
    except OSError as exc:
        logger.warning("Using in-memory effect for %s (%s)", cue, exc)
    return y


def _buses(clips, work, assets, music):
    effects = {}
    with (
        wave.open(str(work / "narration.wav"), "rb") as source,
        wave.open(str(work / "effects.wav"), "wb") as fx,
        wave.open(str(work / "duck.wav"), "wb") as gain,
    ):
        for bus in (fx, gain):
            bus.setparams((1, 2, HZ, 0, "NONE", "not compressed"))
        for clip in clips:
            y = np.zeros(clip.samples, np.float32)
            cue = clip.spec.sfx_cue
            if cue != "none":
                if cue not in effects:
                    effects[cue] = effect(cue, assets / "sfx")
                sample = effects[cue]
                n = min(len(y), len(sample))
                y[:n] = sample[:n] * 0.14
                fade = min(HZ // 50, n)
                y[n - fade : n] *= np.linspace(1, 0, fade)
            fx.writeframesraw((y * 32767).astype("<i2").tobytes())
            if music:
                spoken = (
                    np.frombuffer(source.readframes(clip.samples), dtype="<i2").astype(np.float32)
                    / 32768
                )
                gain.writeframesraw((duck_gain(spoken) * 32767).astype("<i2").tobytes())


def _stats(args):
    result = subprocess.run(
        [*FFMPEG, "-loglevel", "info", "-nostats", *args, "-f", "null", "-"],
        capture_output=True,
        text=True,
        encoding="utf8",
        errors="replace",
        check=False,
    )
    log = result.stderr
    if result.returncode or "{" not in log:
        raise RuntimeError(f"Cannot analyze loudness: {log[-1200:]}")
    stats = json.loads(log[log.rindex("{") : log.rindex("}") + 1])
    if not math.isfinite(float(stats["input_i"])):
        raise ValueError("No measurable audio loudness. Check the spoken lines and narration.")
    return stats


def loudness(path: Path) -> float:
    return float(_stats(["-i", path, "-vn", "-af", TARGET + ":print_format=json"])["input_i"])


def master(clips, work: Path, assets: Path) -> Path:
    """Measure and replay the same graph for two-pass integrated normalization."""
    music_dirs = [assets / "music"]
    if os.getenv("ICIV_MUSIC", "").lower() == "bgm":
        music_dirs.append(assets / "bgm")
    elif os.getenv("ICIV_MUSIC", "").lower() == "off":
        music_dirs.clear()
    music = next(
        (
            p
            for d in music_dirs
            if d.is_dir()
            for p in sorted(d.glob("*"))
            if p.is_file()
            and p.suffix.lower() in {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"}
        ),
        None,
    )
    if music:
        logger.info("Ducking music from %s", music)
    _buses(clips, work, assets, music)
    total = clips[-1].start + clips[-1].samples
    inputs = ["-i", work / "narration.wav", "-i", work / "effects.wav"]
    graph = "[0:a]pan=stereo|c0=c0|c1=c0[v];[1:a]pan=stereo|c0=c0|c1=c0[s];"
    buses = "[v][s]"
    if music:
        inputs.extend(["-stream_loop", "-1", "-i", music, "-i", work / "duck.wav"])
        graph += (
            "[2:a]aresample=48000,aformat=channel_layouts=stereo[m];"
            "[3:a]pan=stereo|c0=c0|c1=c0[g];"
            f"[m][g]amultiply,afade=t=out:st={max(0, total / HZ - 0.3)}:d=0.3[bed];"
        )
        buses += "[bed]"
    # Leave headroom for loudnorm's linear gain even when a cue lands on
    # a plosive. Compensate the lookahead delay to preserve sample timing.
    graph += (
        f"{buses}amix=inputs={3 if music else 2}:duration=first:normalize=0,"
        f"alimiter=limit=0.65:attack=5:release=70:level=0:latency=1,{TARGET}"
    )
    stats = _stats([*inputs, "-filter_complex", graph + ":print_format=json"])
    graph += (
        f":measured_I={stats['input_i']}:measured_LRA={stats['input_lra']}"
        f":measured_TP={stats['input_tp']}:measured_thresh={stats['input_thresh']}"
        f":offset={stats['target_offset']}:linear=true,aresample={HZ},"
        f"apad=whole_len={total},atrim=end_sample={total}[master]"
    )
    path = work / "master.wav"
    ffmpeg(*inputs, "-filter_complex", graph, "-map", "[master]", "-c:a", "pcm_s16le", path)
    return path
