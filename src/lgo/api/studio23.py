"""Dashboard areas added in Phase 2.3: overview data, research desk, idea backlog, content
studio, creative studio, editorial calendar, analytics, optimisation history, monetisation
and settings."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import func, select

from lgo.api import status
from lgo.core.time import ensure_utc, format_ist, utcnow
from lgo.creative.production import VIDEO_KINDS, allowed_slots, image_prompt
from lgo.creative.quality import CHECKLIST as CHECKLIST_ITEMS
from lgo.creative.quality import ReviewInput
from lgo.db.models import (
    CONTENT_FORMATS,
    MONETISATION_KINDS,
    Claim,
    ClaimCheck,
    ContentPackage,
    CreativeAsset,
    CreativeBrief,
    DraftVersion,
    Experiment,
    MonetisationOpportunity,
    Niche,
    Publication,
    Source,
    SourceItem,
    StrategyEvaluation,
    StrategyRecommendation,
    StrategyVersion,
    Topic,
    TopicItem,
)
from lgo.experiments import metrics as m
from lgo.experiments.niches import experiment_is_running
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import ContentPipelinePayload, JobKind, OptimisePayload
from lgo.research.enrich import item_evidence
from lgo.research.evidence import LABELS
from lgo.research.sources import source_health
from lgo.runtime import Runtime
from lgo.strategy import analytics as an
from lgo.strategy import engine
from lgo.strategy import performance as perf
from lgo.strategy.evaluation import refresh as refresh_evaluations
from lgo.strategy.feedback import collect
from lgo.strategy.policy import AUTOMATIC, GUIDANCE_LIBRARY, NEVER, REQUIRES_APPROVAL
from lgo.studio import lifecycle as lc
from lgo.studio import monetisation as mon

Render = Callable[..., Response]
OWN_HANDLE = os.getenv("LGO_X_HANDLE", "your_handle").lstrip("@").lower()
IN_PROGRESS = ("planned", "in_review", "approved", "awaiting_assets")
CHECKLIST = (
    "Read the post once more on your phone.",
    "Open every source link and confirm it still says what the post says.",
    "Attach the media file(s) listed below, with their alt text.",
    "If a monetisation disclosure is shown, include it in the post.",
    "Post from X's own app or website (this tool never posts).",
    "Paste the post link back here and press 'Mark published'.",
)


def _id(v: str) -> str:
    if len(v) != 26 or not v.isalnum():
        raise HTTPException(status_code=404)
    return v


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


def _niche_names(rt: Runtime) -> dict[str, str]:
    with rt.sf() as s:
        return {n.id: n.name for n in s.scalars(select(Niche))}


def overview(rt: Runtime) -> dict[str, Any]:
    with rt.sf() as s:
        exps = [
            e
            for e in s.scalars(select(Experiment).where(Experiment.status == "active"))
            if experiment_is_running(e)
        ]
        counts = dict(
            s.execute(
                select(ContentPackage.status, func.count()).group_by(ContentPackage.status)
            ).all()
        )
        new_topics = (
            s.scalar(select(func.count()).select_from(Topic).where(Topic.status == "new")) or 0
        )
        week = (utcnow() - timedelta(days=7)).replace(tzinfo=None)
        new_items = (
            s.scalar(
                select(func.count())
                .select_from(SourceItem)
                .where(SourceItem.fetched_at >= week, SourceItem.origin == "fetched")
            )
            or 0
        )
        recent = []
        for pub in s.scalars(select(Publication).order_by(Publication.posted_at.desc()).limit(5)):
            lm = m.latest_metrics(s, pub.id)
            recent.append(
                {
                    "text": pub.final_text[:120],
                    "when": format_ist(pub.posted_at),
                    "impressions": lm.impressions if lm else None,
                    "engagement": _pct(m.rates(lm).engagement_rate) if lm else "—",
                }
            )
        active = s.scalar(select(StrategyVersion).where(StrategyVersion.status == "active"))
    return {
        "experiments": [e.name for e in exps],
        "new_items_7d": new_items,
        "new_topics": new_topics,
        "in_progress": sum(counts.get(k, 0) for k in IN_PROGRESS),
        "ready": counts.get("ready", 0),
        "saved": counts.get("saved_for_later", 0),
        "recent": recent,
        "strategy": active,
    }


def register(
    app: FastAPI, rt: Runtime, render: Render, csrf: Callable[[Request], Awaitable[None]]
) -> None:
    assets_dir = rt.settings.data_dir / "assets"
    categories = rt.sources.categories_by_url()

    def redirect(url: str) -> Response:
        return RedirectResponse(url, status_code=303)

    # --- research desk + backlog --------------------------------------------------

    @app.get("/research", response_class=HTMLResponse)
    def research(request: Request) -> Response:
        names = _niche_names(rt)
        now = utcnow().replace(tzinfo=None)
        rows = []
        with rt.sf() as s:
            srcs = {x.id: x for x in s.scalars(select(Source))}
            items = s.scalars(
                select(SourceItem)
                .where(SourceItem.origin == "fetched")
                .order_by(SourceItem.fetched_at.desc())
                .limit(60)
            )
            for it in items:
                src = srcs.get(it.source_id)
                picked = list(
                    s.execute(
                        select(Topic.niche_id, Topic.status)
                        .join(TopicItem, TopicItem.topic_id == Topic.id)
                        .where(TopicItem.source_item_id == it.id)
                    ).all()
                )
                level = item_evidence(s, it)
                confidence = LABELS[level]
                age = now - (it.published_at or it.fetched_at)
                rows.append(
                    {
                        "title": it.text.split("\n", 1)[0][:160],
                        "url": it.url,
                        "publisher": src.name if src else "?",
                        "category": categories.get(src.url or "", "?") if src else "?",
                        "published": format_ist(it.published_at),
                        "retrieved": format_ist(it.fetched_at),
                        "timeliness": "fresh (<48h)"
                        if age <= timedelta(hours=48)
                        else ("recent (<7d)" if age <= timedelta(days=7) else "older"),
                        "confidence": confidence,
                        "niches": [f"{names.get(n or '', 'General')} ({st})" for n, st in picked],
                    }
                )
        return render(
            request,
            "research.html",
            {"rows": rows, "sources": source_health(rt.sf, rt.sources)},
        )

    @app.get("/backlog", response_class=HTMLResponse)
    def backlog(request: Request) -> Response:
        names = _niche_names(rt)
        with rt.sf() as s:
            saved = list(
                s.scalars(
                    select(ContentPackage)
                    .where(ContentPackage.status == "saved_for_later")
                    .order_by(ContentPackage.created_at.desc())
                )
            )
            pending = list(
                s.scalars(
                    select(Topic).where(Topic.status == "new").order_by(Topic.created_at.desc())
                )
            )
        return render(request, "backlog.html", {"saved": saved, "pending": pending, "names": names})

    @app.post("/backlog/{pkg_id}/{action}", dependencies=[Depends(csrf)])
    def backlog_action(pkg_id: str, action: str) -> Response:
        try:
            if action == "requeue":
                lc.redraft_saved(rt.sf, _id(pkg_id))
            elif action == "discard":
                lc.discard_saved(rt.sf, _id(pkg_id))
            else:
                raise HTTPException(status_code=404)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect("/backlog")

    # --- content studio ------------------------------------------------------------

    def package_view(s, pkg: ContentPackage, names: dict[str, str]) -> dict[str, Any]:
        text = None
        if pkg.primary_draft_id:
            text = s.scalar(
                select(DraftVersion.text)
                .where(DraftVersion.draft_id == pkg.primary_draft_id)
                .order_by(DraftVersion.seq.desc())
            )
        briefs = list(s.scalars(select(CreativeBrief).where(CreativeBrief.package_id == pkg.id)))
        assets = list(
            s.scalars(
                select(CreativeAsset)
                .where(CreativeAsset.package_id == pkg.id, CreativeAsset.status == "approved")
                .order_by(CreativeAsset.slot)
            )
        )
        pub = s.scalar(select(Publication).where(Publication.package_id == pkg.id))
        lm = m.latest_metrics(s, pub.id) if pub else None
        return {
            "p": pkg,
            "niche": names.get(pkg.niche_id or "", "General"),
            "text": text,
            "thread": [t["text"] for t in (pkg.thread or [])],
            "briefs": briefs,
            "assets": assets,
            "missing": lc.missing_visuals(s, pkg.id),
            "disclosure": mon.disclosure_for(s, pkg),
            "pub": pub,
            "metrics": {
                k: getattr(lm, k)
                for k in (
                    "impressions",
                    "likes",
                    "replies",
                    "reposts",
                    "bookmarks",
                    "profile_visits",
                    "follows",
                    "link_clicks",
                    "conversions",
                    "revenue_minor",
                )
            }
            if lm
            else None,
            "suggested": format_ist(pkg.suggested_time) if pkg.suggested_time else None,
        }

    def brief_view(s, b: CreativeBrief) -> dict[str, Any]:
        spec = b.spec or {}
        assets = list(
            s.scalars(
                select(CreativeAsset)
                .where(CreativeAsset.brief_id == b.id)
                .order_by(CreativeAsset.version.desc())
            )
        )
        slots = []
        for slot in allowed_slots(b.kind, spec):
            video = b.kind in VIDEO_KINDS and slot == 0
            if b.kind == "carousel":
                name = f"Slide {slot}"
            elif b.kind in VIDEO_KINDS:
                name = "Finished video (MP4, up to 50 MB)" if video else "Thumbnail (optional)"
            else:
                name = "Visual"
            slots.append(
                {
                    "slot": slot,
                    "name": name,
                    "video": video,
                    "prompt": None
                    if video
                    else image_prompt(b.kind, spec, rt.creative.design, slot),
                    "assets": [a for a in assets if a.slot == slot],
                }
            )
        return {"b": b, "slots": slots}

    brief_context = {
        "providers": rt.creative.available(),
        "checklist_items": CHECKLIST_ITEMS,
        "evidence_labels": LABELS,
    }

    def safe_back(back: str) -> str:
        """Only our own two pages; anything else goes to the Creative Studio."""
        if back.startswith("/studio/") and len(back) == 34 and back[8:].isalnum():
            return back
        return "/creative"

    @app.get("/studio", response_class=HTMLResponse)
    def studio(request: Request, status_filter: str = "") -> Response:
        names = _niche_names(rt)
        with rt.sf() as s:
            q = select(ContentPackage).order_by(ContentPackage.created_at.desc()).limit(100)
            if status_filter:
                q = q.where(ContentPackage.status == status_filter)
            pkgs = [package_view(s, p, names) for p in s.scalars(q)]
        return render(request, "studio.html", {"pkgs": pkgs, "status_filter": status_filter})

    @app.get("/studio/{pkg_id}", response_class=HTMLResponse)
    def package_detail(request: Request, pkg_id: str) -> Response:
        names = _niche_names(rt)
        with rt.sf() as s:
            pkg = s.get(ContentPackage, _id(pkg_id))
            if pkg is None:
                raise HTTPException(status_code=404)
            view = package_view(s, pkg, names)
            item = s.scalar(
                select(SourceItem)
                .join(TopicItem, TopicItem.source_item_id == SourceItem.id)
                .where(TopicItem.topic_id == pkg.topic_id)
            )
            view["source"] = item
            opps = list(
                s.scalars(
                    select(MonetisationOpportunity).where(
                        MonetisationOpportunity.status != "closed"
                    )
                )
            )
            briefs = [
                brief_view(s, b)
                for b in s.scalars(
                    select(CreativeBrief)
                    .where(CreativeBrief.package_id == pkg.id)
                    .order_by(CreativeBrief.created_at)
                )
            ]
            missing = lc.missing_visuals(s, pkg.id)
            claims = []
            if pkg.primary_draft_id:
                version = s.scalar(
                    select(DraftVersion)
                    .where(DraftVersion.draft_id == pkg.primary_draft_id)
                    .order_by(DraftVersion.seq.desc())
                )
                if version is not None:
                    claims = [
                        {"text": c.text, "verdict": k.verdict if k else "unchecked"}
                        for c, k in s.execute(
                            select(Claim, ClaimCheck)
                            .outerjoin(ClaimCheck, ClaimCheck.claim_id == Claim.id)
                            .where(Claim.version_id == version.id)
                        ).all()
                    ]
        return render(
            request,
            "package.html",
            {
                "v": view,
                "opps": opps,
                "briefs": briefs,
                "missing": missing,
                "claims": claims,
                **brief_context,
            },
        )

    @app.post("/studio/{pkg_id}/monetisation", dependencies=[Depends(csrf)])
    def package_monetisation(
        pkg_id: str, opp_id: Annotated[str, Form(max_length=26)] = ""
    ) -> Response:
        try:
            mon.link_package(rt.sf, _id(pkg_id), opp_id or None)
        except (LookupError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect(f"/studio/{pkg_id}")

    @app.post("/studio/{pkg_id}/publish", dependencies=[Depends(csrf)])
    async def package_publish(request: Request, pkg_id: str) -> Response:
        form = await request.form()
        try:
            pub = m.PublicationInput.model_validate(
                {
                    "post_ref": str(form.get("post_ref", "")),
                    "published_at_ist": str(form.get("published_at", "")),
                }
            )
            metrics = m.MetricsInput.model_validate(
                {
                    f: str(form.get(f, ""))
                    for f in (
                        "impressions",
                        "likes",
                        "replies",
                        "reposts",
                        "bookmarks",
                        "profile_visits",
                        "follows",
                    )
                }
            )
            lc.mark_published(rt.sf, _id(pkg_id), pub, metrics, handle=OWN_HANDLE)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail="; ".join(e["msg"] for e in exc.errors())
            ) from exc
        except (ValueError, LookupError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect("/calendar")

    # --- creative studio --------------------------------------------------------------

    @app.get("/creative", response_class=HTMLResponse)
    def creative(request: Request) -> Response:
        names = _niche_names(rt)
        rows = []
        with rt.sf() as s:
            for b in s.scalars(
                select(CreativeBrief).order_by(CreativeBrief.created_at.desc()).limit(50)
            ):
                pkg = s.get(ContentPackage, b.package_id)
                rows.append(
                    {
                        **brief_view(s, b),
                        "pkg": pkg,
                        "niche": names.get(pkg.niche_id or "", "General") if pkg else "",
                    }
                )
        return render(request, "creative.html", {"rows": rows, **brief_context})

    @app.post("/creative/{brief_id}/handoff", dependencies=[Depends(csrf)])
    def brief_handoff(brief_id: str, back: Annotated[str, Form(max_length=40)] = "") -> Response:
        try:
            lc.mark_brief_handed_off(rt.sf, _id(brief_id))
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        return redirect(safe_back(back))

    @app.post("/creative/{brief_id}/discard", dependencies=[Depends(csrf)])
    def brief_discard(brief_id: str, back: Annotated[str, Form(max_length=40)] = "") -> Response:
        try:
            lc.discard_brief(rt.sf, _id(brief_id))
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect(safe_back(back))

    @app.post("/creative/assets/{asset_id}/review", dependencies=[Depends(csrf)])
    async def asset_review(request: Request, asset_id: str) -> Response:
        form = await request.form()
        decision = str(form.get("decision", ""))
        if decision not in ("approve", "reject"):
            raise HTTPException(status_code=422, detail="choose approve or reject")
        answers = {k: str(form.get(f"q_{k}", ""))[:3] for k, _, _ in CHECKLIST_ITEMS}
        rv = ReviewInput(
            answers=answers,
            visible_text=str(form.get("visible_text", ""))[:1000],
            no_text=form.get("no_text") == "on",
            notes=str(form.get("notes", ""))[:500],
        )
        try:
            out = lc.review_asset(rt.sf, _id(asset_id), rv, approve=decision == "approve")
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if decision == "approve" and not out.approved:
            raise HTTPException(status_code=422, detail="Not approved. " + "; ".join(out.problems))
        return redirect(safe_back(str(form.get("back", ""))))

    @app.post("/creative/assets/{asset_id}/withdraw", dependencies=[Depends(csrf)])
    def asset_withdraw(asset_id: str, back: Annotated[str, Form(max_length=40)] = "") -> Response:
        try:
            lc.withdraw_asset(rt.sf, _id(asset_id))
        except LookupError as exc:
            raise HTTPException(status_code=404) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect(safe_back(back))

    @app.post("/creative/{brief_id}/upload", dependencies=[Depends(csrf)])
    async def brief_upload(
        brief_id: str,
        file: Annotated[UploadFile, File()],
        provider: Annotated[str, Form(max_length=40)] = "manual",
        settings: Annotated[str, Form(max_length=1000)] = "",
        alt_text: Annotated[str, Form(max_length=400)] = "",
        tool: Annotated[str, Form(max_length=80)] = "",
        slot: Annotated[int, Form(ge=0, le=10)] = 0,
        back: Annotated[str, Form(max_length=40)] = "",
    ) -> Response:
        data = await file.read(lc.MAX_VIDEO_BYTES + 1)
        with rt.sf() as s:
            brief = s.get(CreativeBrief, _id(brief_id))
            if brief is None:
                raise HTTPException(status_code=404)
            pkg_id = brief.package_id
            video = brief.kind in VIDEO_KINDS and slot == 0
            prompt = (
                ""
                if video
                else image_prompt(brief.kind, brief.spec or {}, rt.creative.design, slot)
            )
        known = {p.name for p in rt.creative.available()} | {"manual"}
        if provider not in known:
            raise HTTPException(status_code=422, detail="unknown provider")
        metadata = {
            "tool": tool[:80],
            "notes": settings[:1000],
            "prompt": prompt,
            "generated_by_this_app": "no, uploaded by a person",
        }
        try:
            lc.attach_asset(
                rt.sf,
                pkg_id,
                data,
                assets_dir=assets_dir,
                brief_id=brief_id,
                provider=provider,
                settings={k: v for k, v in metadata.items() if v},
                slot=slot,
                alt_text=alt_text[:400] or None,
            )
        except (ValueError, LookupError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return redirect(safe_back(back))

    @app.get("/assets/{asset_id}")
    def serve_asset(asset_id: str) -> Response:
        with rt.sf() as s:
            a = s.get(CreativeAsset, _id(asset_id))
        if a is None:
            raise HTTPException(status_code=404)
        path = lc.resolve_asset(a.file_path, assets_dir)
        if path is None:
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type=a.mime, headers={"Content-Disposition": "inline"})

    # --- editorial calendar --------------------------------------------------------

    @app.get("/calendar", response_class=HTMLResponse)
    def calendar(request: Request) -> Response:
        names = _niche_names(rt)
        cols: dict[str, list] = {
            k: [] for k in ("planned", "approved", "awaiting_assets", "ready", "published")
        }
        with rt.sf() as s:
            pkgs = s.scalars(
                select(ContentPackage)
                .where(
                    ContentPackage.status.in_(
                        ("in_review", "approved", "awaiting_assets", "ready", "published")
                    )
                )
                .order_by(ContentPackage.suggested_time, ContentPackage.created_at)
            )
            for p in pkgs:
                key = "planned" if p.status == "in_review" else p.status
                v = package_view(s, p, names)
                if p.status == "published" and v["pub"] is not None:
                    v["perf_status"] = (
                        "numbers entered"
                        if v["metrics"] and v["metrics"].get("impressions") is not None
                        else "waiting for numbers"
                    )
                cols[key].append(v)
        return render(request, "calendar.html", {"cols": cols, "checklist": CHECKLIST})

    # --- analytics ----------------------------------------------------------------------

    @app.get("/analytics", response_class=HTMLResponse)
    def analytics(request: Request, dimension: str = "niche") -> Response:
        if dimension not in an.DIMENSIONS:
            dimension = "niche"
        rows = collect(rt.sf, window_days=90, source_categories=categories)
        names = {**_niche_names(rt), "general": "General (no niche)"}
        groups = an.analyse(rows, dimension, names)
        key = an.DIMENSIONS[dimension][1]
        return render(
            request,
            "analytics.html",
            {
                "groups": groups,
                "dimension": dimension,
                "dimensions": {k: v[0] for k, v in an.DIMENSIONS.items()},
                "pct": _pct,
                "min_exposure": engine.MIN_EXPOSURE,
                "preliminary_n": an.PRELIMINARY_N,
                "total": len(rows),
                "audience_verdict": perf.verdict(rows, key, names).text,
                "commercial_verdict": perf.verdict(
                    rows, key, names, perf.commercial_scores(rows)
                ).text,
                "outlier_n": len(perf.outliers(rows)),
            },
        )

    # --- optimisation -------------------------------------------------------------------

    @app.get("/optimisation", response_class=HTMLResponse)
    def optimisation(request: Request) -> Response:
        names = _niche_names(rt)
        refresh_evaluations(rt.sf)
        cov = perf.coverage(collect(rt.sf, window_days=90))
        if cov["audience_posts"] < perf.MIN_WINNER_N:
            learning = (
                f"Not known yet. Only {cov['audience_posts']} published posts have usable numbers, so "
                "learning is limited to editorial feedback (your review decisions). Nothing here shows "
                "that the optimiser improves performance."
            )
        else:
            learning = (
                "There are enough measured posts to compare versions. Read the conclusion of each "
                "version below; differences over time are observations, not a controlled test."
            )
        with rt.sf() as s:
            versions = list(
                s.scalars(
                    select(StrategyVersion).order_by(StrategyVersion.version.desc()).limit(30)
                )
            )
            recs = list(
                s.scalars(
                    select(StrategyRecommendation)
                    .order_by(StrategyRecommendation.created_at.desc())
                    .limit(30)
                )
            )
            evaluations = [
                {"row": e, "version": v.version}
                for e, v in s.execute(
                    select(StrategyEvaluation, StrategyVersion)
                    .join(
                        StrategyVersion,
                        StrategyVersion.id == StrategyEvaluation.strategy_version_id,
                    )
                    .order_by(StrategyVersion.version.desc())
                ).all()
            ]
        return render(
            request,
            "optimisation.html",
            {
                "evaluations": evaluations,
                "cov": cov,
                "learning": learning,
                "versions": versions,
                "recs": recs,
                "names": names,
                "library": GUIDANCE_LIBRARY,
                "automatic": AUTOMATIC,
                "approval": REQUIRES_APPROVAL,
                "never": NEVER,
                "fmt_when": lambda d: format_ist(ensure_utc(d)) if d else "—",
            },
        )

    @app.post("/optimisation/run", dependencies=[Depends(csrf)])
    def run_optimiser() -> Response:
        engine.optimise(rt.sf)
        return redirect("/optimisation")

    @app.post("/optimisation/queue", dependencies=[Depends(csrf)])
    def queue_optimiser() -> Response:
        jobs.enqueue(rt.sf, JobKind.OPTIMISE, OptimisePayload(reason="dashboard"), max_attempts=1)
        return redirect("/optimisation")

    @app.post("/optimisation/rollback/{version_id}", dependencies=[Depends(csrf)])
    def rollback(version_id: str) -> Response:
        try:
            engine.rollback_to(rt.sf, _id(version_id))
        except (LookupError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect("/optimisation")

    @app.post("/optimisation/recommendation/{rec_id}/{decision}", dependencies=[Depends(csrf)])
    def recommendation(rec_id: str, decision: str) -> Response:
        if decision not in ("approve", "dismiss"):
            raise HTTPException(status_code=404)
        try:
            engine.decide_recommendation(rt.sf, _id(rec_id), decision == "approve")
        except LookupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect("/optimisation")

    @app.post("/content/auto-run", dependencies=[Depends(csrf)])
    def auto_run() -> Response:
        jobs.enqueue(
            rt.sf,
            JobKind.CONTENT_PIPELINE,
            ContentPipelinePayload(auto=True, packages=True),
            max_attempts=2,
        )
        return redirect("/")

    # --- monetisation --------------------------------------------------------------

    def monetisation_page(request: Request, error: str | None = None, code: int = 200) -> Response:
        rows = collect(rt.sf, window_days=180, source_categories=categories)
        names = {**_niche_names(rt), "general": "General (no niche)"}
        return render(
            request,
            "monetisation.html",
            {
                "opps": mon.list_opportunities(rt.sf),
                "kinds": MONETISATION_KINDS,
                "niches": names,
                "signal": an.analyse(rows, "niche", names),
                "pct": _pct,
                "error": error,
            },
            code,
        )

    @app.get("/monetisation", response_class=HTMLResponse)
    def monetisation(request: Request) -> Response:
        return monetisation_page(request)

    @app.post("/monetisation", dependencies=[Depends(csrf)])
    async def create_opp(request: Request) -> Response:
        form = await request.form()
        try:
            mon.create_opportunity(
                rt.sf,
                mon.OpportunityInput.model_validate(
                    {
                        k: str(form.get(k, ""))
                        for k in (
                            "kind",
                            "title",
                            "description",
                            "niche_id",
                            "partner",
                            "disclosure",
                        )
                    }
                ),
            )
        except ValidationError as exc:
            return monetisation_page(request, "; ".join(e["msg"] for e in exc.errors()), 422)
        return redirect("/monetisation")

    @app.post("/monetisation/{opp_id}/status/{new}", dependencies=[Depends(csrf)])
    def opp_status(opp_id: str, new: str) -> Response:
        try:
            mon.set_status(rt.sf, _id(opp_id), new)
        except (ValueError, LookupError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect("/monetisation")

    @app.post("/performance/publication/{pub_id}/flag", dependencies=[Depends(csrf)])
    def flag(pub_id: str, flag: Annotated[str, Form(max_length=12)] = "") -> Response:
        try:
            lc.flag_publication(rt.sf, _id(pub_id), flag or None)
        except (ValueError, LookupError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return redirect("/performance")

    # --- settings ------------------------------------------------------------------

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request) -> Response:
        return render(
            request,
            "settings.html",
            {
                "providers": status.provider_rows(rt),
                "checks": status.security_checks(rt),
                "usage": rt.ledger.summary(),
                "calls": status.recent_calls(rt),
                "budget": rt.providers.budget,
                "spend": rt.ledger.cloud_spend(),
                "automation": rt.automation,
                "sources": rt.sources.sources,
                "formats": CONTENT_FORMATS,
                "drafts_today": status.content_status(rt),
            },
        )
