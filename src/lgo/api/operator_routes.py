"""The operator page: what runs on its own, what it decided and why, and how to stop it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select

from lgo.content.pipeline import _today_start_utc
from lgo.core.time import format_ist, utcnow
from lgo.db.models import (
    AuditLog,
    AutopilotDecision,
    ContentTest,
    Draft,
    DraftVersion,
    Job,
    PublishItem,
)
from lgo.operator import editorial, ingest, publishing, supervisor
from lgo.operator.alerts import open_alerts, resolve_alert
from lgo.operator.config import set_operator_enabled
from lgo.ops import scheduler as sch
from lgo.research.sources import automation_on
from lgo.runtime import Runtime

Render = Callable[..., Response]


def context(rt: Runtime) -> dict[str, Any]:
    cfg, problem = supervisor.config_of(rt)
    now = utcnow()
    today = _today_start_utc()
    holder = sch.lock_holder(rt.sf, name=supervisor.LOCK)
    with rt.sf() as s:

        def count(q: Any) -> int:
            return s.scalar(q) or 0

        made = count(
            select(func.count())
            .select_from(Draft)
            .where(Draft.writer == "content_pipeline", Draft.created_at >= today)
        )
        decided = dict(
            s.execute(
                select(AutopilotDecision.decision, func.count())
                .where(AutopilotDecision.created_at >= today)
                .group_by(AutopilotDecision.decision)
            ).all()
        )
        accepted = editorial.accepted_today(s)
        decisions = []
        for a in s.scalars(
            select(AutopilotDecision).order_by(AutopilotDecision.created_at.desc()).limit(30)
        ):
            text = s.scalar(
                select(DraftVersion.text)
                .where(DraftVersion.draft_id == a.draft_id)
                .order_by(DraftVersion.seq.desc())
            )
            decisions.append({"a": a, "text": text, "when": format_ist(a.created_at)})
        queue = [
            {"i": i, "when": format_ist(i.scheduled_at)}
            for i in s.scalars(
                select(PublishItem).order_by(PublishItem.scheduled_at.desc()).limit(40)
            )
        ]
        tests = list(s.scalars(select(ContentTest).order_by(ContentTest.created_at.desc())))
        recent = [
            {"j": j, "when": format_ist(j.finished_at or j.run_after)}
            for j in s.scalars(
                select(Job)
                .where(Job.idempotency_key.like("op:%"))
                .order_by(Job.created_at.desc())
                .limit(15)
            )
        ]
        published = count(
            select(func.count()).select_from(PublishItem).where(PublishItem.status == "published")
        )
        log = [
            {"e": e, "when": format_ist(e.created_at)}
            for e in s.scalars(
                select(AuditLog)
                .where(AuditLog.action.like("publish.%") | AuditLog.action.like("supervisor.%"))
                .order_by(AuditLog.created_at.desc())
                .limit(15)
            )
        ]
    return {
        "cfg": cfg,
        "problem": problem,
        "automation": automation_on(rt.settings.config_dir / "automation.yaml"),
        "alive": holder is not None,
        "since": format_ist(holder.acquired_at) if holder else "—",
        "why_not": supervisor.produce_reason(rt, cfg, now),
        "made": made,
        "decided": decided,
        "accepted": accepted,
        "published": published,
        "minutes": round(supervisor.model_minutes_today(rt), 1),
        "decisions": decisions,
        "queue": queue,
        "tests": tests,
        "recent": recent,
        "log": log,
        "alerts": open_alerts(rt.sf),
        "goal": ingest.goal_progress(rt, cfg),
        "folder": str(supervisor.operator_dir(rt)),
    }


def register(
    app: FastAPI, rt: Runtime, render: Render, csrf: Callable[[Request], Awaitable[None]]
) -> None:
    def back() -> Response:
        return RedirectResponse("/operator", status_code=303)

    @app.get("/operator", response_class=HTMLResponse)
    def operator(request: Request) -> Response:
        return render(request, "operator.html", context(rt))

    @app.post("/operator/enabled", dependencies=[Depends(csrf)])
    def enabled(state: Annotated[str, Form(max_length=3)]) -> Response:
        if state not in ("on", "off"):
            raise HTTPException(status_code=422)
        try:
            set_operator_enabled(rt.settings.config_dir / "operator.yaml", state == "on")
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        with rt.sf() as s:
            s.add(AuditLog(actor="human", action=f"operator.{state}", target=None, detail={}))
            s.commit()
        return back()

    @app.post("/operator/queue/{item_id}/cancel", dependencies=[Depends(csrf)])
    def cancel(item_id: str) -> Response:
        try:
            publishing.cancel(rt, item_id)
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return back()

    @app.post("/operator/alerts/{key}/resolve", dependencies=[Depends(csrf)])
    def resolve(key: str) -> Response:
        resolve_alert(rt.sf, key)
        return back()
