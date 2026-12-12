"""Local dashboard (FastAPI + Jinja2 + vendored HTMX). Binds to 127.0.0.1 only."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from lgo.api import operator_routes, ops_routes, status, studio, studio23
from lgo.api.security import (
    CSRF_FIELD,
    BodyLimitMiddleware,
    HostAndHeadersMiddleware,
    csrf_token_for,
    set_csrf_cookie,
    verify_csrf,
)
from lgo.content.pipeline import decide
from lgo.core.time import format_ist
from lgo.db.models import AuditLog
from lgo.ops.scheduler import run_queue
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import ContentPipelinePayload, JobKind
from lgo.orchestrator.pipelines import submit_idea
from lgo.runtime import Runtime
from lgo.schemas.idea import IdeaInput

HERE = Path(__file__).parent


def create_app(rt: Runtime, *, extra_hosts: frozenset[str] = frozenset()) -> FastAPI:
    port = rt.settings.port
    app = FastAPI(title="Lokesh Growth OS", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(HostAndHeadersMiddleware, port=port, extra_hosts=extra_hosts)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    templates = Jinja2Templates(directory=HERE / "templates")  # autoescape on for .html
    assert templates.env.autoescape

    async def csrf(request: Request) -> None:
        extra = frozenset(f"http://{h}" for h in extra_hosts)
        await verify_csrf(request, port, extra_origins=extra)

    def render(request: Request, name: str, context: dict, status_code: int = 200) -> Response:
        token = csrf_token_for(request)
        context = {**context, "csrf_token": token, "csrf_field": CSRF_FIELD}
        response = templates.TemplateResponse(request, name, context, status_code=status_code)
        set_csrf_cookie(response, token)
        return response

    def dashboard_context(request: Request, error: str | None = None) -> dict:
        ollama_status = rt.ollama.status() if rt.ollama else None
        return {
            "ollama": ollama_status,
            "providers": status.provider_rows(rt),
            "checks": status.security_checks(rt),
            "job_counts": jobs.counts(rt.sf),
            "jobs": status.recent_jobs(rt),
            "runs": status.recent_runs(rt),
            "calls": status.recent_calls(rt),
            "usage": rt.ledger.summary(),
            "spend": rt.ledger.cloud_spend(),
            "budget": rt.providers.budget,
            "drafts": status.recent_drafts(rt),
            "routes": rt.providers.routes,
            "content": status.content_status(rt),
            "overview": studio23.overview(rt),
            "error": error,
        }

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> Response:
        return render(request, "index.html", dashboard_context(request))

    @app.get("/partials/activity", response_class=HTMLResponse)
    def activity(request: Request) -> Response:
        return render(request, "_activity.html", dashboard_context(request))

    @app.post("/ideas", dependencies=[Depends(csrf)])
    def create_idea(
        request: Request,
        text: Annotated[str, Form(max_length=2000)],
        route: Annotated[str, Form(max_length=20)] = "demo",
    ) -> Response:
        try:
            idea = IdeaInput(text=text, route=route)  # type: ignore[arg-type]
        except ValidationError as exc:
            msg = "; ".join(e["msg"] for e in exc.errors())
            return render(request, "index.html", dashboard_context(request, error=msg), 422)
        submit_idea(rt.sf, idea)
        return RedirectResponse("/", status_code=303)

    @app.post("/worker/run-once", dependencies=[Depends(csrf)])
    async def run_once(request: Request) -> Response:
        state, results = await run_in_threadpool(run_queue, rt, 1)
        result = results[0] if results else None
        with rt.sf() as s:
            s.add(
                AuditLog(
                    actor="human",
                    action="worker.run_once",
                    target=result.job_id if result else None,
                    detail={
                        "status": result.status if result else ("idle" if state == "ran" else state)
                    },
                )
            )
            s.commit()
        if state != "ran":
            msg = (
                "Automation is stopped: turn it back on in Operations first."
                if state == "paused"
                else "Another run is in progress; nothing was started."
            )
            page = dashboard_context(request, error=msg)
            return render(request, "index.html", page, 409)
        return RedirectResponse("/", status_code=303)

    @app.post("/jobs/{job_id}/cancel", dependencies=[Depends(csrf)])
    def cancel_job(job_id: str) -> Response:
        if len(job_id) != 26 or not job_id.isalnum():
            raise HTTPException(status_code=404)
        jobs.cancel(rt.sf, job_id)
        return RedirectResponse("/", status_code=303)

    @app.post("/content/run", dependencies=[Depends(csrf)])
    def queue_content_run() -> Response:
        jobs.enqueue(rt.sf, JobKind.CONTENT_PIPELINE, ContentPipelinePayload(), max_attempts=2)
        with rt.sf() as s:
            s.add(AuditLog(actor="human", action="content.queued", target=None, detail={}))
            s.commit()
        return RedirectResponse("/", status_code=303)

    @app.get("/review", response_class=HTMLResponse)
    def review(request: Request) -> Response:
        return render(
            request,
            "review.html",
            {
                "items": status.review_items(rt),
                "decided": status.decided_items(rt),
                "content": status.content_status(rt),
            },
        )

    @app.post("/drafts/{draft_id}/decision", dependencies=[Depends(csrf)])
    def decide_draft(
        draft_id: str,
        decision: Annotated[str, Form(max_length=10)],
        reason: Annotated[str, Form(max_length=500)] = "",
        edited_text: Annotated[str, Form(max_length=600)] = "",
    ) -> Response:
        if len(draft_id) != 26 or not draft_id.isalnum():
            raise HTTPException(status_code=404)
        try:
            decide(rt.sf, draft_id, decision, reason.strip() or None, edited_text.strip() or None)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return RedirectResponse("/review", status_code=303)

    studio.register(app, rt, render, csrf)
    studio23.register(app, rt, render, csrf)
    ops_routes.register(app, rt, render, csrf)
    operator_routes.register(app, rt, render, csrf)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    templates.env.filters["ist"] = format_ist
    return app
