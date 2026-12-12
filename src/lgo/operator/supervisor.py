"""The always-on supervisor: `lgo supervise`.

One process, one loop. Each step: renew its own lock, read the stop switch and settings from
disk, queue whatever is due (each slot at most once, ever), run the queue by priority, free
the GPU, check for problems, sleep. All state is in the database, so after a crash or restart
the next supervisor continues: interrupted jobs are picked up when their lease ends and no
slot is queued twice. Every job stops at its deadline between steps.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from lgo.content.pipeline import _today_start_utc
from lgo.core.redact import redact
from lgo.core.time import IST, ensure_utc, utcnow
from lgo.db.models import AuditLog, Job, LLMCall, Source
from lgo.operator import editorial, ingest, learning, publishing
from lgo.operator.alerts import raise_alert, resolve_alert
from lgo.operator.config import OperatorConfig, operator_config
from lgo.ops import scheduler as sch
from lgo.ops.backup import backup_assets, backup_db
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import ContentPipelinePayload, JobKind, OptimisePayload
from lgo.research.sources import automation_on

if TYPE_CHECKING:
    from lgo.runtime import Runtime

log = logging.getLogger(__name__)
LOCK = "supervisor"
LOCK_TTL = timedelta(minutes=3)
HEARTBEAT_S = 45.0
STEP_S = 30.0
P_EDITORIAL, P_INGEST, P_PUBLISH, P_PRODUCE, P_OPTIMISE, P_BACKUP = 10, 15, 20, 40, 60, 70


def operator_dir(rt: Runtime) -> Path:
    return rt.settings.backup_dir.parent / "lgo-operator"


def config_of(rt: Runtime) -> tuple[OperatorConfig, str | None]:
    return operator_config(rt.settings.config_dir / "operator.yaml")


def slot(now: datetime, every_min: int) -> str:
    """Stable name of the current IST slot, e.g. 2026-12-02T14:15 for 45-minute slots."""
    local = ensure_utc(now).astimezone(IST)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    n = int((local - start).total_seconds() // 60 // every_min)
    return (start + timedelta(minutes=n * every_min)).strftime("%Y-%m-%dT%H:%M")


def model_minutes_today(rt: Runtime) -> float:
    with rt.sf() as s:
        ms = s.scalar(
            select(func.coalesce(func.sum(LLMCall.latency_ms), 0)).where(
                LLMCall.created_at >= _today_start_utc(), LLMCall.provider_kind == "local"
            )
        )
    return float(ms or 0) / 60000


def produce_reason(rt: Runtime, cfg: OperatorConfig, now: datetime) -> str | None:
    """None when a production run is wanted now, otherwise why not."""
    if editorial.operator_capacity(rt, cfg) <= 0:
        return "today's target is reached or enough drafts are waiting"
    day = ensure_utc(now).astimezone(IST).date().isoformat()
    with rt.sf() as s:
        runs = (
            s.scalar(
                select(func.count())
                .select_from(Job)
                .where(Job.idempotency_key.like(f"op:produce:{day}%"))
            )
            or 0
        )
        open_run = s.scalar(
            select(Job.id).where(
                Job.kind == JobKind.CONTENT_PIPELINE.value, Job.status.in_(("queued", "running"))
            )
        )
    if open_run:
        return "a production run is already queued"
    if runs >= cfg.max_produce_runs:
        return f"{runs} production runs today (limit {cfg.max_produce_runs})"
    used = model_minutes_today(rt)
    if used >= cfg.max_model_minutes:
        return f"{used:.0f} model minutes today (limit {cfg.max_model_minutes})"
    return None


def enqueue_due(rt: Runtime, cfg: OperatorConfig, now: datetime) -> list[str]:
    out = []

    def add(kind: JobKind, key: str, priority: int, payload: BaseModel, attempts: int = 2) -> None:
        before = utcnow().replace(tzinfo=None)
        jid = jobs.enqueue(
            rt.sf,
            kind,
            payload,
            max_attempts=attempts,
            idempotency_key=f"op:{key}",
            priority=priority,
        )
        with rt.sf() as s:
            job = s.get(Job, jid)
            if job is not None and job.created_at >= before - timedelta(seconds=1):
                out.append(key)

    note = OptimisePayload(reason="operator")
    if produce_reason(rt, cfg, now) is None:
        add(
            JobKind.CONTENT_PIPELINE,
            f"produce:{slot(now, cfg.produce_every_min)}",
            P_PRODUCE,
            ContentPipelinePayload(auto=True, packages=True, operator=True),
            3,
        )
    add(JobKind.INGEST, f"ingest:{slot(now, 15)}", P_INGEST, note)
    add(JobKind.EDITORIAL, f"editorial:{slot(now, 15)}", P_EDITORIAL, note)
    add(JobKind.PUBLISH, f"publish:{slot(now, 15)}", P_PUBLISH, note)
    add(JobKind.OPTIMISE, f"optimise:{slot(now, 360)}", P_OPTIMISE, note, 1)
    add(JobKind.BACKUP, f"backup:{slot(now, 1440)}", P_BACKUP, note)
    return out


def handlers(get_rt: Callable[[], Runtime]) -> dict[JobKind, Callable[[str, BaseModel], str]]:
    def do_editorial(_run: str, _p: BaseModel) -> str:
        rt = get_rt()
        cfg, problem = config_of(rt)
        if problem:
            raise RuntimeError(problem)
        return str(editorial.run_editorial(rt, cfg))[:80]

    def do_publish(_run: str, _p: BaseModel) -> str:
        rt = get_rt()
        cfg, problem = config_of(rt)
        if problem:
            raise RuntimeError(problem)
        folder = operator_dir(rt)
        got = publishing.read_receipts(rt, folder)
        queued = publishing.fill_queue(rt, cfg)
        sent = publishing.export_due(rt, cfg, publishing.CoworkHandoff(folder))
        publishing.watch(rt, cfg)
        return f"queued {queued}, handed over {sent}, receipts {got}"[:80]

    def do_ingest(_run: str, _p: BaseModel) -> str:
        rt = get_rt()
        got = ingest.read_inbox(rt, operator_dir(rt))
        learning.evaluate(rt.sf)
        return str(got)[:80]

    def do_backup(_run: str, _p: BaseModel) -> str:
        rt = get_rt()
        backup_db(rt.settings.db_path, rt.settings.backup_dir, "auto-daily")
        return f"files {backup_assets(rt.settings.data_dir / 'assets', rt.settings.backup_dir)}"

    return {
        JobKind.EDITORIAL: do_editorial,
        JobKind.PUBLISH: do_publish,
        JobKind.INGEST: do_ingest,
        JobKind.BACKUP: do_backup,
    }


def check_health(rt: Runtime, cfg: OperatorConfig, problem: str | None, now: datetime) -> None:
    sf = rt.sf

    def flag(key: str, bad: bool, severity: str, message: str) -> None:
        if bad:
            raise_alert(sf, key, severity, message)
        else:
            resolve_alert(sf, key)

    flag("config", problem is not None, "critical", problem or "")
    day_ago = (now - timedelta(days=1)).replace(tzinfo=None)
    with sf() as s:
        failed = list(
            s.scalars(
                select(Job).where(
                    Job.status == "failed",
                    Job.finished_at >= day_ago,
                    Job.kind != JobKind.DEMO_PIPELINE.value,
                )
            )
        )
        old = [
            x.name
            for x in s.scalars(select(Source).where(Source.enabled))
            if x.kind in ("hn", "arxiv", "rss")
            and (x.last_fetched_at is None or x.last_fetched_at < day_ago - timedelta(hours=12))
        ]
    flag(
        "jobs.failed",
        bool(failed),
        "critical",
        f"{len(failed)} job(s) failed in the last day; last: {failed[-1].last_error if failed else ''}",
    )
    flag("sources.old", bool(old), "warning", f"No fresh research for 36 hours: {', '.join(old)}")
    down = rt.ollama is not None and not rt.ollama.status().reachable
    flag("model.down", down, "critical", "Ollama is not running; production is waiting.")
    local = ensure_utc(now).astimezone(IST)
    with sf() as s:
        got = editorial.accepted_today(s)
    behind = cfg.editorial_mode == "auto" and local.hour >= 20 and got < cfg.daily_items
    flag(
        "target.behind",
        behind,
        "warning",
        f"{got} of {cfg.daily_items} items accepted today. Weak drafts are not used to fill the gap.",
    )


def keep_awake(on: bool) -> bool:
    """Ask Windows not to sleep while this process runs (the screen may still turn off).
    Ends by itself with the process; no power setting is changed."""
    if sys.platform != "win32":
        return False
    continuous, system_required = 0x80000000, 0x00000001
    flags = continuous | (system_required if on else 0)
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))


@dataclass
class StepResult:
    state: str  # stopped | off | busy | ran | idle | lost
    queued: list[str]
    done: list[str]


def step(rt: Runtime, now: datetime | None = None) -> StepResult:
    now = now or utcnow()
    cfg, problem = config_of(rt)
    rt.worker.deadline = timedelta(minutes=cfg.job_deadline_min)
    check_health(rt, cfg, problem, now)
    if not automation_on(rt.settings.config_dir / "automation.yaml"):
        return StepResult("stopped", [], [])
    if not cfg.operator_enabled:
        return StepResult("off", [], [])
    learning.ensure_tests(rt.sf)
    queued = enqueue_due(rt, cfg, now)
    with rt.sf() as s:
        due = s.scalar(
            select(Job.id).where(
                Job.status.in_(("queued", "running")),
                Job.run_after <= utcnow().replace(tzinfo=None),
            )
        )
    if due is None:
        return StepResult("idle", queued, [])
    state, results = sch.run_queue(rt, 20)
    if state != "ran":
        return StepResult("busy", queued, [])
    # New drafts are decided straight away instead of at the next 15-minute slot.
    if any(r.status == "succeeded" for r in results) and cfg.editorial_mode == "auto":
        key = f"op:editorial:after:{results[-1].job_id}"
        if any(_kind(rt, r.job_id) == JobKind.CONTENT_PIPELINE.value for r in results):
            for kind, p in ((JobKind.EDITORIAL, P_EDITORIAL), (JobKind.PUBLISH, P_PUBLISH)):
                jobs.enqueue(
                    rt.sf,
                    kind,
                    OptimisePayload(reason="after production"),
                    idempotency_key=f"{key}:{kind.value}",
                    priority=p,
                )
            results += sch.run_queue(rt, 5)[1]
    return StepResult("ran", queued, [f"{_kind(rt, r.job_id)}:{r.status}" for r in results])


def _kind(rt: Runtime, job_id: str) -> str:
    with rt.sf() as s:
        job = s.get(Job, job_id)
        return job.kind if job else "?"


class _Beat:
    """Renews the supervisor lock from its own thread, so a long job never looks dead."""

    def __init__(self, rt: Runtime, owner: str) -> None:
        self._rt, self._owner = rt, owner
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while not self._stop.wait(HEARTBEAT_S):
            try:
                if not sch.refresh_lock(self._rt.sf, self._owner, LOCK_TTL, name=LOCK):
                    self.lost.set()
                    return
            except SQLAlchemyError as exc:
                log.warning("heartbeat failed: %s", type(exc).__name__)

    def __enter__(self) -> _Beat:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def supervise(
    rt: Runtime,
    stop: threading.Event | None = None,
    *,
    max_steps: int | None = None,
    step_s: float = STEP_S,
) -> int:
    """Run until stopped. 0 = normal end, 3 = another supervisor is running, 4 = lock lost."""
    stop = stop or threading.Event()
    owner = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    sch.recover_dead(rt.sf)
    if not sch.acquire_lock(rt.sf, owner, LOCK_TTL, name=LOCK):
        return 3
    _audit(rt, "supervisor.start", {"pid": os.getpid()})
    print(f"supervisor started ({owner})", flush=True)
    last, steps, awake = None, 0, False
    try:
        with _Beat(rt, owner) as beat:
            while not stop.is_set() and not beat.lost.is_set():
                cfg, _ = config_of(rt)
                want = cfg.keep_awake and cfg.operator_enabled
                if want != awake:
                    awake = keep_awake(want) and want
                try:
                    r = step(rt)
                    resolve_alert(rt.sf, "supervisor.step")
                    if r.done or r.state != last:
                        stamp = utcnow().astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")
                        print(f"{stamp} {r.state} queued={r.queued} done={r.done}", flush=True)
                    last = r.state
                except Exception as exc:  # one bad step must not end the supervisor
                    msg = redact(f"{type(exc).__name__}: {exc}")[:300]
                    log.warning("step failed: %s", msg)
                    try:
                        raise_alert(rt.sf, "supervisor.step", "critical", f"A step failed: {msg}")
                    except SQLAlchemyError:
                        log.warning("the alert could not be stored")
                steps += 1
                if max_steps is not None and steps >= max_steps:
                    break
                stop.wait(step_s)
            return 4 if beat.lost.is_set() else 0
    finally:
        if awake:
            keep_awake(False)
        sch._unload_model(rt)
        sch.release_lock(rt.sf, owner, name=LOCK)
        _audit(rt, "supervisor.stop", {"pid": os.getpid(), "steps": steps})


def _audit(rt: Runtime, action: str, detail: dict) -> None:
    with rt.sf() as s:
        s.add(AuditLog(actor="system", action=action, target=None, detail=detail))
        s.commit()
