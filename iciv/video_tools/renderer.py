"""Stream one scene at a time, verify the mux, then publish the finished MP4."""

import json
import logging
import os
import shutil
import subprocess
import tempfile
from contextlib import closing, nullcontext
from pathlib import Path

import cv2

from iciv.config import ICIVSettings
from iciv.schemas import StoryboardSpec

from .audio_mix import loudness, master
from .camera_25d import Finish, scene_frames
from .captions import Captions, find_font
from .media import FFMPEG, HZ, pipe_error
from .tts_align import align, synthesize

logger = logging.getLogger(__name__)


def _encode(clips, words, images, hook, size, audio, work, preview):
    w, h = size
    fps = clips[0].fps
    font = find_font(os.getenv("ICIV_CAPTION_FONT"))
    color = os.getenv("ICIV_CAPTION_COLOR", "cyan").lower()
    if color not in ("cyan", "gold"):
        raise ValueError("ICIV_CAPTION_COLOR must be cyan or gold")
    finish = Finish(size)
    log = work / "encode.log"
    path = work / "render.mp4"
    # Keep stderr off the stdin pipe so verbose decoder failures cannot deadlock it.
    args = [
        *FFMPEG,
        "-filter_threads",
        "2",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s:v",
        f"{w}x{h}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-i",
        audio,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-vf",
        "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
        "-c:v",
        "libx264",
        "-threads:v",
        "4",
        "-crf",
        "18",
        "-preset",
        "veryfast" if preview else "fast",
        "-pix_fmt",
        "yuv420p",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        str(HZ),
        "-movflags",
        "+faststart",
        path,
    ]
    with log.open("wb") as err, subprocess.Popen(args, stdin=subprocess.PIPE, stderr=err) as proc:
        try:
            for clip, script, image in zip(clips, words, images, strict=True):
                logger.info("Rendering scene %d/%d", clip.spec.scene_id, len(clips))
                captions = Captions(script, size, font, color)
                frames = scene_frames(
                    clip,
                    image,
                    hook if clip is clips[0] else None,
                    size,
                    finish,
                    clip is clips[-1],
                    work,
                    fps,
                )
                with closing(frames):
                    for i, frame in enumerate(frames):
                        captions.draw(frame, (clip.first_frame + i + 0.5) / fps)
                        proc.stdin.write(memoryview(frame))
                captions.sprite.cache_clear()
            proc.stdin.close()
            if proc.wait():
                raise pipe_error(log)
        except BrokenPipeError as exc:
            raise pipe_error(log) from exc
        finally:
            if proc.poll() is None:
                proc.kill()
    return path


def _verify(path, size, last):
    info = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path]
        )
    )
    streams = {s["codec_type"]: s for s in info["streams"]}
    video = streams.get("video", {})
    audio = streams.get("audio", {})
    if (
        video.get("codec_name") != "h264"
        or audio.get("codec_name") != "aac"
        or (video.get("width"), video.get("height")) != size
        or int(video.get("nb_frames", 0)) != last.end_frame
        or abs(float(audio.get("duration", 0)) - (last.start + last.samples) / HZ) > 0.025
    ):
        raise RuntimeError("Stage 4 MP4 failed stream or duration validation")
    return float(info["format"]["duration"])


def render_with_2_5d_engine(
    storyboard: StoryboardSpec,
    images: list[Path],
    output: Path,
    temp_dir: Path,
    *,
    settings: ICIVSettings,
    fps: int,
    size: tuple[int, int],
):
    if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
        raise RuntimeError("Stage 4 requires ffmpeg and ffprobe on PATH")
    cv2.setNumThreads(4)
    hook = output.parent / "scene_01_video.mp4"
    # Automatic cleanup owns only this job's private folder, never other stages' files.
    scope = (
        nullcontext(temp_dir)
        if settings.keep_temp
        else tempfile.TemporaryDirectory(dir=temp_dir, prefix="video-")
    )
    with scope as folder:
        work = Path(folder)
        clips = synthesize(storyboard.scenes, work, settings, fps)
        words = align(clips, work, settings)
        audio = master(clips, work, settings.assets_dir)
        path = _encode(
            clips,
            words,
            images,
            hook if hook.is_file() else None,
            size,
            audio,
            work,
            settings.preview,
        )
        duration = _verify(path, size, clips[-1])
        measured = loudness(path)
        metadata = {
            "engine_name": "local_2_5d",
            "duration_sec": duration,
            "loudness_lufs": measured,
            "whisper_words": sum(len(scene) for scene in words),
            "whisper_aligned_words": sum(not w.estimated for scene in words for w in scene),
            "scene_durations_ms": [round(c.samples * 1000 / HZ, 3) for c in clips],
        }
        if settings.keep_temp:
            metadata.update(
                voice_path=str(work / "narration.wav"), captions_path=str(work / "words.json")
            )
        # The default temp directory and output live on the same volume.
        shutil.move(path, output)
        return metadata
