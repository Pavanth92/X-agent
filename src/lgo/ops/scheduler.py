"""Daily operations: `lgo tick`.

Windows Task Scheduler runs `lgo tick` at logon and every 30 minutes (see
scripts/windows/install-lgo-task.ps1). Each tick is short-lived:

1. records a heartbeat (so the dashboard can show the trigger is alive);
2. stops if the automation switch is off;
3. takes the "pipeline" run lock, so two ticks (or a tick and a dashboard run) never use the
   GPU at the same time;
4. if today (IST) is a scheduled day and the run time has passed and today's run has not been
   queued yet, writes the daily editorial plan and queues today's run with the idempotency key
   ``daily:YYYY-MM-DD`` (queuing twice is impossible). A laptop that was asleep at the run
   time catches up later the same day; earlier missed days are recorded, never replayed;
5. runs the worker until the queue is idle (retries whose backoff has passed included);
6. unloads the local model from the GPU and releases the lock.

Nothing here publishes anything.
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import IST, ensure_utc, utcnow
from lgo.db.models import AppLock, AuditLog, Job, Schedule
from lgo.ops.process import owner_alive
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import ContentPipelinePayload, JobKind, OptimisePayload

if TYPE_CHECKING:
    from lgo.orchestrator.worker import WorkResult
    from lgo.runtime import Runtime

log = logging.getLogger(__name__)

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAILY = "daily_content"
LOCK = "pipeline"
LOCK_TTL = timedelta(minutes=45)
KEEPALIVE_S = 300.0


# --- schedule configuration ----------------------------------------------------------


def parse_days(value: str) -> list[str]:
    days = [d.strip().lower()[:3] for d in value.replace(";", ",").split(",") if d.strip()]
    bad = [d for d in days if d not in DAYS]
    if bad or not days:
        raise ValueError(f"days must be from {', '.join(DAYS)}")
    return [d for d in DAYS if d in days]


def parse_time(value: str) -> time:
    try:
        hh, mm = value.strip().split(":")
        t = time(int(hh), int(mm))
    except (ValueError, TypeError) as exc:
        raise ValueError("time must be HH:MM (24-hour, IST)") from exc
    return t


def get_schedule(sf: sessionmaker[Session]) -> Schedule:
    with sf() as s:
        sch = s.scalar(select(Schedule).where(Schedule.name == DAILY))
        if sch is None:  # created by migration 0005; recreated defensively
            sch = Schedule(
                name=DAILY, job_kind="content_pipeline", daily_at_ist="07:00", enabled=False
            )
            s.add(sch)
            s.commit()
        return sch


def update_schedule(
    sf: sessionmaker[Session],
    *,
    enabled: bool | None = None,
    at: str | None = None,
    days: str | None = None,
) -> None:
    with sf() as s:
        sch = s.scalar(select(Schedule).where(Schedule.name == DAILY))
        assert sch is not None
        if at is not None:
            sch.daily_at_ist = parse_time(at).strftime("%H:%M")
        if days is not None:
            sch.days_of_week = ",".join(parse_days(days))
        if enabled is not None:
            sch.enabled = enabled
        s.add(
            AuditLog(
                actor="human",
                action="schedule.update",
                target=sch.id,
                detail={"enabled": sch.enabled, "at": sch.daily_at_ist, "days": sch.days_of_week},
            )
        )
        s.commit()


def due_slot(sch: Schedule, now: datetime) -> str | None:
    """Today's slot (IST date) if a run is due now, else None."""
    if not sch.enabled or not sch.daily_at_ist:
        return None
    local = ensure_utc(now).astimezone(IST)
    if DAYS[local.weekday()] not in (sch.days_of_week or "").split(","):
        return None
    if local.time() < parse_time(sch.daily_at_ist):
        return None
    slot = local.date().isoformat()
    return None if sch.last_slot == slot else slot


def next_run(sch: Schedule, now: datetime) -> datetime | None:
    """Next scheduled run time (aware IST) after now, or None when disabled."""
    if not sch.enabled or not sch.daily_at_ist:
        return None
    local = ensure_utc(now).astimezone(IST)
    if due_slot(sch, now):
        return local  # due now (or catching up after the laptop was off)
    at = parse_time(sch.daily_at_ist)
    days = (sch.days_of_week or "").split(",")
    for offset in range(0, 8):
        d = local.date() + timedelta(days=offset)
        candidate = datetime.combine(d, at, tzinfo=IST)
        if DAYS[d.weekday()] in days and candidate > local and sch.last_slot != d.isoformat():
            return candidate
    return None


