"""Daily operations view: schedule, status, failures with fixes, today's numbers, model, stop switch."""

from __future__ import annotations

import threading
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import delete, func, select

from lgo.core.time import IST, ensure_utc, format_ist, utcnow
from lgo.db.models import (
    ContentPackage,
    Draft,
    EditorialPlan,
    Job,
    LLMCall,
    SourceItem,
    SourceItemMeta,
)
from lgo.experiments.niches import today_ist
from lgo.ops import scheduler as sch_mod
from lgo.ops.planning import STRONG_SCORE, ensure_daily_plan, open_opportunity_counts
from lgo.ops.switch import advice, set_automation
from lgo.orchestrator import jobs
from lgo.providers.adapters.ollama import loaded_models
from lgo.research.sources import load_automation, source_health
from lgo.runtime import Runtime

Render = Callable[..., Response]


def _today_start_naive() -> datetime:
    """Midnight IST today, as naive UTC (how SQLite stores timestamps)."""
    start = utcnow().astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(UTC).replace(tzinfo=None)


def ops_context(rt: Runtime) -> dict[str, Any]:
    now = utcnow()
    sch = sch_mod.get_schedule(rt.sf)
    auto = load_automation(rt.settings.config_dir / "automation.yaml")
    nxt = sch_mod.next_run(sch, now)
    holder = sch_mod.lock_holder(rt.sf)
    heartbeat_ok = bool(
        sch.heartbeat_at and now - ensure_utc(sch.heartbeat_at) <= timedelta(minutes=45)
    )
    start = _today_start_naive()
    with rt.sf() as s:
        running = list(s.scalars(select(Job).where(Job.status == "running")))
        queued = s.scalar(select(func.count()).select_from(Job).where(Job.status == "queued")) or 0
        failed = list(
            s.scalars(
                select(Job).where(Job.status == "failed").order_by(Job.finished_at.desc()).limit(8)
            )
        )
        retrying = list(s.scalars(select(Job).where(Job.status == "queued", Job.attempts > 0)))
        fetched_today = (
            s.scalar(
                select(func.count())
                .select_from(SourceItem)
                .where(SourceItem.fetched_at >= start, SourceItem.origin == "fetched")
            )
            or 0
        )

        articles = (
            s.scalar(
                select(func.count())
                .select_from(SourceItemMeta)
                .where(SourceItemMeta.article_status == "fetched")
            )
            or 0
        )
        packages_today = (
            s.scalar(
                select(func.count())
                .select_from(ContentPackage)
                .where(ContentPackage.created_at >= start)
            )
            or 0
        )
        awaiting_review = (
            s.scalar(select(func.count()).select_from(Draft).where(Draft.status == "in_review"))
            or 0
        )
        awaiting_assets = (
            s.scalar(
                select(func.count())
                .select_from(ContentPackage)
                .where(ContentPackage.status == "awaiting_assets")
            )
            or 0
        )
        calls_today = s.execute(
            select(
                func.count(),
                func.coalesce(func.sum(LLMCall.input_tokens), 0),
                func.coalesce(func.sum(LLMCall.output_tokens), 0),
                func.avg(LLMCall.latency_ms),
            ).where(LLMCall.created_at >= start, LLMCall.provider_kind == "local")
        ).one()
        plan = s.scalar(select(EditorialPlan).where(EditorialPlan.plan_date == today_ist()))
    from lgo.content.pipeline import capacity

    opp = open_opportunity_counts(rt.sf)
    remaining, selected_today, _ = capacity(rt.sf, rt.automation)
    ollama = rt.ollama.status() if rt.ollama else None
    loaded = loaded_models(rt.ollama) if (rt.ollama and ollama and ollama.reachable) else []
    if not auto.automation_enabled:
        state = "paused"
    elif holder or running:
        state = "running"
    elif sch.last_status == "failed":
        state = "failed"
    elif not sch.enabled:
        state = "paused"
    elif sch.last_status == "completed" and sch.last_slot == today_ist():
        state = "completed"
    else:
        state = "scheduled"
    return {
        "sch": sch,
        "state": state,
        "next_run": nxt.strftime("%Y-%m-%d %H:%M IST") if nxt else "—",
        "last_success": format_ist(sch.last_success_at),
        "heartbeat": format_ist(sch.heartbeat_at),
        "heartbeat_ok": heartbeat_ok,
        "days": (sch.days_of_week or "").split(","),
        "all_days": sch_mod.DAYS,
        "automation": auto,
        "running": running,
        "queued": queued,
        "holder": holder,
        "failed": [
            {"j": j, "when": format_ist(j.finished_at), "advice": advice(j.last_error)}
            for j in failed
        ],
        "retrying": [
            {"j": j, "when": format_ist(j.run_after), "advice": advice(j.last_error)}
            for j in retrying
        ],
        "stale": jobs.stale_jobs(rt.sf),
        # Every row says what it counts and over which period (they differ on purpose).
        "counts": [
            (
                "Research items fetched today",
                fetched_today,
                "new items from all sources since midnight IST, duplicates included",
            ),
            (
                "Open opportunities right now",
                opp["open"],
                "ranked items from the last 3 days that are not duplicates and not yet drafted",
            ),
            (
                "Strong opportunities right now",
                opp["strong"],
                f"open opportunities scoring {STRONG_SCORE} or more; the plan counts the same way, but only at the moment it was written",
            ),
            ("Original articles fetched", articles, "all time"),
            (
                "Drafts selected today",
                f"{selected_today} of {rt.automation.daily_draft_target}",
                f"daily target; {remaining} more allowed today",
            ),
            ("Content packages created today", packages_today, "since midnight IST"),
            ("Drafts awaiting your review", awaiting_review, "all days"),
            ("Packages awaiting creative assets", awaiting_assets, "all days"),
        ],
        "ollama": ollama,
        "loaded": loaded,
        "usage": {
            "calls": calls_today[0],
            "tokens_in": calls_today[1],
            "tokens_out": calls_today[2],
            "avg_latency_s": round((calls_today[3] or 0) / 1000, 1),
        },
        "sources": source_health(rt.sf, rt.sources),
        "plan": plan,
        "plan_written": format_ist(plan.created_at) if plan else "",
    }


