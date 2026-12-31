"""Reconcile Whisper timings with the spelling and punctuation in the script."""

import asyncio
import json
import logging
import re
import wave
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from iciv.config import ICIVSettings
from iciv.schemas import SceneSpec

from .media import HZ, ffmpeg

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Word:
    text: str
    start: float
    end: float
    estimated: bool = False


def reconcile(line: str, heard: list[Word], duration: float):
    tokens = line.split()

    def norm(s):
        return re.sub(r"[\W_]+", "", s.casefold())

    matcher = SequenceMatcher(
        None, list(map(norm, tokens)), [norm(w.text) for w in heard], autojunk=False
    )
    # Map script words to exact intervals where possible. Distribute substitutions
    # (e.g. a number read aloud) over the corresponding spoken span.
    spans = []
    for op, i, j, a, b in matcher.get_opcodes():
        if i == j:
            continue
        if op == "equal":
            spans.extend(
                Word(t, w.start, w.end) for t, w in zip(tokens[i:j], heard[a:b], strict=True)
            )
            continue
        left = heard[a].start if a < b else (heard[a - 1].end if a else 0)
        right = heard[b - 1].end if a < b else (heard[b].start if b < len(heard) else duration)
        edges = np.linspace(left, right, j - i + 1)
        spans.extend(
            Word(t, float(x), float(y), True)
            for t, x, y in zip(tokens[i:j], edges[:-1], edges[1:], strict=True)
        )
    # Whisper occasionally returns zero-duration tokens. Reserve room for them
    # without moving later valid anchors unless they overlap.
    gap = min(0.055, duration / len(tokens))
    result = []
    cursor = 0.0
    for i, w in enumerate(spans):
        latest = duration - gap * (len(spans) - i)
        start = max(cursor, min(w.start, latest))
        end = min(duration, max(start + gap, min(w.end, latest + gap)))
        adjusted = abs(start - w.start) > 0.001 or abs(end - w.end) > 0.001
        result.append(Word(w.text, float(start), float(end), bool(w.estimated or adjusted)))
        cursor = end
    return result


BLOCK = HZ // 200


def levels(x):
    padded = np.pad(x, (0, -len(x) % BLOCK))
    return np.sqrt(np.mean(padded.reshape(-1, BLOCK) ** 2, axis=1))