def missed_days(sch: Schedule, today: date) -> list[str]:
    """Scheduled days between the last run and today that never ran (informational)."""
    if not sch.last_slot:
        return []
    last = date.fromisoformat(sch.last_slot)
    days = (sch.days_of_week or "").split(",")
    out = []
    d = last + timedelta(days=1)
    while d < today and len(out) < 31:
        if DAYS[d.weekday()] in days:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


# --- run lock --------------------------------------------------------------------


def acquire_lock(
    sf: sessionmaker[Session], owner: str, ttl: timedelta = LOCK_TTL, *, name: str = LOCK
) -> bool:
    now = utcnow().replace(tzinfo=None)
    with sf() as s:
        s.execute(delete(AppLock).where(AppLock.name == name, AppLock.expires_at < now))
        s.add(AppLock(name=name, owner=owner, acquired_at=now, expires_at=now + ttl))
        try:
            s.commit()
            return True
        except IntegrityError:
            s.rollback()
            return False


def refresh_lock(
    sf: sessionmaker[Session], owner: str, ttl: timedelta = LOCK_TTL, *, name: str = LOCK
) -> bool:
    now = utcnow().replace(tzinfo=None)
    with sf() as s:
        done = s.execute(
            update(AppLock)
            .where(AppLock.name == name, AppLock.owner == owner)
            .values(expires_at=now + ttl)
        )
        s.commit()
        return bool(done.rowcount)  # type: ignore[attr-defined]


def release_lock(sf: sessionmaker[Session], owner: str, *, name: str = LOCK) -> None:
    with sf() as s:
        s.execute(delete(AppLock).where(AppLock.name == name, AppLock.owner == owner))
        s.commit()


def lock_holder(sf: sessionmaker[Session], *, name: str = LOCK) -> AppLock | None:
    now = utcnow().replace(tzinfo=None)
    with sf() as s:
        return s.scalar(select(AppLock).where(AppLock.name == name, AppLock.expires_at >= now))


def recover_dead(sf: sessionmaker[Session]) -> list[str]:
    """Free locks and job leases whose owning process no longer exists on this computer."""
    out: list[str] = []
    past = utcnow().replace(tzinfo=None) - timedelta(seconds=1)
    with sf() as s:
        for lock in list(s.scalars(select(AppLock))):
            if not owner_alive(lock.owner):
                out.append(f"lock {lock.name}")
                s.delete(lock)
        for job in s.scalars(select(Job).where(Job.status == "running")):
            if job.lease_owner and not owner_alive(job.lease_owner):
                out.append(f"job {job.kind}")
                job.lease_until = past
        if out:
            s.add(
                AuditLog(
                    actor="system", action="recovered.crash", target=None, detail={"freed": out}
                )
            )
        s.commit()
    return out


# --- tick --------------------------------------------------------------------------


@dataclass
class TickResult:
    status: str  # paused | busy | idle | ran
    queued: str | None = None
    jobs_run: list[str] = field(default_factory=list)
    stale_recovered: int = 0
    missed: list[str] = field(default_factory=list)
    message: str = ""
    failed: bool = False


def tick(
    rt: Runtime, now: datetime | None = None, *, run_worker: bool = True, max_jobs: int = 10
) -> TickResult:
    from lgo.ops.planning import ensure_daily_plan
    from lgo.research.sources import automation_on

    now = ensure_utc(now or utcnow())
    sf = rt.sf
    with sf() as s:
        sch = s.scalar(select(Schedule).where(Schedule.name == DAILY))
        if sch is not None:
            sch.heartbeat_at = now.replace(tzinfo=None)
            s.commit()
    sch = get_schedule(sf)

    if not automation_on(rt.settings.config_dir / "automation.yaml"):  # read fresh
        _set_status(sf, "paused", None)
        return TickResult("paused", message="automation stop switch is on")

    recover_dead(sf)
    if lock_holder(sf, name="supervisor") is not None:
        return TickResult("busy", message="the supervisor is running and does this work")

    owner = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    if not acquire_lock(sf, owner):
        return TickResult("busy", message="another run holds the pipeline lock")
    result = TickResult("idle")
    try:
        result.stale_recovered = len(jobs.stale_jobs(sf))
        slot = due_slot(sch, now)
        if slot:
            today = date.fromisoformat(slot)
            result.missed = missed_days(sch, today)
            if result.missed:
                with sf() as s:
                    s.add(
                        AuditLog(
                            actor="scheduler",
                            action="schedule.missed",
                            target=sch.id,
                            detail={"days": result.missed},
                        )
                    )
                    s.commit()
            try:
                ensure_daily_plan(rt, slot)
            except Exception as exc:  # a planning failure must not block the run
                with sf() as s:
                    s.add(
                        AuditLog(
                            actor="scheduler",
                            action="plan.failed",
                            target=slot,
                            detail={"error": str(exc)[:300]},
                        )
                    )
                    s.commit()
            result.queued = jobs.enqueue(
                sf,
                JobKind.CONTENT_PIPELINE,
                ContentPipelinePayload(auto=True, packages=True),
                max_attempts=3,
                idempotency_key=f"daily:{slot}",
                schedule_id=sch.id,
            )
            jobs.enqueue(
                sf,
                JobKind.OPTIMISE,
                OptimisePayload(reason="daily"),
                max_attempts=1,
                idempotency_key=f"optimise:{slot}",
            )
            with sf() as s:
                s.execute(update(Schedule).where(Schedule.id == sch.id).values(last_slot=slot))
                s.commit()
        if run_worker:
            _set_status(sf, "running", None)
            with _Keepalive(rt, owner):
                for _ in range(max_jobs):
                    r = rt.worker.run_once()
                    if r is None:
                        break
                    result.jobs_run.append(f"{r.job_id}:{r.status}")
                    result.failed = result.failed or r.status == "failed"
            result.status = "ran" if result.jobs_run else "idle"
            _update_from_jobs(sf, sch.id)
    finally:
        _unload_model(rt)
        release_lock(sf, owner)
    return result


