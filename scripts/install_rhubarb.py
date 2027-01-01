"""Download the official Rhubarb Lip Sync binary (Linux/Windows) into .tools/rhubarb/.

Source: https://github.com/DanielSWolf/rhubarb-lip-sync/releases (v1.14.0, MIT licensed, free).

Usage:
  .venv\\Scripts\\python.exe scripts/install_rhubarb.py
"""

from __future__ import annotations

import os
import platform
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx

RHUBARB_VERSION = "1.14.0"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEST_DIR = REPO_ROOT / ".tools" / "rhubarb"


def _asset_url() -> tuple[str, str]:
    system = platform.system().lower()
    if system == "linux":
        name = f"Rhubarb-Lip-Sync-{RHUBARB_VERSION}-Linux.zip"
        exe = "rhubarb"
    elif system == "windows":
        name = f"Rhubarb-Lip-Sync-{RHUBARB_VERSION}-Windows.zip"
        exe = "rhubarb.exe"
    elif system == "darwin":
        name = f"Rhubarb-Lip-Sync-{RHUBARB_VERSION}-macOS.zip"
        exe = "rhubarb"
    else:
        raise RuntimeError(f"Unsupported OS for Rhubarb installer: {system}")
    return (
        f"https://github.com/DanielSWolf/rhubarb-lip-sync/releases/download/v{RHUBARB_VERSION}/{name}",
        exe,
    )


def find_installed_binary(dest_dir: Path = DEST_DIR) -> Path | None:
    exe = "rhubarb.exe" if platform.system().lower() == "windows" else "rhubarb"
    candidates = [dest_dir / exe, *dest_dir.rglob(exe)]
    for path in candidates:
        if path.is_file():
            return path
    return None


def install_rhubarb(dest_dir: Path = DEST_DIR, *, force: bool = False) -> Path:
    existing = find_installed_binary(dest_dir)
    if existing and not force:
        print(f"[OK] Rhubarb already installed: {existing}")
        return existing

    url, exe_name = _asset_url()
    print(f"[INFO] Downloading Rhubarb Lip Sync v{RHUBARB_VERSION} from {url} ...")
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "rhubarb.zip"
        curl_bin = shutil.which("curl") or shutil.which("curl.exe")
        if curl_bin:
            import subprocess

            proc = subprocess.run(
                [curl_bin, "-fSL", "--retry", "3", url, "-o", str(zip_path)],
                check=False,
            )
            if proc.returncode != 0 or not zip_path.is_file() or zip_path.stat().st_size == 0:
                raise RuntimeError(f"curl download failed (rc={proc.returncode}) for {url}")
        else:
            with httpx.stream("GET", url, follow_redirects=True, timeout=180.0) as resp:
                resp.raise_for_status()
                with zip_path.open("wb") as out:
                    for chunk in resp.iter_bytes(chunk_size=1 << 16):
                        out.write(chunk)
        extract_root = Path(tmp) / "extracted"
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_root)
        # Flatten the versioned inner directory cleanly into dest_dir.
        inner_dirs = [p for p in extract_root.iterdir() if p.is_dir()]
        source_root = inner_dirs[0] if len(inner_dirs) == 1 else extract_root
        if force:
            for item in list(dest_dir.iterdir()):
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
        for item in source_root.iterdir():
            target = dest_dir / item.name
            if target.exists():
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            shutil.move(str(item), str(target))

    binary = find_installed_binary(dest_dir)
    if not binary:
        raise RuntimeError(f"Extraction finished but '{exe_name}' was not found under {dest_dir}.")
    if os.name != "nt":
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"[OK] Installed Rhubarb Lip Sync -> {binary}")
    return binary


if __name__ == "__main__":
    force_flag = "--force" in sys.argv[1:]
    install_rhubarb(force=force_flag)
