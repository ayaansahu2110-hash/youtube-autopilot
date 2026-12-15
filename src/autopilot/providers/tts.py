import asyncio
import base64
import logging
import re
import subprocess
from pathlib import Path

import edge_tts

logger = logging.getLogger(__name__)


def _normalize_speech_punctuation(text: str) -> str:
    """Normalize typographic punctuation so TTS engines never stall on Unicode glyphs."""
    cleaned = text.replace("\u00a0", " ")
    cleaned = cleaned.replace("’", "'").replace("‘", "'")
    cleaned = cleaned.replace("“", '"').replace("”", '"')
    cleaned = cleaned.replace(" — ", ", ").replace(" – ", ", ")
    cleaned = cleaned.replace("—", ", ").replace("–", "-")
    return cleaned


def validate_voice_audio(
    audio_path: Path,
    ffmpeg_binary: str = "ffmpeg",
    *,
    max_silence_sec: float = 1.35,
) -> list[tuple[float, float]]:
    """Return any unexpected mid-speech silence intervals (start_sec, duration_sec)."""
    if not audio_path.exists() or audio_path.stat().st_size < 512:
        return []
    try:
        probe = subprocess.run(
            [
                ffmpeg_binary,
                "-i",
                str(audio_path),
                "-af",
                f"silencedetect=noise=-45dB:d={max_silence_sec:.2f}",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
        )
    except OSError:
        return []

    gaps: list[tuple[float, float]] = []
    pending_start: float | None = None
    for line in (probe.stderr or "").splitlines():
        m_start = re.search(r"silence_start:\s*([0-9.]+)", line)
        if m_start:
            pending_start = float(m_start.group(1))
            continue
        m_end = re.search(r"silence_duration:\s*([0-9.]+)", line)
        if m_end:
            dur = float(m_end.group(1))
            gaps.append((pending_start if pending_start is not None else 0.0, dur))
            pending_start = None
    return gaps


def _tighten_voice_pauses(
    audio_path: Path,
    ffmpeg_binary: str = "ffmpeg",
    *,
    max_pause_sec: float = 0.24,
    threshold_db: str = "-42dB",
) -> None:
    """Trim dead leading/trailing air, cap sentence blanks, and standardize to 48kHz."""
    if not audio_path.exists() or audio_path.stat().st_size < 512:
        return
    tight_path = audio_path.with_name(f"{audio_path.stem}.tight{audio_path.suffix}")
    af = (
        f"silenceremove=start_periods=1:start_duration=0.02:start_threshold={threshold_db}:"
        f"stop_periods=-1:stop_duration={max_pause_sec:.2f}:stop_threshold={threshold_db},"
        "aresample=48000:async=1"
    )
    try:
        subprocess.run(
            [
                ffmpeg_binary,
                "-y",
                "-i",
                str(audio_path),
                "-af",
                af,
                "-ar",
                "48000",
                "-ac",
                "1",
                "-codec:a",
                "libmp3lame",
                "-q:a",
                "2",
                str(tight_path),
            ],
            check=True,
            capture_output=True,
        )
        if tight_path.exists() and tight_path.stat().st_size > 256:
            tight_path.replace(audio_path)
    except (subprocess.CalledProcessError, OSError):
        pass
    finally:
        tight_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# OpenAI TTS Provider — highest quality, most human-like, used for GTA6Hub
# ---------------------------------------------------------------------------

class OpenAITTSProvider:
    """
    Premium TTS using OpenAI's tts-1-hd model.
    Significantly more human-like than Edge TTS — natural breath, rhythm, emotion.
    Used for GTA6Hub where vocal quality is a core differentiator.
    """

    VOICE_MAP = {
        # Best voices for gaming / energetic commentary
        "onyx": "onyx",    # Deep, authoritative, male — perfect for GTA gaming channel
        "echo": "echo",    # Clear, confident male
        "fable": "fable",  # British male, great for storytelling
        "nova": "nova",    # Energetic female
        "shimmer": "shimmer",  # Warm female
        "alloy": "alloy",  # Neutral, versatile
    }

    def __init__(
        self,
        voice: str = "onyx",
        *,
        model: str = "tts-1-hd",
        speed: float = 1.08,  # Slightly faster — gaming energy pace
        openai_api_key: str | None = None,
        ffmpeg_binary: str = "ffmpeg",
        # Fallback TTS if OpenAI fails
        fallback_voice: str = "en-US-GuyNeural",
        fallback_rate: str = "+3%",
        fallback_pitch: str = "-1Hz",
        gemini_api_key: str | None = None,
    ):
        self.voice = voice if voice in self.VOICE_MAP else "onyx"
        self.model = model
        self.speed = speed
        self.openai_api_key = openai_api_key
        self.ffmpeg_binary = ffmpeg_binary
        self.fallback_voice = fallback_voice
        self.fallback_rate = fallback_rate
        self.fallback_pitch = fallback_pitch
        self.gemini_api_key = gemini_api_key

    @staticmethod
    def _prepare_text(text: str) -> str:
        """Clean and format text for tight, natural speech without dead blanks."""
        cleaned = _normalize_speech_punctuation(re.sub(r"\[.*?\]", "", text))
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        cleaned = re.sub(r"([.!?।॥])\s+", r"\1 ", cleaned)
        return cleaned

    def _synthesize_openai(self, text: str, output: Path) -> None:
        """Generate ultra-realistic speech using OpenAI TTS HD."""
        from openai import OpenAI
        client = OpenAI(api_key=self.openai_api_key)

        output.parent.mkdir(parents=True, exist_ok=True)
        mp3_raw = output.with_suffix(".openai_raw.mp3")

        response = client.audio.speech.create(
            model=self.model,
            voice=self.voice,
            input=self._prepare_text(text),
            speed=self.speed,
            response_format="mp3",
        )
        response.stream_to_file(mp3_raw)

        # Convert to standard mp3 with optimized settings for YouTube
        subprocess.run(
            [
                self.ffmpeg_binary, "-y",
                "-i", str(mp3_raw),
                "-codec:a", "libmp3lame",
                "-q:a", "0",          # Highest quality VBR
                "-ar", "44100",        # 44.1kHz for YouTube
                "-ac", "2",            # Stereo
                str(output),
            ],
            check=True,
            capture_output=True,
        )
        mp3_raw.unlink(missing_ok=True)

    def synthesize(self, text: str, output: Path) -> Path:
        """Synthesize speech with OpenAI HD, falling back to Edge/Gemini."""
        if self.openai_api_key:
            try:
                self._synthesize_openai(text, output)
                _tighten_voice_pauses(output, self.ffmpeg_binary)
                gaps = validate_voice_audio(output, self.ffmpeg_binary)
                if not gaps:
                    return output
                logger.warning("OpenAI TTS produced silence gaps %s; falling back to Edge TTS.", gaps)
            except Exception as e:
                print(f"OpenAI TTS failed ({e}), falling back to Edge TTS")

        # Fallback: Edge TTS (same quality as other channels)
        fallback = EdgeTTSProvider(
            self.fallback_voice,
            rate=self.fallback_rate,
            pitch=self.fallback_pitch,
            gemini_api_key=self.gemini_api_key,
            ffmpeg_binary=self.ffmpeg_binary,
        )
        return fallback.synthesize(text, output)



class EdgeTTSProvider:
    def __init__(
        self,
        voice: str,
        *,
        rate: str = "+2%",
        pitch: str = "-2Hz",
        volume: str = "+0%",
        gemini_api_key: str | None = None,
        ffmpeg_binary: str = "ffmpeg",
    ):
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self.volume = volume
        self.gemini_api_key = gemini_api_key
        self.ffmpeg_binary = ffmpeg_binary

    @staticmethod
    def _prepare_text(text: str) -> str:
        # Keep natural flow across lines and sentences without injecting artificial multi-space blanks.
        stripped = _normalize_speech_punctuation(re.sub(r"\[.*?\]", "", text))
        lines = [line.strip() for line in stripped.splitlines() if line.strip()]
        if len(lines) >= 3:
            processed = []
            for line in lines:
                if not line.endswith((".", "!", "?", ",", ";", ":", "—", "।", "॥")):
                    line += ","
                processed.append(line)
            return " ".join(processed)

        cleaned = re.sub(r"\s+", " ", stripped).strip()
        cleaned = re.sub(r"([.!?।॥])\s+", r"\1 ", cleaned)
        return cleaned

    async def _save(self, text: str, output: Path) -> None:
        output.parent.mkdir(parents=True, exist_ok=True)
        communicate = edge_tts.Communicate(
            text=self._prepare_text(text),
            voice=self.voice,
            rate=self.rate,
            pitch=self.pitch,
            volume=self.volume,
        )
        await communicate.save(str(output))

    async def _save_edge_with_retry(self, text: str, output: Path) -> None:
        last_error: Exception | None = None
        for attempt, delay in enumerate((0, 2, 5), start=1):
            if delay:
                await asyncio.sleep(delay)
            try:
                await self._save(text, output)
                return
            except Exception as exc:
                last_error = exc
                if output.exists():
                    output.unlink()
                if attempt == 3:
                    break
        assert last_error is not None
        raise last_error

    def _save_with_gemini(self, text: str, output: Path) -> None:
        if not self.gemini_api_key:
            raise RuntimeError("Gemini TTS fallback is unavailable because GEMINI_API_KEY is empty.")

        from google import genai

        client = genai.Client(api_key=self.gemini_api_key)
        interaction = client.interactions.create(
            model="gemini-3.8-flash-tts",
            input=[{
                "type": "user_input",
                "content": [{
                    "type": "text",
                    "text": self._prepare_text(text),
                    "annotations": [{
                        "type": "speech_metadata",
                        "style": (
                            "Natural premium documentary narration; confident, warm and "
                            "conversational; moderate pace; clear emphasis without hype."
                        ),
                    }],
                }],
            }],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": "Orus"}]},
        )
        payload = interaction.output_audio.data
        audio = base64.b64decode(payload) if isinstance(payload, str) else bytes(payload)
        if not audio:
            raise RuntimeError("Gemini TTS returned an empty audio response.")

        output.parent.mkdir(parents=True, exist_ok=True)
        wav_path = output.with_suffix(".gemini.wav")
        wav_path.write_bytes(audio)
        try:
            subprocess.run(
                [
                    self.ffmpeg_binary,
                    "-y",
                    "-i",
                    str(wav_path),
                    "-codec:a",
                    "libmp3lame",
                    "-q:a",
                    "2",
                    str(output),
                ],
                check=True,
                capture_output=True,
            )
        finally:
            wav_path.unlink(missing_ok=True)

    def synthesize(self, text: str, output: Path) -> Path:
        used_edge = False
        try:
            asyncio.run(self._save_edge_with_retry(text, output))
            used_edge = True
        except Exception as exc:
            logger.warning("Edge TTS failed (%s); using Gemini TTS fallback.", exc)
            # Edge's undocumented consumer WebSocket can reject cloud runners.
            # Use the configured, studio-grade Gemini TTS API rather than
            # lowering narration quality or publishing a silent video.
            self._save_with_gemini(text, output)
        _tighten_voice_pauses(output, self.ffmpeg_binary)
        gaps = validate_voice_audio(output, self.ffmpeg_binary)
        if gaps and used_edge and self.gemini_api_key:
            logger.warning("Edge TTS audio contained dead gaps %s; regenerating with Gemini TTS.", gaps)
            self._save_with_gemini(text, output)
            _tighten_voice_pauses(output, self.ffmpeg_binary)
        return output
