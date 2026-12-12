"""Single worker. Runs on demand (`lgo worker` or a dashboard button), never as a service."""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta

from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.redact import redact
from lgo.core.time import utcnow
from lgo.db.models import Job, Run
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import PAYLOAD_MODELS, JobKind

log = logging.getLogger(__name__)

# A handler receives the run id and validated payload and returns an output reference (an id).
Handler = Callable[[str, BaseModel], str]


@dataclass
class WorkResult:
    job_id: str
    run_id: str
    status: str  # succeeded | queued (will retry) | failed
    error: str | None = None


class Worker:
    def __init__(
        self,
        sf: sessionmaker[Session],
        handlers: Mapping[JobKind, Handler],
        *,
        owner: str | None = None,
        retry_base: timedelta = timedelta(seconds=30),
        deadline: timedelta = timedelta(minutes=40),
    ) -> None:
        self.deadline = deadline
        self._started: float | None = None
        self._sf = sf
        self._handlers = dict(handlers)
        # unique per worker: a job taken over by another process is never mistaken for ours
        self._owner = owner or f"worker-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._retry_base = retry_base

    @property
    def owner(self) -> str:
        return self._owner

    def run_once(self) -> WorkResult | None:
        job = jobs.lease_next(self._sf, self._owner)
        if job is None:
            return None
        if job.attempts > job.max_attempts:
            # stale lease recovered after the final attempt crashed
            status = jobs.fail(
                self._sf, job.id, self._owner, "attempts exhausted", retry_in=timedelta(0)
            )
            return WorkResult(job.id, "", status, "attempts exhausted")
        return self._execute(job)

    def overdue(self) -> bool:
        """The running job passed its deadline. Long jobs check this between steps and stop
        cleanly; every single model call and fetch has its own shorter timeout."""
        return (
            self._started is not None
            and time.monotonic() - self._started > self.deadline.total_seconds()
        )

    def run_until_idle(self, max_jobs: int = 50) -> list[WorkResult]:
        results: list[WorkResult] = []
        for _ in range(max_jobs):
            result = self.run_once()
            if result is None:
                break
            results.append(result)
        return results

    def _execute(self, job: Job) -> WorkResult:
        with self._sf() as s:
            run = Run(job_id=job.id, pipeline=job.kind, attempt=job.attempts, status="running")
            s.add(run)
            s.commit()
            run_id = run.id

        self._started = time.monotonic()
        try:
            kind = JobKind(job.kind)
            handler = self._handlers[kind]
            payload = PAYLOAD_MODELS[kind].model_validate(job.payload)
            output_ref = handler(run_id, payload)
        except Exception as exc:  # every failure must be visible, never swallowed
            message = redact(f"{type(exc).__name__}: {exc}")
            log.warning("job %s run %s failed: %s", job.id, run_id, message)
            self._finish_run(run_id, "failed", error=message)
            backoff = self._retry_base * (2 ** max(0, job.attempts - 1))
            # Some failures (e.g. the local model server is down) declare their own wait.
            declared = getattr(exc, "retry_in", None)
            if isinstance(declared, timedelta):
                backoff = max(backoff, declared)
            status = jobs.fail(self._sf, job.id, self._owner, message, retry_in=backoff)
            return WorkResult(job.id, run_id, status, message)

        self._finish_run(run_id, "succeeded", output_ref=output_ref)
        jobs.complete(self._sf, job.id, self._owner)
        return WorkResult(job.id, run_id, "succeeded")

    def _finish_run(
        self, run_id: str, status: str, *, error: str | None = None, output_ref: str | None = None
    ) -> None:
        with self._sf() as s:
            run = s.get(Run, run_id)
            assert run is not None
            run.status = status
            run.error = error[:2000] if error else None
            run.output_ref = output_ref
            run.finished_at = utcnow().replace(tzinfo=None)
            s.commit()