def clean_voice(x):
    """Keep 25 ms handles and shorten interior pauses longer than 180 ms."""
    if not x.size or not np.isfinite(x).all():
        raise ValueError("Invalid narration audio")
    if x.size >= 300 * HZ:
        raise ValueError("Split narration into scenes shorter than 5 minutes")
    rms = levels(x)
    active = np.flatnonzero(rms > max(0.0001, rms.max() * 0.012))
    if not active.size:
        raise ValueError("Narration contains only silence")
    start = max(0, (active[0] - 5) * BLOCK)
    parts = []
    for k in np.flatnonzero(np.diff(active) > 37):
        parts.append(x[start : (active[k] + 13) * BLOCK])
        start = (active[k + 1] - 12) * BLOCK
    parts.append(x[start : (active[-1] + 6) * BLOCK])
    # Small fades on the quiet sides of each edit suppress clicks.
    for part in parts:
        n = min(len(part) // 2, HZ // 500)
        if n:
            ramp = np.linspace(0, 1, n)
            part[:n] *= ramp
            part[-n:] *= ramp[::-1]
    y = np.concatenate(parts)
    y *= min(0.82 / np.abs(y).max(), 0.14 / np.sqrt(np.mean(rms[active] ** 2)))
    if len(y) < HZ // 10:
        raise ValueError("Narration shorter than 100 ms")
    return y


@dataclass(frozen=True)
class Clip:
    spec: SceneSpec
    start: int
    samples: int
    fps: int

    @property
    def first_frame(self):
        return (self.start * self.fps + HZ // 2) // HZ

    @property
    def end_frame(self):
        return ((self.start + self.samples) * self.fps + HZ // 2) // HZ


def synthesize(scenes: list[SceneSpec], work: Path, cfg: ICIVSettings, fps: int) -> list[Clip]:
    """Write one PCM stream. Only the current scene is decoded in memory."""
    from autopilot.providers.tts import EdgeTTSProvider

    voice = EdgeTTSProvider(cfg.tts_voice, rate=cfg.tts_rate, pitch="+0Hz")
    clips = []
    cursor = 0
    with wave.open(str(work / "narration.wav"), "wb") as out:
        out.setparams((1, 2, HZ, 0, "NONE", "not compressed"))
        for scene in scenes:
            logger.info("Synthesizing scene %02d with %s", scene.scene_id, cfg.tts_voice)
            path = work / f"voice_{scene.scene_id:02d}.mp3"
            # Reuse the provider's punctuation and retries, bypassing its paid
            # Gemini fallback and lossy MP3-to-MP3 silence trimming.
            asyncio.run(voice._save_edge_with_retry(scene.spoken_line, path))
            data = ffmpeg(
                "-i", path, "-ac", "1", "-ar", str(HZ), "-f", "f32le", "pipe:1", capture=True
            )
            pcm = clean_voice(np.frombuffer(data, dtype="<f4").copy())
            out.writeframesraw((pcm * 32767).astype("<i2").tobytes())
            clips.append(Clip(scene, cursor, len(pcm), fps))
            cursor += len(pcm)
    return clips


def _load_model(cfg):
    from faster_whisper import WhisperModel
    from faster_whisper.utils import download_model

    name = cfg.whisper_model
    if not Path(name).is_dir():
        try:
            name = download_model(name, local_files_only=True)
        except OSError:
            # Persistent model weights are shared by runs on the configured drive.
            cache = str(cfg.temp_work_dir / "iciv" / "models")
            try:
                name = download_model(name, cache_dir=cache, local_files_only=True)
            except OSError:
                name = download_model(name, cache_dir=cache)
    return WhisperModel(
        name, device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True
    )


def align(clips: list[Clip], work: Path, cfg: ICIVSettings) -> list[list[Word]]:
    """Recognize contiguous groups of complete scenes and return absolute word times."""
    from scipy.signal import resample_poly

    model = _load_model(cfg)

    def recognize(audio, script_text):
        segments, _ = model.transcribe(
            resample_poly(audio, 1, 3),
            initial_prompt=script_text,
            language="en",
            beam_size=1,
            word_timestamps=True,
            temperature=0,
            condition_on_previous_text=False,
        )
        return [Word(w.word, w.start, w.end) for seg in segments for w in seg.words or []]

    timings = []
    with wave.open(str(work / "narration.wav"), "rb") as stream:
        first = 0
        while first < len(clips):
            # Cap the mel spectrogram size for long-form projects.
            end = first + 1
            start = clips[first].start
            while end < len(clips) and clips[end].start + clips[end].samples - start <= HZ * 26:
                end += 1
            samples = clips[end - 1].start + clips[end - 1].samples - start
            pcm = np.frombuffer(stream.readframes(samples), dtype="<i2").astype(np.float32) / 32768
            # Limit the prompt to this audio window so later scenes cannot bias recognition.
            script_text = " ".join(c.spec.spoken_line.strip() for c in clips[first:end])
            heard = recognize(pcm, script_text)
            if not heard:
                raise RuntimeError(f"Whisper found no speech starting at scene {first + 1}")
            for clip in clips[first:end]:
                offset = (clip.start - start) / HZ
                duration = clip.samples / HZ
                local = [
                    Word(w.text, w.start - offset, w.end - offset)
                    for w in heard
                    if offset <= (w.start + w.end) / 2 < offset + duration
                ]
                words = reconcile(clip.spec.spoken_line, local, duration)
                # Words at hard scene cuts can land in the adjacent scene. Retry only
                # affected clips, using their exact sample boundaries and local prompt.
                missing = sum(w.estimated for w in words)
                if missing and end - first > 1:
                    pos = clip.start - start
                    isolated = recognize(pcm[pos : pos + clip.samples], clip.spec.spoken_line)
                    candidate = reconcile(clip.spec.spoken_line, isolated, duration)
                    if sum(w.estimated for w in candidate) < missing:
                        words = candidate
                timings.append(
                    [
                        Word(
                            w.text, clip.start / HZ + w.start, clip.start / HZ + w.end, w.estimated
                        )
                        for w in words
                    ]
                )
            first = end
    (work / "words.json").write_text(
        json.dumps(
            [
                {
                    "scene_id": c.spec.scene_id,
                    "start_sec": c.start / HZ,
                    "duration_ms": c.samples * 1000 / HZ,
                    "words": [asdict(w) for w in words],
                }
                for c, words in zip(clips, timings, strict=True)
            ],
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return timings