class _Keepalive:
    """Renews the run lock and the running job's lease while a long run is alive. It ends with
    the process, so after a crash both still expire on their own."""

    def __init__(self, rt: Runtime, owner: str, every_s: float = KEEPALIVE_S) -> None:
        self._rt, self._owner, self._every = rt, owner, every_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while not self._stop.wait(self._every):
            try:
                refresh_lock(self._rt.sf, self._owner)
                jobs.extend_lease(self._rt.sf, self._rt.worker.owner)
            except SQLAlchemyError as exc:  # e.g. database busy: try again next time
                log.warning("keepalive failed: %s", type(exc).__name__)

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=10)


def run_queue(rt: Runtime, max_jobs: int = 50) -> tuple[str, list[WorkResult]]:
    """Run queued jobs by hand with the same stop switch, run lock and model unload as a
    scheduled tick. Returns ("paused" | "busy" | "ran", results)."""
    from lgo.research.sources import automation_on

    if not automation_on(rt.settings.config_dir / "automation.yaml"):
        return "paused", []
    owner = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    if not acquire_lock(rt.sf, owner):
        return "busy", []
    try:
        results: list[WorkResult] = []
        with _Keepalive(rt, owner):
            for _ in range(max_jobs):
                r = rt.worker.run_once()
                if r is None:
                    break
                results.append(r)
        return "ran", results
    finally:
        _unload_model(rt)
        release_lock(rt.sf, owner)


def run_now(rt: Runtime) -> str:
    """Dashboard 'Run now': queue a manual run (one per minute at most) for the next tick/worker."""
    stamp = utcnow().astimezone(IST).strftime("%Y-%m-%dT%H:%M")
    return jobs.enqueue(
        rt.sf,
        JobKind.CONTENT_PIPELINE,
        ContentPipelinePayload(auto=True, packages=True),
        max_attempts=2,
        idempotency_key=f"manual:{stamp}",
    )


def _set_status(sf: sessionmaker[Session], status: str, error: str | None) -> None:
    with sf() as s:
        s.execute(
            update(Schedule)
            .where(Schedule.name == DAILY)
            .values(last_status=status, last_error=error)
        )
        s.commit()


def _update_from_jobs(sf: sessionmaker[Session], schedule_id: str) -> None:
    with sf() as s:
        last = s.scalar(
            select(Job)
            .where(Job.schedule_id == schedule_id)
            .order_by(Job.created_at.desc())
            .limit(1)
        )
        sch = s.get(Schedule, schedule_id)
        assert sch is not None
        if last is None:
            sch.last_status = "scheduled" if sch.enabled else "paused"
        elif last.status == "succeeded":
            sch.last_status, sch.last_error = "completed", None
            sch.last_success_at = last.finished_at
        elif last.status == "failed":
            sch.last_status, sch.last_error = "failed", last.last_error
        elif last.status == "queued":
            sch.last_status, sch.last_error = (
                "retrying" if last.attempts else "scheduled",
                last.last_error,
            )
        else:
            sch.last_status = last.status
        s.commit()


def _unload_model(rt: Runtime) -> None:
    if rt.ollama is None:
        return
    ocfg = rt.providers.providers.get("ollama")
    if ocfg is None:
        return
    for spec in ocfg.models.values():
        rt.ollama.unload(spec.id)