def register(
    app: FastAPI, rt: Runtime, render: Render, csrf: Callable[[Request], Awaitable[None]]
) -> None:
    automation_path = rt.settings.config_dir / "automation.yaml"

    def back() -> Response:
        return RedirectResponse("/ops", status_code=303)

    @app.get("/ops", response_class=HTMLResponse)
    def ops(request: Request) -> Response:
        return render(request, "ops.html", ops_context(rt))

    @app.post("/ops/schedule", dependencies=[Depends(csrf)])
    async def save_schedule(request: Request) -> Response:
        form = await request.form()
        days = ",".join(str(d) for d in form.getlist("days")) or "mon"
        try:
            sch_mod.update_schedule(
                rt.sf,
                enabled=form.get("enabled") == "on",
                at=str(form.get("at", "07:00")),
                days=days,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return back()

    @app.post("/ops/run-now", dependencies=[Depends(csrf)])
    def run_now() -> Response:
        sch_mod.run_now(rt)
        # Process it in the background (the lock prevents overlap with a scheduled tick).
        threading.Thread(target=sch_mod.tick, args=(rt,), daemon=True).start()
        return back()

    @app.post("/ops/stop-switch", dependencies=[Depends(csrf)])
    def stop_switch(state: Annotated[str, Form(max_length=3)]) -> Response:
        if state not in ("on", "off"):
            raise HTTPException(status_code=422)
        set_automation(automation_path, enabled=(state == "on"))
        return back()

    @app.post("/ops/jobs/{job_id}/retry", dependencies=[Depends(csrf)])
    def retry(job_id: str) -> Response:
        if len(job_id) != 26 or not job_id.isalnum():
            raise HTTPException(status_code=404)
        with rt.sf() as s:
            job = s.get(Job, job_id)
            if job is None or job.status != "failed":
                raise HTTPException(status_code=409, detail="only failed jobs can be retried")
            job.status, job.attempts, job.run_after, job.finished_at = (
                "queued",
                0,
                utcnow().replace(tzinfo=None),
                None,
            )
            s.commit()
        return back()

    @app.post("/ops/plan/regenerate", dependencies=[Depends(csrf)])
    def regenerate_plan() -> Response:
        today = today_ist()
        with rt.sf() as s:
            s.execute(delete(EditorialPlan).where(EditorialPlan.plan_date == today))
            s.commit()
        ensure_daily_plan(rt, today)
        return back()
