"""SQLite-backed job queue.

Job kinds are a fixed allow-list (JobKind). Payloads are validated per kind.
Nothing derived from model output or imported text can create a job kind.
Leasing is a single atomic UPDATE ... RETURNING, so two workers can never take
the same job.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.redact import redact
from lgo.core.time import utcnow
from lgo.db.models import Job


class JobKind(StrEnum):
    DEMO_PIPELINE = "demo_pipeline"
    CONTENT_PIPELINE = "content_pipeline"
    OPTIMISE = "optimise"
    EDITORIAL = "editorial"
    PUBLISH = "publish"
    INGEST = "ingest"
    BACKUP = "backup"


class DemoPipelinePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idea_id: str = Field(min_length=26, max_length=26)
    route: str = Field(default="demo", pattern=r"^[a-z][a-z0-9_]{0,39}$")


class ContentPipelinePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    route: Literal["content", "content_fake"] = "content"
    fetch: bool = True
    force_fetch: bool = False
    max_topics: int | None = Field(default=None, ge=1, le=10)
    niche_id: str | None = Field(default=None, min_length=26, max_length=26)
    experiment_id: str | None = Field(default=None, min_length=26, max_length=26)
    # Phase 2.3
    auto: bool = False  # strategy decides which active niches get capacity
    operator: bool = False  # Phase 2.7: run by the autonomous operator
    packages: bool = False  # plan a full content package (format, thread, creative brief)


class OptimisePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="manual", max_length=60)


PAYLOAD_MODELS: dict[JobKind, type[BaseModel]] = {
    JobKind.DEMO_PIPELINE: DemoPipelinePayload,
    JobKind.CONTENT_PIPELINE: ContentPipelinePayload,
    JobKind.OPTIMISE: OptimisePayload,
    JobKind.EDITORIAL: OptimisePayload,
    JobKind.PUBLISH: OptimisePayload,
    JobKind.INGEST: OptimisePayload,
    JobKind.BACKUP: OptimisePayload,
}

# Long enough for a full local-model pipeline run; a crashed run is recovered after this.
DEFAULT_LEASE = timedelta(minutes=30)


def _naive(dt: datetime) -> datetime:  # DB stores naive UTC
    return dt.replace(tzinfo=None)


def _sql_dt(dt: datetime) -> str:
    """Same text format SQLAlchemy's SQLite DateTime type writes, for raw SQL comparisons."""
    return _naive(dt).strftime("%Y-%m-%d %H:%M:%S.%f")


def enqueue(
    sf: sessionmaker[Session],
    kind: JobKind,
    payload: BaseModel,
    *,
    max_attempts: int = 3,
    idempotency_key: str | None = None,
    schedule_id: str | None = None,
    priority: int = 50,
) -> str:
    """Add a job. With an idempotency key, enqueuing the same logical job twice returns the
    existing job instead of creating a duplicate (safe for retries and repeated triggers)."""
    kind = JobKind(kind)
    model = PAYLOAD_MODELS[kind]
    if not isinstance(payload, model):
        raise TypeError(f"{kind} needs a {model.__name__} payload")
    if not 1 <= max_attempts <= 5:
        raise ValueError("max_attempts must be between 1 and 5")
    with sf() as s:
        if idempotency_key:
            existing = s.scalar(select(Job.id).where(Job.idempotency_key == idempotency_key))
            if existing:
                return existing
        job = Job(
            kind=kind.value,
            payload=payload.model_dump(),
            max_attempts=max_attempts,
            idempotency_key=idempotency_key,
            schedule_id=schedule_id,
            priority=priority,
        )
        s.add(job)
        try:
            s.commit()
        except IntegrityError:  # a concurrent enqueue with the same key won
            s.rollback()
            found = s.scalar(select(Job.id).where(Job.idempotency_key == idempotency_key))
            assert found is not None
            return found
        return job.id


def stale_jobs(sf: sessionmaker[Session]) -> list[Job]:
    """Jobs marked running whose lease has expired: their worker crashed or was killed.
    They are picked up again by the next worker (lease_next) and are listed in the dashboard."""
    now = _naive(utcnow())
    with sf() as s:
        return list(s.scalars(select(Job).where(Job.status == "running", Job.lease_until < now)))


def lease_next(
    sf: sessionmaker[Session], owner: str, lease: timedelta = DEFAULT_LEASE
) -> Job | None:
    """Atomically claim the next runnable job (queued and due, or running with an expired lease)."""
    now = _naive(utcnow())
    with sf() as s:
        row = s.execute(
            text(
                """
                UPDATE jobs
                   SET status = 'running',
                       attempts = attempts + 1,
                       lease_owner = :owner,
                       lease_until = :lease_until
                 WHERE id = (
                       SELECT id FROM jobs
                        WHERE (status = 'queued' AND run_after <= :now)
                           OR (status = 'running' AND lease_until < :now)
                        ORDER BY priority, run_after, id
                        LIMIT 1)
                RETURNING id
                """
            ),
            {"owner": owner, "lease_until": _sql_dt(now + lease), "now": _sql_dt(now)},
        ).first()
        s.commit()
        if row is None:
            return None
        return s.get(Job, row[0])


def extend_lease(sf: sessionmaker[Session], owner: str, lease: timedelta = DEFAULT_LEASE) -> None:
    """Keep the owner's running job leased while its worker is alive."""
    with sf() as s:
        s.execute(
            update(Job)
            .where(Job.status == "running", Job.lease_owner == owner)
            .values(lease_until=_naive(utcnow() + lease))
        )
        s.commit()


def complete(sf: sessionmaker[Session], job_id: str, owner: str) -> None:
    with sf() as s:
        s.execute(
            update(Job)
            .where(Job.id == job_id, Job.lease_owner == owner, Job.status == "running")
            .values(
                status="succeeded", lease_owner=None, lease_until=None, finished_at=_naive(utcnow())
            )
        )
        s.commit()


def fail(
    sf: sessionmaker[Session], job_id: str, owner: str, error: str, *, retry_in: timedelta
) -> str:
    """Record a failure. Re-queues while attempts remain, else marks failed. Returns new status."""
    with sf() as s:
        job = s.get(Job, job_id)
        if job is None or job.lease_owner != owner or job.status != "running":
            return job.status if job else "missing"
        job.last_error = redact(error)[:2000]
        job.lease_owner = None
        job.lease_until = None
        if job.attempts >= job.max_attempts:
            job.status = "failed"
            job.finished_at = _naive(utcnow())
        else:
            job.status = "queued"
            job.run_after = _naive(utcnow() + retry_in)
        s.commit()
        return job.status


def cancel(sf: sessionmaker[Session], job_id: str) -> bool:
    with sf() as s:
        result = s.execute(
            update(Job).where(Job.id == job_id, Job.status == "queued").values(status="cancelled")
        )
        s.commit()
        return bool(result.rowcount)  # type: ignore[attr-defined]


def recent(sf: sessionmaker[Session], limit: int = 20) -> list[Job]:
    with sf() as s:
        return list(
            s.scalars(select(Job).order_by(Job.created_at.desc(), Job.id.desc()).limit(limit))
        )


def counts(sf: sessionmaker[Session]) -> dict[str, int]:
    with sf() as s:
        rows = s.execute(text("SELECT status, COUNT(*) FROM jobs GROUP BY status")).all()
    return {str(r[0]): int(r[1]) for r in rows}
