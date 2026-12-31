"""Durable manual image requests. Keep panel assignments across partial deliveries."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from PIL import Image, ImageOps

from .base import ImageProvider


@dataclass
class Job:
    filename: str
    scene_ids: list[int]
    aspect_ratio: str
    prompt: str
    kind: str = "scene"
    status: str = "pending"

    def __post_init__(self):
        if Path(self.filename).name != self.filename or not self.filename.endswith(".png"):
            raise ValueError(f"Invalid image job filename {self.filename!r}")
        if self.kind == "grid" and not 1 <= len(self.scene_ids) <= 4:
            raise ValueError("Grid requests must contain one to four scene IDs")


class BatchDropProvider(ImageProvider):
    """Use a run's inbox without browser, model or network dependencies."""

    def __init__(self, run_dir: Path):
        self.run_dir = Path(run_dir)
        self.inbox = self.run_dir / "inbox"
        self.path = self.run_dir / "pending_image_jobs.json"
        self.jobs: dict[str, Job] = {}
        if self.path.is_file():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for entry in data["jobs"]:
                job = Job(**entry)
                self.jobs[job.filename] = job

    def pending(self, *kinds):
        return [
            j
            for j in self.jobs.values()
            if j.status == "pending" and (not kinds or j.kind in kinds)
        ]

    def save(self, reference):
        self.inbox.mkdir(exist_ok=True, parents=True)
        data = {
            "run_id": self.run_dir.name,
            "reference_image": str(reference),
            "jobs": [asdict(job) for job in self.jobs.values()],
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        lines = [
            "# Pending artwork",
            f"Attach `{reference}` for each request. Save the full-resolution "
            "result with the filename shown, then rerun the same stage. Grid panels follow reading order.",
        ]
        for job in self.pending():
            label = ", ".join(map(str, job.scene_ids)) or "thumbnail"
            lines += [f"## inbox/{job.filename} · {job.aspect_ratio} · {label}", job.prompt]
        if not self.pending():
            lines.append("All requests have been imported.")
        (self.run_dir / "pending_prompts.md").write_text(
            "\n\n".join(lines) + "\n", encoding="utf-8"
        )

    def find_source(self, filename: str) -> Path | None:
        if not self.inbox.is_dir():
            return None
        stem = Path(filename).stem.casefold()
        stems = {stem}
        if stem.startswith("scene_") and "_retry_" in stem:
            stems.add(stem.split("_retry_")[0])
        if stem == "thumbnail_raw":
            stems.add("thumbnail")
        candidates = [
            p
            for p in self.inbox.iterdir()
            if p.is_file()
            and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
            and p.stem.casefold() in stems
        ]
        if "_retry_" in stem:
            # Only accept a new scene_XX drop, never the original failed single.
            target = self.run_dir / "scenes" / (stem.split("_retry_")[0] + ".png")
            if target.is_file():
                candidates = [
                    p
                    for p in candidates
                    if p.stem.casefold() == stem or p.stat().st_mtime_ns > target.stat().st_mtime_ns
                ]
        return max(candidates, key=lambda p: p.stat().st_mtime_ns, default=None)

    def generate(self, prompt, ref_image_path, aspect_ratio, out_path):
        source = self.find_source(out_path.name)
        if source is None:
            raise FileNotFoundError(self.inbox / out_path.name)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as im:
            ImageOps.exif_transpose(im).convert("RGB").save(out_path, format="PNG")
        return "batch_drop"
