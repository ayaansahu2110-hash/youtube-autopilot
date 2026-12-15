import json
import re
import subprocess
import tempfile
from pathlib import Path

from autopilot.models import VisualAsset


class FFmpegRenderer:
    def __init__(self, ffmpeg_binary: str = "ffmpeg", ffprobe_binary: str = "ffprobe"):
        self.ffmpeg_binary = ffmpeg_binary
        self.ffprobe_binary = ffprobe_binary

    def probe_duration(self, media_path: Path) -> float:
        command = [
            self.ffprobe_binary,
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ]
        result = subprocess.run(command, check=True, capture_output=True, text=True)
        return max(0.1, float(result.stdout.strip()))

    def normalize_short_voice_duration(
        self,
        audio_path: Path,
        duration: float,
        *,
        max_seconds: float = 64.5,
        max_speedup: float = 1.15,
    ) -> float:
        """Apply a mild tempo correction with room for MP3 encoder padding."""
        if duration <= max_seconds:
            return duration
        speed = duration / max_seconds
        if speed > max_speedup:
            return duration

        with tempfile.NamedTemporaryFile(
            suffix=audio_path.suffix,
            dir=audio_path.parent,
            delete=False,
        ) as handle:
            normalized_path = Path(handle.name)
        try:
            subprocess.run(
                [
                    self.ffmpeg_binary,
                    "-y",
                    "-i",
                    str(audio_path),
                    "-filter:a",
                    f"atempo={speed:.6f}",
                    "-vn",
                    "-codec:a",
                    "libmp3lame",
                    "-q:a",
                    "2",
                    str(normalized_path),
                ],
                check=True,
                capture_output=True,
            )
            normalized_path.replace(audio_path)
        finally:
            normalized_path.unlink(missing_ok=True)
        return self.probe_duration(audio_path)

    def render(
        self,
        audio_path: Path,
        output_path: Path,
        *,
        vertical: bool,
        captions_path: Path | None,
        visual_assets: list[VisualAsset],
        clip_seconds: float = 2.8,
        scene_word_counts: list[int] | None = None,
        scene_labels: list[str] | None = None,
        facts_style: bool = False,
        channel_profile: str = "bytevexa",
        bgm_path: Path | None = None,
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        duration = self.probe_duration(audio_path)

        # Ambient / studio BGM selector (real studio MP3s across all profiles; sine fallback only if missing)
        if not bgm_path:
            bgm_dir = Path(__file__).resolve().parents[2] / "assets" / "bgm"
            profile_bgm = {
                "wondertales": bgm_dir / "bgm_energetic_upbeat.mp3",
                "gta6hub": bgm_dir / "bgm_motivational_phonk.mp3",
                "apexstoic": bgm_dir / "bgm_motivational_phonk.mp3",
                "empirepulse": bgm_dir / "bgm_motivational_phonk.mp3",
                "bytevexa": bgm_dir / "bgm_motivational_phonk.mp3",
                "mokshavani": bgm_dir / "bgm_emotional_lofi.mp3",
                "astrapulse": bgm_dir / "bgm_emotional_lofi.mp3",
                "chronosenigma": bgm_dir / "bgm_emotional_lofi.mp3",
                "curioaxiom": bgm_dir / "bgm_emotional_lofi.mp3",
            }.get(channel_profile, bgm_dir / "bgm_emotional_lofi.mp3")
            if profile_bgm and profile_bgm.exists():
                bgm_path = profile_bgm
            else:
                bgm_candidate = output_path.parent / "ambient_bgm.wav"
                try:
                    bgm_path = self._generate_ambient_bgm(
                        bgm_candidate, duration=duration, channel_profile=channel_profile
                    )
                except Exception:
                    bgm_path = None

        if visual_assets:
            video_track = self._build_visual_track(
                visual_assets,
                output_path.parent,
                duration,
                vertical=vertical,
                clip_seconds=clip_seconds,
                scene_word_counts=scene_word_counts,
                scene_labels=scene_labels,
                facts_style=facts_style,
                channel_profile=channel_profile,
            )
            self._mux(
                video_track,
                audio_path,
                output_path,
                captions_path=captions_path,
                vertical=vertical,
                bgm_path=bgm_path,
                channel_profile=channel_profile,
            )
        else:
            self._fallback(
                audio_path,
                output_path,
                duration,
                vertical=vertical,
                captions_path=captions_path,
                bgm_path=bgm_path,
                channel_profile=channel_profile,
            )
        return output_path

    def _build_visual_track(
        self,
        assets: list[VisualAsset],
        workdir: Path,
        duration: float,
        *,
        vertical: bool,
        clip_seconds: float,
        scene_word_counts: list[int] | None,
        scene_labels: list[str] | None,
        facts_style: bool,
        channel_profile: str = "bytevexa",
    ) -> Path:
        # Shorts stay at native 1080x1920. Long-form is rendered at 1440p so
        # browser text and UI survive YouTube transcoding more cleanly.
        width, height = (1080, 1920) if vertical else (1920, 1080)
        timeline = self._timeline(assets, duration, scene_word_counts, clip_seconds)
        if vertical:
            # Enforce crisp 1.4-1.85s visual pattern interrupts across ALL vertical Shorts
            # (breaking 1K View Jail swipe-aways on slow clips).
            timeline = self._rapid_timeline(timeline, max_seconds=max(1.4, min(1.85, clip_seconds)))
        segments: list[Path] = []

        for index, (asset, segment_seconds) in enumerate(timeline):
            segment = workdir / f"segment-{index:02d}.mp4"
            safe_duration = max(1.0, segment_seconds)
            fade_out = max(0.1, safe_duration - 0.14)
            fade_filter = "" if vertical else f"fade=t=in:st=0:d=0.10,fade=t=out:st={fade_out:.2f}:d=0.14,"
            command = [self.ffmpeg_binary, "-y"]

            if asset.asset_kind == "image":
                command += ["-loop", "1", "-i", str(asset.local_path)]
                frames = max(30, int(safe_duration * 30))
                motion = index % 4
                zoom = "min(zoom+0.0022,1.16)" if motion != 3 else "if(eq(on,1),1.15,max(1.0,zoom-0.0018))"
                x = "iw/2-(iw/zoom/2)" if motion < 2 else "(iw-iw/zoom)*on/duration"
                vf = (
                    f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={width}:{height},"
                    f"zoompan=z='{zoom}':x='{x}':y='ih/2-(ih/zoom/2)':d={frames}:"
                    f"s={width}x{height}:fps=30,"
                    f"{fade_filter}"
                    "format=yuv420p"
                )
            else:
                source_duration = self.probe_duration(asset.local_path)
                if source_duration < safe_duration:
                    command += ["-stream_loop", "-1"]
                command += ["-i", str(asset.local_path)]
                color_eq = (
                    "eq=contrast=1.06:saturation=1.22:brightness=0.02,"
                    if channel_profile == "wondertales"
                    else "eq=contrast=1.08:saturation=1.16:brightness=0.00,"
                    if channel_profile == "gta6hub"
                    else "eq=contrast=1.12:saturation=0.78:brightness=-0.04,"
                    if channel_profile == "apexstoic"
                    else "eq=contrast=1.07:saturation=1.12:brightness=0.01,"
                    if channel_profile == "mokshavani"
                    else "eq=contrast=1.06:saturation=1.08:brightness=-0.01,"
                )
                # Subtle alternating crop zoom on odd vertical segments adds pattern-interrupt energy at zero encode penalty.
                crop_scale = "scale=1166:2072" if (vertical and index % 2 == 1) else f"scale={width}:{height}"
                vf = (
                    f"{crop_scale}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={width}:{height},"
                    f"{color_eq}"
                    f"{fade_filter}"
                    "fps=30,format=yuv420p"
                )

            if vertical and index == 0 and scene_labels and scene_labels[0].strip():
                # 0-3s visual hook headline prevents instant feed swipe-aways, then vanishes cleanly.
                vf += self._hook_overlay(scene_labels[0], timed_seconds=min(3.0, safe_duration))
            elif facts_style:
                label = ""
                if scene_labels and asset.scene_index is not None and asset.scene_index < len(scene_labels):
                    label = scene_labels[asset.scene_index]
                vf += self._fact_overlay(label)

            command += [
                "-t", f"{safe_duration:.3f}",
                "-an", "-vf", vf,
                "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                "-pix_fmt", "yuv420p", str(segment),
            ]
            try:
                subprocess.run(command, check=True, capture_output=True)
                segments.append(segment)
            except subprocess.CalledProcessError:
                segment.unlink(missing_ok=True)

        if not segments:
            raise RuntimeError("No visual scenes could be normalized by FFmpeg.")

        concat_file = workdir / "visuals.txt"
        lines = []
        for segment in segments:
            safe = segment.resolve().as_posix().replace("'", "'\\''")
            lines.append(f"file '{safe}'")
        concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        track = workdir / "visual-track.mp4"
        command = [
            self.ffmpeg_binary, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
            "-t", str(duration), "-c", "copy", str(track),
        ]
        subprocess.run(command, check=True, capture_output=True)
        return track

    @staticmethod
    def _timeline(
        assets: list[VisualAsset],
        duration: float,
        scene_word_counts: list[int] | None,
        fallback_seconds: float,
    ) -> list[tuple[VisualAsset, float]]:
        if not scene_word_counts:
            return [(asset, fallback_seconds) for asset in assets]

        indexed = {asset.scene_index: asset for asset in assets if asset.scene_index is not None}
        if not indexed:
            return [(asset, fallback_seconds) for asset in assets]

        available = sorted(indexed)
        total_words = max(1, sum(max(1, count) for count in scene_word_counts))
        raw = [duration * max(1, count) / total_words for count in scene_word_counts]
        minimum = 1.35
        adjusted = [max(minimum, value) for value in raw]
        scale = duration / max(0.1, sum(adjusted))
        adjusted = [value * scale for value in adjusted]

        timeline: list[tuple[VisualAsset, float]] = []
        for scene_index, seconds in enumerate(adjusted):
            asset = indexed.get(scene_index)
            if asset is None:
                nearest = min(available, key=lambda value: abs(value - scene_index))
                asset = indexed[nearest]
            timeline.append((asset, seconds))
        return timeline

    @staticmethod
    def _rapid_timeline(
        timeline: list[tuple[VisualAsset, float]], *, max_seconds: float
    ) -> list[tuple[VisualAsset, float]]:
        rapid: list[tuple[VisualAsset, float]] = []
        for asset, seconds in timeline:
            parts = max(1, int((seconds + max_seconds - 0.001) // max_seconds))
            for _ in range(parts):
                rapid.append((asset, seconds / parts))
        return rapid

    @staticmethod
    def _banner_drawtext(
        label: str,
        *,
        fontcolor: str = "0xF6C90E",
        fontsize: int = 46,
        y: int = 150,
        boxcolor: str = "0x0B1020@0.82",
        enable_expr: str | None = None,
    ) -> str:
        safe = (label or "VERIFIED FACT").upper().replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
        safe = " ".join(safe.split())[:34]
        font_spec = "font='Arial'"
        for font_candidate in (
            Path("C:/Windows/Fonts/arialbd.ttf"),
            Path("C:/Windows/Fonts/arial.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ):
            if font_candidate.exists():
                escaped_path = font_candidate.as_posix().replace(":", r"\:")
                font_spec = f"fontfile='{escaped_path}'"
                break
        enable_part = f":enable='{enable_expr}'" if enable_expr else ""
        return (
            f",drawtext=text='{safe}':fontcolor={fontcolor}:fontsize={fontsize}:{font_spec}:"
            f"x=(w-text_w)/2:y={y}:box=1:boxcolor={boxcolor}:boxborderw=18:"
            f"borderw=2:bordercolor=0x000000{enable_part}"
        )

    @classmethod
    def _fact_overlay(cls, label: str) -> str:
        return cls._banner_drawtext(label)

    @classmethod
    def _hook_overlay(cls, label: str, *, timed_seconds: float = 3.0) -> str:
        return cls._banner_drawtext(
            label,
            fontcolor="0xFFFFFF",
            fontsize=54,
            y=280,
            boxcolor="0xD90429@0.90",
            enable_expr=f"between(t,0,{max(1.0, timed_seconds):.2f})",
        )

    def _caption_filter(
        self,
        captions_path: Path,
        *,
        vertical: bool,
        channel_profile: str = "bytevexa",
    ) -> str:
        if channel_profile == "wondertales":
            primary = "&H004CEBFF"  # Bright sunny yellow
            outline = "&H00481414"  # Deep storybook navy outline
            font_size = 68 if vertical else 46
            outline_w = 7 if vertical else 5
        elif channel_profile == "gta6hub":
            primary = "&H0038EEFF"  # Punchy neon gold-yellow
            outline = "&H00000000"
            font_size = 66 if vertical else 44
            outline_w = 7 if vertical else 5
        else:
            primary = "&H0026EAFF" if vertical else "&H00FFFFFF"  # High-contrast golden yellow on Shorts
            outline = "&H00000000"
            font_size = 70 if vertical else 42
            outline_w = 7 if vertical else 4

        if vertical:
            style = (
                f"PlayResX=1080,PlayResY=1920,FontName=DejaVu Sans,FontSize={font_size},Bold=1,"
                f"PrimaryColour={primary},OutlineColour={outline},"
                f"BorderStyle=1,Outline={outline_w},Shadow=2,Alignment=2,MarginV=580,"
                "MarginL=70,MarginR=70"
            )
        else:
            style = (
                f"PlayResX=1920,PlayResY=1080,FontName=Segoe UI,FontSize={font_size},Bold=1,"
                f"PrimaryColour={primary},OutlineColour={outline},"
                f"BorderStyle=1,Outline={outline_w},Shadow=1,Alignment=2,MarginV=90,"
                "MarginL=140,MarginR=140"
            )
        return f"subtitles='{self._filter_path(captions_path)}':force_style='{style}'"

    def _generate_ambient_bgm(
        self, output_path: Path, *, duration: float, channel_profile: str
    ) -> Path:
        dur = max(2.0, duration + 2.0)
        chord_specs = {
            "wondertales": "sine=frequency=523.25:duration={d},volume=0.14[a];sine=frequency=659.25:duration={d},volume=0.11[b];sine=frequency=783.99:duration={d},volume=0.09[c];[a][b][c]amix=inputs=3,lowpass=f=1200",
            "gta6hub": "sine=frequency=98.0:duration={d},volume=0.22[a];sine=frequency=146.8:duration={d},volume=0.16[b];sine=frequency=220.0:duration={d},volume=0.12[c];[a][b][c]amix=inputs=3,lowpass=f=650",
            "mokshavani": "sine=frequency=108:duration={d},volume=0.20[a];sine=frequency=216:duration={d},volume=0.15[b];sine=frequency=432:duration={d},volume=0.08[c];[a][b][c]amix=inputs=3,lowpass=f=600",
            "apexstoic": "sine=frequency=73.4:duration={d},volume=0.25[a];sine=frequency=110:duration={d},volume=0.18[b];sine=frequency=146.8:duration={d},volume=0.12[c];[a][b][c]amix=inputs=3,lowpass=f=450",
            "chronosenigma": "sine=frequency=65.4:duration={d},volume=0.25[a];sine=frequency=98:duration={d},volume=0.18[b];sine=frequency=130.8:duration={d},volume=0.12[c];[a][b][c]amix=inputs=3,lowpass=f=400",
            "empirepulse": "sine=frequency=130.8:duration={d},volume=0.18[a];sine=frequency=196:duration={d},volume=0.14[b];sine=frequency=261.6:duration={d},volume=0.10[c];[a][b][c]amix=inputs=3,lowpass=f=700",
            "curioaxiom": "sine=frequency=110:duration={d},volume=0.20[a];sine=frequency=164.8:duration={d},volume=0.15[b];sine=frequency=220:duration={d},volume=0.10[c];[a][b][c]amix=inputs=3,lowpass=f=600",
            "bytevexa": "sine=frequency=146.8:duration={d},volume=0.18[a];sine=frequency=220:duration={d},volume=0.14[b];sine=frequency=293.6:duration={d},volume=0.10[c];[a][b][c]amix=inputs=3,lowpass=f=750",
        }
        spec = chord_specs.get(channel_profile, chord_specs["bytevexa"]).format(d=f"{dur:.1f}")
        cmd = [
            self.ffmpeg_binary, "-y",
            "-f", "lavfi", "-i", spec,
            "-t", f"{dur:.2f}",
            "-f", "wav", str(output_path),
        ]
        subprocess.run(cmd, check=True, capture_output=True)
        return output_path

    def _measure_loudness_gain_db(
        self,
        audio_path: Path,
        bgm_path: Path | None = None,
        *,
        target_lufs: float = -16.0,
    ) -> float:
        """Measure integrated LUFS via fast audio-only pass so the mux pass stays purely linear.

        Single-pass dynamic `loudnorm` upsamples to 192kHz and uses a 3-second lookahead buffer
        that can emit 96kHz mono AAC with ~2.9s PTS stalls when muxed with video. Measuring
        once and applying static gain + limiter at 48kHz stereo eliminates those dropouts.
        """
        if not audio_path.exists() or audio_path.stat().st_size < 512:
            return 0.0
        cmd = [self.ffmpeg_binary, "-y", "-i", str(audio_path)]
        if bgm_path and bgm_path.exists():
            cmd += ["-stream_loop", "-1", "-i", str(bgm_path)]
            fc = (
                "[0:a]aresample=48000:async=1,aformat=sample_rates=48000:channel_layouts=stereo,volume=1.0[voice];"
                "[1:a]aresample=48000:async=1,aformat=sample_rates=48000:channel_layouts=stereo,volume=0.12[bgm];"
                "[voice][bgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11:print_format=json"
            )
            cmd += ["-filter_complex", fc]
        else:
            cmd += [
                "-af",
                f"aresample=48000:async=1,aformat=sample_rates=48000:channel_layouts=stereo,"
                f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11:print_format=json",
            ]
        cmd += ["-vn", "-f", "null", "-"]
        try:
            res = subprocess.run(cmd, check=True, capture_output=True, text=True)
        except (subprocess.CalledProcessError, OSError):
            return 0.0

        match = re.search(r"\{\s*\"input_i\"\s*:.*?\}", res.stderr or "", re.DOTALL)
        if not match:
            return 0.0
        try:
            stats = json.loads(match.group(0))
            input_i = float(stats["input_i"])
        except (ValueError, KeyError, TypeError):
            return 0.0
        if not (-60.0 <= input_i <= 0.0):
            return 0.0
        return round(max(-6.0, min(10.0, target_lufs - input_i)), 2)

    def _build_audio_filter(
        self,
        audio_path: Path,
        bgm_path: Path | None,
    ) -> tuple[list[str], str]:
        """Build a 48kHz stereo constant-cadence audio filtergraph free of loudnorm stalls."""
        gain_db = self._measure_loudness_gain_db(audio_path, bgm_path)
        extra_inputs: list[str] = []
        post = (
            f"volume={gain_db:.2f}dB,alimiter=limit=0.84:attack=5:release=50,"
            "aresample=48000:async=1,asetpts=N/SR/TB[aout]"
        )
        if bgm_path and bgm_path.exists():
            extra_inputs = ["-stream_loop", "-1", "-i", str(bgm_path)]
            fc = (
                "[1:a]aresample=48000:async=1,aformat=sample_rates=48000:channel_layouts=stereo,volume=1.0[voice];"
                "[2:a]aresample=48000:async=1,aformat=sample_rates=48000:channel_layouts=stereo,volume=0.12[bgm];"
                f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,{post}"
            )
        else:
            fc = (
                "[1:a]aresample=48000:async=1,aformat=sample_rates=48000:channel_layouts=stereo,"
                f"{post}"
            )
        return extra_inputs, fc

    def verify_audio_continuity(
        self,
        media_path: Path,
        *,
        max_packet_gap_sec: float = 0.08,
        max_silence_sec: float = 1.6,
    ) -> None:
        """Fail fast before upload if encoded audio has PTS packet stalls or long dropouts."""
        if not media_path.exists() or media_path.stat().st_size < 1024:
            return
        try:
            probe = subprocess.run(
                [
                    self.ffprobe_binary,
                    "-v",
                    "error",
                    "-select_streams",
                    "a",
                    "-show_entries",
                    "packet=pts_time",
                    "-of",
                    "json",
                    str(media_path),
                ],
                capture_output=True,
                text=True,
            )
        except OSError:
            return
        if probe.returncode != 0:
            return
        try:
            pkts = json.loads(probe.stdout or "{}").get("packets", [])
        except json.JSONDecodeError:
            pkts = []
        for idx in range(1, len(pkts)):
            t0 = float(pkts[idx - 1]["pts_time"])
            t1 = float(pkts[idx]["pts_time"])
            if (t1 - t0) > max_packet_gap_sec:
                raise RuntimeError(
                    f"Rendered audio has an unexpected {t1 - t0:.2f}s packet timestamp gap at {t0:.2f}s."
                )

        try:
            sil_probe = subprocess.run(
                [
                    self.ffmpeg_binary,
                    "-i",
                    str(media_path),
                    "-af",
                    f"silencedetect=noise=-55dB:d={max_silence_sec:.2f}",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                text=True,
            )
        except OSError:
            return
        for line in (sil_probe.stderr or "").splitlines():
            match = re.search(r"silence_duration:\s*([0-9.]+)", line)
            if match:
                raise RuntimeError(
                    f"Rendered audio contains a {float(match.group(1)):.2f}s dead silence gap."
                )

    def _mux(
        self,
        video_track: Path,
        audio_path: Path,
        output_path: Path,
        *,
        captions_path: Path | None,
        vertical: bool,
        bgm_path: Path | None = None,
        channel_profile: str = "bytevexa",
    ) -> None:
        command = [self.ffmpeg_binary, "-y", "-i", str(video_track), "-i", str(audio_path)]
        filter_complex = []
        map_video = "0:v:0"

        if captions_path and captions_path.exists() and captions_path.stat().st_size:
            filter_complex.append(
                f"[0:v]{self._caption_filter(captions_path, vertical=vertical, channel_profile=channel_profile)}[vout]"
            )
            map_video = "[vout]"

        extra_inputs, audio_fc = self._build_audio_filter(audio_path, bgm_path)
        command += extra_inputs
        filter_complex.append(audio_fc)
        command += ["-filter_complex", ";".join(filter_complex)]

        command += [
            "-map", map_video, "-map", "[aout]", "-shortest", "-c:v", "libx264",
            "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(output_path),
        ]
        subprocess.run(command, check=True, capture_output=True)
        self.verify_audio_continuity(output_path)

    def _fallback(
        self,
        audio_path: Path,
        output_path: Path,
        duration: float,
        *,
        vertical: bool,
        captions_path: Path | None,
        bgm_path: Path | None = None,
        channel_profile: str = "bytevexa",
    ) -> None:
        size = "1080x1920" if vertical else "1920x1080"
        command = [
            self.ffmpeg_binary, "-y", "-f", "lavfi", "-i",
            f"color=c=0x0B1020:s={size}:r=30:d={duration}", "-i", str(audio_path),
        ]
        filter_complex = []
        map_video = "0:v:0"

        if captions_path and captions_path.exists() and captions_path.stat().st_size:
            filter_complex.append(
                f"[0:v]{self._caption_filter(captions_path, vertical=vertical, channel_profile=channel_profile)}[vout]"
            )
            map_video = "[vout]"

        extra_inputs, audio_fc = self._build_audio_filter(audio_path, bgm_path)
        command += extra_inputs
        filter_complex.append(audio_fc)
        command += ["-filter_complex", ";".join(filter_complex)]

        command += [
            "-map", map_video, "-map", "[aout]", "-shortest", "-c:v", "libx264",
            "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(output_path),
        ]
        subprocess.run(command, check=True, capture_output=True)
        self.verify_audio_continuity(output_path)

    @staticmethod
    def _filter_path(path: Path) -> str:
        return path.resolve().as_posix().replace(":", "\\:").replace("'", "\\'")

    def render_simple(self, audio_path: Path, output_path: Path, vertical: bool = True) -> Path:
        return self.render(
            audio_path,
            output_path,
            vertical=vertical,
            captions_path=None,
            visual_assets=[],
        )
