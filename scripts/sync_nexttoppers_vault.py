"""Sync face-verified NextToppers Trio clips into the private GitHub media vault release."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from autopilot.next_toppers_clipper import (
    ZOOM_CONFERENCE_IDS,
    NextToppersTrioPipeline,
    fetch_comedy_candidates,
    verify_face_presence_and_center,
)

DEFAULT_REPO = os.environ.get("NEXTTOPPERS_VAULT_REPO", "ayaansahu2110-hash/nexttoppers-media-vault")
DEFAULT_TAG = os.environ.get("NEXTTOPPERS_VAULT_TAG", "v1-pool")


def _ensure_vault_release(repo: str, tag: str) -> None:
    """Create initial commit and release on the private vault repo if not present."""
    check = subprocess.run(
        ["gh", "release", "view", tag, "--repo", repo],
        capture_output=True,
        text=True,
    )
    if check.returncode == 0:
        return

    with tempfile.TemporaryDirectory(prefix="vault_init_") as td:
        p = Path(td)
        (p / "README.md").write_text(
            "# NextToppers Media Vault\n\nPrivate source clip pool for NextToppers Roast cloud automation.\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "init", "-b", "main"], cwd=td, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "VaultBot"], cwd=td, check=True)
        subprocess.run(["git", "config", "user.email", "bot@nexttoppers.local"], cwd=td, check=True)
        subprocess.run(["git", "add", "README.md"], cwd=td, check=True)
        subprocess.run(["git", "commit", "-m", "chore: initialize private vault"], cwd=td, check=True, capture_output=True)
        remote_check = subprocess.run(
            ["gh", "api", f"repos/{repo}/branches/main"],
            capture_output=True,
            text=True,
        )
        if remote_check.returncode != 0:
            subprocess.run(
                ["git", "remote", "add", "origin", f"https://github.com/{repo}.git"],
                cwd=td,
                check=True,
            )
            subprocess.run(["git", "push", "-u", "origin", "main"], cwd=td, check=True)

    subprocess.run(
        ["gh", "release", "create", tag, "--repo", repo, "--title", "NextToppers Source Pool v1", "--notes", "Private clip cache"],
        check=True,
    )


def _trim_if_needed(src: Path, out: Path, max_sec: float = 180.0) -> Path:
    dur = NextToppersTrioPipeline._probe_duration_sec(src)
    if dur <= max_sec and src.stat().st_size <= 35 * 1024 * 1024:
        return src
    subprocess.run(
        [
            "ffmpeg", "-y", "-ss", "0", "-t", f"{min(dur or max_sec, max_sec):.1f}",
            "-i", str(src),
            "-vf", "scale='min(1280,iw)':-2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
            "-c:a", "aac", "-b:a", "128k",
            str(out), "-loglevel", "error",
        ],
        check=True,
    )
    return out


def sync_vault(*, target_horizontal: int = 12, target_vertical: int = 14) -> None:
    repo = DEFAULT_REPO
    tag = DEFAULT_TAG
    _ensure_vault_release(repo, tag)

    pipe = NextToppersTrioPipeline()
    history = pipe._load_history()
    used_ids = set(history.get("processed_sources", []))

    existing_items: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="vault_sync_") as td_str:
        td = Path(td_str)
        manifest_dl = td / "manifest.json"
        dl = subprocess.run(
            ["gh", "release", "download", tag, "--repo", repo, "-p", "manifest.json", "-O", str(manifest_dl)],
            capture_output=True,
            text=True,
        )
        if dl.returncode == 0 and manifest_dl.exists():
            try:
                existing_items = json.loads(manifest_dl.read_text(encoding="utf-8")).get("items", [])
            except Exception:
                existing_items = []

        existing_map = {item["video_id"]: item for item in existing_items if item.get("video_id")}
        horiz_count = sum(
            1 for vid, it in existing_map.items() if vid not in used_ids and not it.get("is_short_remix")
        )
        vert_count = sum(
            1 for vid, it in existing_map.items() if vid not in used_ids and it.get("is_short_remix")
        )
        print(
            f"Existing vault items: {len(existing_map)} "
            f"(unused horiz={horiz_count}, unused vert={vert_count})"
        )

        candidates = fetch_comedy_candidates(limit_per_source=10, include_live_search=True)
        # Prioritize fresh unseen candidates first
        candidates.sort(key=lambda c: (c["video_id"] in used_ids, -int(c.get("priority_score", 0))))

        upload_files: list[Path] = []
        for cand in candidates:
            vid = cand["video_id"]
            if vid in ZOOM_CONFERENCE_IDS or vid in existing_map:
                continue
            is_vert_cand = bool(cand.get("is_short_remix"))
            if is_vert_cand and vert_count >= target_vertical:
                continue
            if not is_vert_cand and horiz_count >= target_horizontal:
                continue
            if horiz_count >= target_horizontal and vert_count >= target_vertical:
                break

            local_p = pipe._download_to_cache(cand["url"], vid)
            if not local_p:
                continue
            actual_vert = pipe._is_vertical_video(local_p)
            ratio, _ = verify_face_presence_and_center(local_p, 0, None, sample_count=6)
            if ratio < 0.45:
                print(f"Skip {vid} (low face ratio {ratio:.2f})")
                continue

            asset_name = f"yt_{vid}.mp4"
            prepared = td / asset_name
            final_p = _trim_if_needed(local_p, prepared, max_sec=180.0)
            if final_p != prepared:
                prepared.write_bytes(final_p.read_bytes())

            item = dict(cand)
            item["is_short_remix"] = actual_vert
            item["asset_name"] = asset_name
            item["face_ratio"] = round(ratio, 2)
            existing_map[vid] = item
            upload_files.append(prepared)
            if actual_vert:
                vert_count += 1
            else:
                horiz_count += 1
            print(f"Prepared {asset_name} ({'vert' if actual_vert else 'horiz'}, {prepared.stat().st_size // 1024} KB)")

        manifest_out = td / "manifest.json"
        manifest_out.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "items": list(existing_map.values()),
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        upload_files.append(manifest_out)

        if upload_files:
            # Upload in batches to stay well within command-line length
            batch_size = 8
            for i in range(0, len(upload_files), batch_size):
                chunk = [str(p) for p in upload_files[i : i + batch_size]]
                subprocess.run(
                    ["gh", "release", "upload", tag, *chunk, "--repo", repo, "--clobber"],
                    check=True,
                )
            print(f"Vault updated cleanly: {len(existing_map)} total items (horiz={horiz_count}, vert={vert_count})")

    pipe.cleanup_storage()


if __name__ == "__main__":
    sync_vault()
