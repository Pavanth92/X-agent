"""Dashboard pages for niches, experiments, manual performance entry and results."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from datetime import date

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import select

from lgo.core.time import format_ist
from lgo.db.models import (
    Draft,
    DraftVersion,
    Experiment,
    ExperimentNiche,
    Niche,
    Publication,
)
from lgo.experiments import metrics as m
from lgo.experiments import niches as nz
from lgo.experiments.results import Filters, compute
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import ContentPipelinePayload, JobKind
from lgo.runtime import Runtime
from lgo.studio import lifecycle as lc

Render = Callable[..., Response]
OWN_HANDLE = os.getenv("LGO_X_HANDLE", "your_handle").lstrip("@").lower()
NICHE_FIELDS = (
    "name",
    "description",
    "audience",
    "core_topics",
    "keywords",
    "tone",
    "formats",
    "excluded_topics",
    "source_keys",
    "instructions",
)
METRIC_FIELDS = (
    "impressions",
    "likes",
    "replies",
    "reposts",
    "bookmarks",
    "profile_visits",
    "follows",
    "link_clicks",
    "conversions",
)


def _metrics_from_form(form) -> m.MetricsInput:
    data = {f: str(form.get(f, "")) for f in METRIC_FIELDS}
    rupees = str(form.get("revenue_inr", "")).strip().replace(",", "")
    if rupees:
        try:
            data["revenue_minor"] = str(round(float(rupees) * 100))
        except ValueError:
            data["revenue_minor"] = "not a number"
    return m.MetricsInput.model_validate(data)


def _check_id(value: str) -> str:
    if len(value) != 26 or not value.isalnum():
        raise HTTPException(status_code=404)
    return value


def _errors(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())


def _fmt_rate(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.2f}%"


def register(
    app: FastAPI, rt: Runtime, render: Render, csrf: Callable[[Request], Awaitable[None]]
) -> None:
    known_sources = {s.key for s in rt.sources.sources}

    # --- niches ---------------------------------------------------------------

    def niche_page(
        request: Request, error: str | None = None, form: dict | None = None, code: int = 200
    ) -> Response:
        return render(
            request,
            "niches.html",
            {
                "niches": nz.list_niches(rt.sf),
                "sources": rt.sources.sources,
                "formats": nz.FORMATS,
                "error": error,
                "form": form or {},
            },
            code,
        )

    @app.get("/niches", response_class=HTMLResponse)
    def niches(request: Request) -> Response:
        return niche_page(request)

    @app.post("/niches", dependencies=[Depends(csrf)])
    async def create_niche(request: Request) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if k in NICHE_FIELDS}
        try:
            nz.create_niche(rt.sf, nz.NicheInput.model_validate(form), known_sources=known_sources)
        except ValidationError as exc:
            return niche_page(request, _errors(exc), form, 422)
        except ValueError as exc:
            return niche_page(request, str(exc), form, 422)
        return RedirectResponse("/niches", status_code=303)

    @app.get("/niches/{niche_id}", response_class=HTMLResponse)
    def edit_niche(request: Request, niche_id: str) -> Response:
        with rt.sf() as s:
            niche = s.get(Niche, _check_id(niche_id))
        if niche is None:
            raise HTTPException(status_code=404)
        return render(
            request,
            "niche_edit.html",
            {"n": niche, "sources": rt.sources.sources, "formats": nz.FORMATS, "error": None},
        )

    @app.post("/niches/{niche_id}", dependencies=[Depends(csrf)])
    async def update_niche(request: Request, niche_id: str) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if k in NICHE_FIELDS}
        try:
            nz.update_niche(
                rt.sf,
                _check_id(niche_id),
                nz.NicheInput.model_validate(form),
                known_sources=known_sources,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        except (ValidationError, ValueError) as exc:
            with rt.sf() as s:
                niche = s.get(Niche, niche_id)
            msg = _errors(exc) if isinstance(exc, ValidationError) else str(exc)
            return render(
                request,
                "niche_edit.html",
                {"n": niche, "sources": rt.sources.sources, "formats": nz.FORMATS, "error": msg},
                422,
            )
        return RedirectResponse("/niches", status_code=303)

    @app.post("/niches/{niche_id}/status/{action}", dependencies=[Depends(csrf)])
    def niche_status(niche_id: str, action: str) -> Response:
        try:
            nz.set_niche_status(rt.sf, _check_id(niche_id), action)
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return RedirectResponse("/niches", status_code=303)

    @app.post("/niches/{niche_id}/run", dependencies=[Depends(csrf)])
    def niche_run(niche_id: str) -> Response:
        with rt.sf() as s:
            niche = s.get(Niche, _check_id(niche_id))
        if niche is None or niche.status != "active":
            raise HTTPException(status_code=409, detail="only active niches can run")
        jobs.enqueue(
            rt.sf,
            JobKind.CONTENT_PIPELINE,
            ContentPipelinePayload(niche_id=niche_id),
            max_attempts=2,
        )
        return RedirectResponse("/", status_code=303)

    # --- experiments ------------------------------------------------------------

    def experiments_page(request: Request, error: str | None = None, code: int = 200) -> Response:
        rows = []
        with rt.sf() as s:
            names = {n.id: n.name for n in s.scalars(select(Niche))}
            for exp in s.scalars(select(Experiment).order_by(Experiment.created_at.desc())):
                ids = list(
                    s.scalars(
                        select(ExperimentNiche.niche_id).where(
                            ExperimentNiche.experiment_id == exp.id
                        )
                    )
                )
                rows.append(
                    {
                        "e": exp,
                        "niches": [names.get(i, i) for i in ids],
                        "running": nz.experiment_is_running(exp),
                    }
                )
        return render(
            request,
            "experiments.html",
            {
                "experiments": rows,
                "niches": nz.list_niches(rt.sf, include_archived=False),
                "today": nz.today_ist(),
                "error": error,
            },
            code,
        )

    @app.get("/experiments", response_class=HTMLResponse)
    def experiments(request: Request) -> Response:
        return experiments_page(request)

    @app.post("/experiments", dependencies=[Depends(csrf)])
    async def create_experiment(request: Request) -> Response:
        form = await request.form()
        data = {
            "name": str(form.get("name", "")),
            "niche_ids": [str(v) for v in form.getlist("niche_ids")],
            "drafts_per_niche": str(form.get("drafts_per_niche", "")),
            "start_date": str(form.get("start_date", "")),
            "end_date": str(form.get("end_date", "")),
            "notes": str(form.get("notes", "")),
        }
        try:
            nz.create_experiment(rt.sf, nz.ExperimentInput.model_validate(data))
        except ValidationError as exc:
            return experiments_page(request, _errors(exc), 422)
        except ValueError as exc:
            return experiments_page(request, str(exc), 422)
        return RedirectResponse("/experiments", status_code=303)

    @app.post("/experiments/{exp_id}/status/{action}", dependencies=[Depends(csrf)])
    def experiment_status(exp_id: str, action: str) -> Response:
        try:
            nz.set_experiment_status(rt.sf, _check_id(exp_id), action)
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return RedirectResponse("/experiments", status_code=303)

    @app.post("/experiments/{exp_id}/run", dependencies=[Depends(csrf)])
    def experiment_run(exp_id: str) -> Response:
        with rt.sf() as s:
            exp = s.get(Experiment, _check_id(exp_id))
        if exp is None:
            raise HTTPException(status_code=404)
        if not nz.experiment_is_running(exp):
            raise HTTPException(
                status_code=409, detail="experiment is not active or outside its dates"
            )
        jobs.enqueue(
            rt.sf,
            JobKind.CONTENT_PIPELINE,
            ContentPipelinePayload(experiment_id=exp_id),
            max_attempts=2,
        )
        return RedirectResponse("/", status_code=303)

    # --- manual performance entry -----------------------------------------------

    def performance_page(request: Request, error: str | None = None, code: int = 200) -> Response:
        approved, published = [], []
        with rt.sf() as s:
            names = {n.id: n.name for n in s.scalars(select(Niche))}
            for d in s.scalars(
                select(Draft).where(Draft.status == "approved").order_by(Draft.created_at.desc())
            ):
                text = s.scalar(
                    select(DraftVersion.text).where(
                        DraftVersion.draft_id == d.id, DraftVersion.seq == 1
                    )
                )
                approved.append(
                    {"id": d.id, "text": text, "niche": names.get(d.niche_id or "", "General")}
                )
            for pub in s.scalars(select(Publication).order_by(Publication.posted_at.desc())):
                d = s.get(Draft, pub.draft_id) if pub.draft_id else None
                latest = m.latest_metrics(s, pub.id)
                r = m.rates(latest) if latest else None
                published.append(
                    {
                        "id": pub.id,
                        "text": pub.final_text,
                        "ref": pub.post_url,
                        "when": format_ist(pub.posted_at),
                        "niche": names.get((d.niche_id if d else None) or "", "General"),
                        "metrics": {f: getattr(latest, f) for f in METRIC_FIELDS} if latest else {},
                        "captured": format_ist(latest.captured_at) if latest else "—",
                        "rates": {
                            "engagement": _fmt_rate(r.engagement_rate if r else None),
                            "reply": _fmt_rate(r.reply_rate if r else None),
                            "repost": _fmt_rate(r.repost_rate if r else None),
                            "bookmark": _fmt_rate(r.bookmark_rate if r else None),
                            "profile visit": _fmt_rate(r.profile_visit_rate if r else None),
                            "follows / 1k": "—"
                            if not r or r.follows_per_1k is None
                            else f"{r.follows_per_1k:.2f}",
                        },
                    }
                )
        return render(
            request,
            "performance.html",
            {"approved": approved, "published": published, "fields": METRIC_FIELDS, "error": error},
            code,
        )

    @app.get("/performance", response_class=HTMLResponse)
    def performance(request: Request) -> Response:
        return performance_page(request)

    @app.post("/performance/{draft_id}/publish", dependencies=[Depends(csrf)])
    async def record_publication(request: Request, draft_id: str) -> Response:
        form = await request.form()
        try:
            pub = m.PublicationInput(
                post_ref=str(form.get("post_ref", "")),
                published_at_ist=str(form.get("published_at", "")),  # type: ignore[arg-type]
                final_text=str(form.get("final_text", "")).strip() or None,
            )
            metrics = _metrics_from_form(form)
            lc.record_for_draft(rt.sf, _check_id(draft_id), pub, metrics, handle=OWN_HANDLE)
        except ValidationError as exc:
            return performance_page(request, _errors(exc), 422)
        except (ValueError, LookupError) as exc:
            return performance_page(request, str(exc), 422)
        return RedirectResponse("/performance", status_code=303)

    @app.post("/performance/publication/{pub_id}/metrics", dependencies=[Depends(csrf)])
    async def add_metrics(request: Request, pub_id: str) -> Response:
        form = await request.form()
        try:
            metrics = _metrics_from_form(form)
            m.add_snapshot(rt.sf, _check_id(pub_id), metrics)
        except ValidationError as exc:
            return performance_page(request, _errors(exc), 422)
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        return RedirectResponse("/performance", status_code=303)

    # --- results ----------------------------------------------------------------

    @app.get("/results", response_class=HTMLResponse)
    def results(
        request: Request,
        date_from: str = "",
        date_to: str = "",
        niche_id: str = "",
        content_format: str = "",
        experiment_id: str = "",
    ) -> Response:
        def parse(d: str) -> date | None:
            try:
                return date.fromisoformat(d) if d else None
            except ValueError:
                return None

        f = Filters(
            date_from=parse(date_from),
            date_to=parse(date_to),
            niche_id=niche_id if len(niche_id) == 26 else None,
            content_format=content_format if content_format in nz.FORMATS else None,
            experiment_id=experiment_id if len(experiment_id) == 26 else None,
        )
        with rt.sf() as s:
            exps = list(s.scalars(select(Experiment).order_by(Experiment.created_at.desc())))
        return render(
            request,
            "results.html",
            {
                "rows": compute(rt.sf, f),
                "f": f,
                "niches": nz.list_niches(rt.sf),
                "experiments": exps,
                "formats": nz.FORMATS,
                "fmt_rate": _fmt_rate,
                "preliminary_n": m.PRELIMINARY_N,
            },
        )
