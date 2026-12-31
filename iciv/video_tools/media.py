"""FFmpeg subprocess utilities."""

import subprocess
from pathlib import Path

FFMPEG = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]


def ffmpeg(*args, capture=False):
    result = subprocess.run(
        [*FFMPEG, *args],
        check=False,
        stderr=subprocess.PIPE,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip() or "FFmpeg failed")
    return result.stdout


def pipe_error(log: Path):
    return RuntimeError(
        log.read_text(errors="replace").strip()[-2000:] or "FFmpeg pipe closed unexpectedly"
    )


HZ = 48_000
