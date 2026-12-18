"""In-process job queue: long-running work happens in a thread pool, the API stays responsive."""
import logging
import errno
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.formats import AUDIO, VIDEO
from app.core.security import detect_format
from app.utils import storage
from app.utils.ffmpeg import probe

log = logging.getLogger("filemaster.jobs")


@dataclass
class Job:
    id: str
    kind: str
    source_id: str | None = None
    source_ids: tuple[str, ...] = ()
    state: str = "queued"  # queued | running | done | error
    progress: float = 0.0
    error: dict | None = None
    result: dict | None = None
    out_path: Path | None = None
    adopted: str | None = None  # file id created from this job's output (see /jobs/{id}/adopt)
    created: float = field(default_factory=time.time)

    def set_progress(self, value: float) -> None:
        self.progress = max(self.progress, min(float(value), 0.99))

    def public(self) -> dict:
        return {"id": self.id, "kind": self.kind, "state": self.state, "progress": round(self.progress, 3),
                "error": self.error, "result": self.result}


class JobManager:
    def __init__(self) -> None:
        self.pool = ThreadPoolExecutor(max_workers=get_settings().max_workers, thread_name_prefix="fm-job")
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def submit(self, kind: str, fn: Callable[[Job], tuple[Path, dict]], source_id: str | None = None,
               source_ids: tuple[str, ...] = ()) -> Job:
        protected_sources = tuple(dict.fromkeys((*source_ids, *((source_id,) if source_id else ()))))
        job = Job(id=storage.new_id(), kind=kind, source_id=source_id, source_ids=protected_sources)
        with self.lock:
            self._prune()
            outstanding = sum(j.state in ("queued", "running") for j in self.jobs.values())
            if outstanding >= get_settings().max_queued_jobs:
                raise AppError("queue_full", 429, max=get_settings().max_queued_jobs)
            storage.dir_for(job.id, create=True)
            storage.protect(job.id, *protected_sources)
            self.jobs[job.id] = job
        try:
            self.pool.submit(self._run, job, fn)
        except Exception:
            with self.lock:
                self.jobs.pop(job.id, None)
            storage.unprotect(job.id, *protected_sources)
            storage.delete(job.id, force=True)
            raise
        return job

    def _run(self, job: Job, fn: Callable[[Job], tuple[Path, dict]]) -> None:
        job.state = "running"
        try:
            out_path, result = fn(job)
            if not out_path.is_file() or out_path.stat().st_size <= 0:
                raise AppError("invalid_output", 422)
            _verify_output(out_path, result.get("format"))
            job.out_path, job.result, job.progress, job.state = out_path, result, 1.0, "done"
            storage.touch(job.id)
            for source_id in job.source_ids:
                storage.touch(source_id)
        except AppError as exc:
            job.error, job.state = {"code": exc.code, "params": exc.params}, "error"
            storage.delete(job.id, force=True)
        except OSError as exc:
            if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112:
                job.error, job.state = {"code": "disk_space_low", "params": {}}, "error"
            else:
                log.exception("job %s failed", job.id)
                job.error, job.state = {"code": "internal", "params": {}}, "error"
            storage.delete(job.id, force=True)
        except Exception:  # never leak internals to the client
            log.exception("job %s failed", job.id)
            job.error, job.state = {"code": "internal", "params": {}}, "error"
            storage.delete(job.id, force=True)
        finally:
            storage.unprotect(job.id, *job.source_ids)

    def get(self, job_id: str) -> Job:
        with self.lock:
            self._prune()
            job = self.jobs.get(job_id)
        if job is None:
            raise AppError("job_not_found", 404)
        return job

    def remove(self, job_id: str) -> None:
        with self.lock:
            self._prune()
            job = self.jobs.get(job_id)
            if job is None:
                raise AppError("job_not_found", 404)
            if job.state in ("queued", "running"):
                raise AppError("file_busy", 409)
            self.jobs.pop(job_id, None)
        storage.delete(job_id, force=True)

    def _prune(self) -> None:
        ttl = get_settings().file_ttl_minutes * 60
        for jid in [j.id for j in self.jobs.values() if j.state not in ("queued", "running") and time.time() - j.created > ttl]:
            self.jobs.pop(jid, None)


_manager: JobManager | None = None


def get_manager() -> JobManager:
    global _manager
    if _manager is None:
        _manager = JobManager()
    return _manager


def _verify_output(path: Path, fmt: str | None) -> None:
    """Check output container structure before making a job downloadable."""
    try:
        if fmt == "zip":
            with zipfile.ZipFile(path) as archive:
                if not archive.namelist() or archive.testzip() is not None:
                    raise ValueError("invalid ZIP result")
            return
        if not fmt or detect_format(path, f"result.{fmt}") != fmt:
            raise ValueError("output extension does not match output content")
        if fmt in AUDIO or fmt in VIDEO:
            media = probe(path)
            if fmt in AUDIO and not media["has_audio"] or fmt in VIDEO and not media["has_video"]:
                raise ValueError("output is missing its expected stream")
    except Exception as exc:
        if isinstance(exc, AppError) and exc.code == "invalid_output":
            raise
        raise AppError("invalid_output", 422) from exc
