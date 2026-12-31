"""CLI utility to extract the exact final frame of a Flow clip for seamless chaining.

Usage:
  .venv\\Scripts\\python.exe -m iciv.video_tools.extract_last_frame <clip_path> <out_png>
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import cv2


def extract_last_frame(clip_path: str | Path, out_png: str | Path) -> Path:
    """Extract the final readable frame of `clip_path` and write it as a crisp PNG."""
    src = Path(clip_path)
    dst = Path(out_png)
    if not src.is_file():
        raise FileNotFoundError(f"Clip not found: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)

    # First attempt via OpenCV (fast, exact backward scan).
    cap = cv2.VideoCapture(str(src))
    last_frame = None
    if cap.isOpened():
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, total - 1))
            ok, frame = cap.read()
            if ok and frame is not None:
                last_frame = frame
        if last_frame is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                last_frame = frame
        cap.release()

    if last_frame is not None:
        if not cv2.imwrite(str(dst), last_frame):
            raise RuntimeError(f"Failed to write last frame PNG to {dst}")
        return dst

    # Fallback via FFmpeg sseof.
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-sseof",
            "-0.2",
            "-i",
            str(src),
            "-update",
            "1",
            "-frames:v",
            "1",
            str(dst),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0 or not dst.is_file():
        raise RuntimeError(f"FFmpeg failed extracting last frame from {src}: {proc.stderr[-500:]}")
    return dst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m iciv.video_tools.extract_last_frame",
        description="Extract the exact final frame of a video clip to PNG for Flow Start Frame chaining.",
    )
    parser.add_argument("clip_path", help="Path to source MP4 clip.")
    parser.add_argument("out_png", help="Destination PNG path.")
    args = parser.parse_args(argv)
    out = extract_last_frame(args.clip_path, args.out_png)
    print(f"[OK] Last frame saved -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
