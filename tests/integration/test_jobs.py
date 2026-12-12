from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.db.models import Job, Run
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import DemoPipelinePayload, JobKind
from lgo.orchestrator.worker import Worker

IDEA = "01JABCDEFGHJKMNPQRSTVWXYZ0"


def payload() -> DemoPipelinePayload:
    return DemoPipelinePayload(idea_id=IDEA)


def test_job_runs_and_records_run(session_factory: sessionmaker[Session]) -> None:
    seen: list[str] = []

    def handler(run_id: str, p: BaseModel) -> str:
        seen.append(run_id)
        return "out-1"

    job_id = jobs.enqueue(session_factory, JobKind.DEMO_PIPELINE, payload())
    result = Worker(session_factory, {JobKind.DEMO_PIPELINE: handler}).run_once()
    assert result is not None and result.status == "succeeded"
    with session_factory() as s:
        job = s.get(Job, job_id)
        run = s.scalars(select(Run)).one()
    assert job is not None and job.status == "succeeded" and job.finished_at is not None
    assert run.status == "succeeded" and run.output_ref == "out-1" and seen == [run.id]


def test_failures_are_visible_and_retries_bounded(session_factory: sessionmaker[Session]) -> None:
    calls = 0

    def handler(run_id: str, p: BaseModel) -> str:
        nonlocal calls
        calls += 1
        raise RuntimeError("model said no; api_key=abcdef123456")

    job_id = jobs.enqueue(session_factory, JobKind.DEMO_PIPELINE, payload(), max_attempts=2)
    worker = Worker(session_factory, {JobKind.DEMO_PIPELINE: handler}, retry_base=timedelta(0))
    results = worker.run_until_idle()
    assert [r.status for r in results] == ["queued", "failed"]
    assert calls == 2
    assert worker.run_once() is None  # never runs a third time
    with session_factory() as s:
        job = s.get(Job, job_id)
        runs = list(s.scalars(select(Run)))
    assert job is not None and job.status == "failed" and job.attempts == 2
    assert job.last_error and "RuntimeError" in job.last_error
    assert "abcdef123456" not in job.last_error  # redacted
    assert len(runs) == 2 and all(r.status == "failed" and r.error for r in runs)


def test_retry_waits_for_backoff(session_factory: sessionmaker[Session]) -> None:
    def handler(run_id: str, p: BaseModel) -> str:
        raise RuntimeError("boom")

    jobs.enqueue(session_factory, JobKind.DEMO_PIPELINE, payload())
    worker = Worker(
        session_factory, {JobKind.DEMO_PIPELINE: handler}, retry_base=timedelta(hours=1)
    )
    assert worker.run_once() is not None
    assert worker.run_once() is None  # re-queued for later, not now


def test_lease_is_exclusive_under_concurrency(session_factory: sessionmaker[Session]) -> None:
    for _ in range(5):
        jobs.enqueue(session_factory, JobKind.DEMO_PIPELINE, payload())
    claimed: list[str] = []
    lock = threading.Lock()

    def grab(owner: str) -> None:
        while (job := jobs.lease_next(session_factory, owner)) is not None:
            with lock:
                claimed.append(job.id)

    threads = [threading.Thread(target=grab, args=(f"w{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(claimed) == 5 and len(set(claimed)) == 5


def test_expired_lease_is_recovered(session_factory: sessionmaker[Session]) -> None:
    job_id = jobs.enqueue(session_factory, JobKind.DEMO_PIPELINE, payload())
    first = jobs.lease_next(session_factory, "dead-worker", lease=timedelta(seconds=-1))
    assert first is not None
    again = jobs.lease_next(session_factory, "new-worker")
    assert again is not None and again.id == job_id and again.attempts == 2


def test_unknown_kind_and_wrong_payload_rejected(session_factory: sessionmaker[Session]) -> None:
    with pytest.raises(ValueError):
        jobs.enqueue(session_factory, "shell_command", payload())  # type: ignore[arg-type]

    class Other(BaseModel):
        x: int = 1

    with pytest.raises(TypeError):
        jobs.enqueue(session_factory, JobKind.DEMO_PIPELINE, Other())


def test_cancel_only_queued(session_factory: sessionmaker[Session]) -> None:
    job_id = jobs.enqueue(session_factory, JobKind.DEMO_PIPELINE, payload())
    assert jobs.cancel(session_factory, job_id)
    assert not jobs.cancel(session_factory, job_id)
    assert jobs.counts(session_factory) == {"cancelled": 1}
