"""Serial asynchronous job queue protecting browser-based Flow sessions."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from google_flow_studio.adapters.base import SessionVerificationRequiredError
from google_flow_studio.core.fs import atomic_write_text
from google_flow_studio.models import JobRecord, JobStatus, utc_now_iso

JobHandler = Callable[[JobRecord, Callable[[str], None]], Awaitable[dict[str, Any]]]


class SerialJobQueue:
    """Runs browser/media jobs strictly one at a time with durable JSON job state."""

    def __init__(self, jobs_dir: Path) -> None:
        self.jobs_dir = Path(jobs_dir).resolve()
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, JobRecord] = {}
        self._done_events: dict[str, asyncio.Event] = {}
        self._queue: asyncio.Queue[tuple[str, JobHandler]] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._load_existing()

    def _job_file(self, job_id: str) -> Path:
        return self.jobs_dir / f"{job_id}.json"

    def _load_existing(self) -> None:
        for file in self.jobs_dir.glob("*.json"):
            try:
                rec = JobRecord.model_validate_json(file.read_text(encoding="utf-8"))
                # Recover stale in-flight jobs left behind by a previous crash/exit
                if rec.status in (JobStatus.QUEUED, JobStatus.RUNNING):
                    rec.status = JobStatus.FAILED
                    rec.progress = "Interrupted"
                    rec.error = "Interrupted by previous process shutdown"
                    self._persist(rec)
                self._jobs[rec.job_id] = rec
            except Exception:
                continue

    def _persist(self, record: JobRecord) -> None:
        record.updated_at = utc_now_iso()
        atomic_write_text(
            self._job_file(record.job_id),
            record.model_dump_json(indent=2),
        )

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker_loop(), name="gfs-serial-worker")

    async def stop(self) -> None:
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        self._worker_task = None
        # Wake any pending waiters so run_and_wait never hangs on shutdown
        for evt in self._done_events.values():
            evt.set()

    def get(self, job_id: str) -> JobRecord | None:
        return self._jobs.get(job_id)

    def list_jobs(self, limit: int = 50) -> list[JobRecord]:
        items = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)
        return items[:limit]

    async def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        handler: JobHandler,
    ) -> JobRecord:
        self.start()
        job_id = f"{kind}_{uuid.uuid4().hex[:10]}"
        record = JobRecord(job_id=job_id, kind=kind, payload=payload)
        self._jobs[job_id] = record
        self._done_events[job_id] = asyncio.Event()
        self._persist(record)
        await self._queue.put((job_id, handler))
        return record

    async def run_and_wait(
        self,
        kind: str,
        payload: dict[str, Any],
        handler: JobHandler,
    ) -> JobRecord:
        record = await self.submit(kind, payload, handler)
        evt = self._done_events.get(record.job_id)
        if evt is not None:
            await evt.wait()
        return record

    async def _worker_loop(self) -> None:
        while True:
            job_id, handler = await self._queue.get()
            record = self._jobs[job_id]
            record.status = JobStatus.RUNNING
            record.progress = "Starting"
            self._persist(record)

            def update_progress(msg: str) -> None:
                record.progress = msg
                self._persist(record)

            try:
                result = await handler(record, update_progress)
                record.status = JobStatus.COMPLETED
                record.progress = "Completed"
                record.result = result
                record.error = None
                record.action_required = None
            except SessionVerificationRequiredError as exc:
                record.status = JobStatus.WAITING_FOR_USER
                record.progress = "Waiting for manual Google login or verification"
                record.action_required = str(exc)
                record.error = None
            except Exception as exc:
                record.status = JobStatus.FAILED
                record.progress = "Failed"
                record.error = f"{type(exc).__name__}: {exc}"
            finally:
                self._persist(record)
                evt = self._done_events.get(job_id)
                if evt is not None:
                    evt.set()
                self._queue.task_done()
