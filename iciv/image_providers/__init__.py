"""Choose an image backend once per stage and persist unresolved manual requests."""

import logging
from pathlib import Path

from .base import ImageProvider, ImageQuotaUnavailable, ProviderUnavailable
from .batch_drop import BatchDropProvider, Job

PROVIDERS = ("auto", "clipflow", "batch_drop", "gemini_api")
GRID_MODES = ("auto", "1x1", "2x2")
logger = logging.getLogger(__name__)


class ImageSession:
    def __init__(self, cfg, run_id, *, client=None, provider=None):
        self.cfg = cfg
        self.queue = BatchDropProvider(cfg.run_dir(run_id))
        self.work = cfg.run_temp_dir(run_id) / "image_jobs"
        self.work.mkdir(parents=True, exist_ok=True)
        self.reference = cfg.character_sheet_path
        choice = provider or cfg.image_provider
        self.auto = choice == "auto"
        if self.auto:
            from iciv.gemini_client import vertex_enabled

            if self.queue.pending():
                choice = "batch_drop"
            elif client is not None or cfg.gemini_api_key or vertex_enabled():
                choice = "gemini_api"
            else:
                choice = "batch_drop"
        self.backend: ImageProvider
        if choice == "batch_drop":
            self.backend = self.queue
        elif choice == "gemini_api":
            from .gemini_api import GeminiAPIProvider

            self.backend = GeminiAPIProvider(cfg, client)
        elif choice == "clipflow":
            from .clipflow_provider import ClipflowProvider

            raise ProviderUnavailable(ClipflowProvider.reason)
        else:
            raise ValueError(f"Unknown image provider {choice!r}")
        logger.info("Image provider: %s", choice)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.backend.close()

    def request(self, job: Job) -> tuple[Path, str] | None:
        path = self.work / job.filename
        if self.backend is not self.queue:
            try:
                return path, self.backend.generate(
                    job.prompt, self.reference, job.aspect_ratio, path
                )
            except ProviderUnavailable as exc:
                if not self.auto and not isinstance(exc, ImageQuotaUnavailable):
                    raise
                logger.warning("Switching to batch_drop: %s", exc)
                self.backend.close()
                self.backend = self.queue
        if self.queue.jobs.get(job.filename) != job:
            self.queue.jobs[job.filename] = job
            self.queue.save(self.reference)
        if self.queue.find_source(job.filename) is None:
            return None
        return path, self.queue.generate(job.prompt, self.reference, job.aspect_ratio, path)

    def complete(self, job, source):
        if job.filename in self.queue.jobs:
            self.queue.jobs[job.filename].status = "completed"
            self.queue.save(self.reference)
        source.unlink(missing_ok=True)
