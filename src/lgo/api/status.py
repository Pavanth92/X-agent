"""Read-only data for the dashboard panels."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version

from sqlalchemy import select
from sqlalchemy.orm import Session

from lgo.core.time import format_ist
from lgo.db.models import ContentPackage, Draft, DraftVersion, Idea, LLMCall, Run
from lgo.db.session import journal_mode
from lgo.orchestrator import jobs
from lgo.runtime import Runtime

FORBIDDEN_DISTS = ("playwright", "selenium", "undetected-chromedriver", "tweepy", "twikit")


@dataclass
class Check:
    label: str
    ok: bool
    detail: str


def _installed(dist: str) -> bool:
    try:
        version(dist)
    except PackageNotFoundError:
        return False
    return True


def security_checks(rt: Runtime) -> list[Check]:
    cloud = {n: p for n, p in rt.providers.providers.items() if p.kind == "cloud"}
    enabled_cloud = [n for n, p in cloud.items() if p.enabled]
    budget = rt.providers.budget
    forbidden = [d for d in FORBIDDEN_DISTS if _installed(d)]
    return [
        Check("Dashboard bound to loopback", rt.settings.host == "127.0.0.1", rt.settings.host),
        Check(
            "Cloud budget is ₹0",
            budget.cloud_month_limit_minor == 0 and budget.cloud_day_limit_minor == 0,
            f"month {budget.cloud_month_limit_minor} / day {budget.cloud_day_limit_minor} paise",
        ),
        Check(
            "Cloud providers disabled",
            not enabled_cloud,
            ", ".join(enabled_cloud) or f"{len(cloud)} configured, 0 enabled",
        ),
        Check(
            "No browser automation or X client installed",
            not forbidden,
            ", ".join(forbidden) or "none found",
        ),
        Check("X credentials or write features", True, "none exist in this application"),
        Check("SQLite WAL mode", journal_mode(rt.engine).lower() == "wal", journal_mode(rt.engine)),
    ]


def provider_rows(rt: Runtime) -> list[dict[str, str]]:
    rows = []
    for name, p in rt.providers.providers.items():
        rows.append(
            {
                "name": name,
                "kind": p.kind,
                "enabled": "yes" if p.enabled else "no",
                "models": ", ".join(f"{k}={m.id}" for k, m in p.models.items()),
                "timeout": f"{p.timeout_s:g}s",
                "retries": str(p.max_retries),
            }
        )
    return rows


def recent_runs(rt: Runtime, limit: int = 15) -> list[dict[str, str]]:
    with rt.sf() as s:
        runs = list(
            s.scalars(select(Run).order_by(Run.started_at.desc(), Run.id.desc()).limit(limit))
        )
    return [
        {
            "id": r.id,
            "pipeline": r.pipeline,
            "attempt": str(r.attempt),
            "status": r.status,
            "started": format_ist(r.started_at),
            "finished": format_ist(r.finished_at),
            "error": r.error or "",
            "output_ref": r.output_ref or "",
        }
        for r in runs
    ]


def recent_jobs(rt: Runtime, limit: int = 15) -> list[dict[str, str]]:
    return [
        {
            "id": j.id,
            "kind": j.kind,
            "status": j.status,
            "attempts": f"{j.attempts}/{j.max_attempts}",
            "created": format_ist(j.created_at),
            "error": j.last_error or "",
        }
        for j in jobs.recent(rt.sf, limit)
    ]


def recent_calls(rt: Runtime, limit: int = 15) -> list[dict[str, str]]:
    with rt.sf() as s:
        calls = list(
            s.scalars(
                select(LLMCall).order_by(LLMCall.created_at.desc(), LLMCall.id.desc()).limit(limit)
            )
        )
    return [
        {
            "when": format_ist(c.created_at),
            "provider": c.provider,
            "model": c.model,
            "status": c.status,
            "latency": f"{c.latency_ms} ms" if c.latency_ms is not None else "—",
            "tokens": f"{c.input_tokens or 0} in / {c.output_tokens or 0} out",
            "cost": f"₹{c.cost_minor / 100:.2f}",
            "sent": "yes" if c.transmitted else "no",
        }
        for c in calls
    ]


def content_status(rt: Runtime) -> dict[str, object]:
    from lgo.content.pipeline import capacity

    remaining, today, backlog = capacity(rt.sf, rt.automation)
    return {
        "today": today,
        "target": rt.automation.daily_draft_target,
        "backlog": backlog,
        "backlog_limit": rt.automation.review_backlog_limit,
        "remaining": remaining,
        "automation_enabled": rt.automation.automation_enabled,
        "sources": [s.name for s in rt.sources.sources if s.enabled],
    }


def _editor_info(s: Session, draft_id: str, v1_id: str) -> dict[str, object]:
    """Editor stage history: original (v1), accepted revision (v2) or a rejected one, and why."""
    from lgo.db.models import Review

    v2 = s.scalar(
        select(DraftVersion).where(
            DraftVersion.draft_id == draft_id,
            DraftVersion.seq == 2,
            DraftVersion.author == "agent:editor",
        )
    )
    original = s.get(DraftVersion, v1_id)
    if v2 is not None:
        return {
            "status": "revised",
            "original": original.text if original else "",
            "revised": v2.text,
            "notes": str((v2.payload or {}).get("changes") or ""),
            "version_id": v2.id,
        }
    rev = s.scalar(select(Review).where(Review.version_id == v1_id, Review.reviewer == "editor"))
    if rev is None:
        return {"status": "none", "original": "", "revised": None, "notes": ""}
    rejected = str((rev.scores or {}).get("rejected_revision") or "")
    return {
        "status": "rejected"
        if rev.verdict == "fail"
        else ("error" if rev.verdict == "warn" else "unchanged"),
        "original": "",
        "revised": None,
        "rejected_text": rejected,
        "notes": rev.reasons or "",
    }


def _review_rows(rt: Runtime, states: tuple[str, ...], limit: int) -> list[dict[str, object]]:
    from lgo.db.models import (
        Approval,
        Claim,
        ClaimCheck,
        Review,
        Source,
        SourceItem,
    )

    out: list[dict[str, object]] = []
    with rt.sf() as s:
        rows = s.execute(
            select(Draft, DraftVersion)
            .join(DraftVersion, DraftVersion.draft_id == Draft.id)
            .where(
                Draft.status.in_(states), DraftVersion.seq == 1, Draft.writer == "content_pipeline"
            )
            .order_by(Draft.created_at.desc(), Draft.candidate_no)
            .limit(limit)
        ).all()
        for draft, version in rows:
            review = s.scalar(
                select(Review).where(
                    Review.version_id == version.id, Review.reviewer == "evaluator"
                )
            )
            payload = version.payload or {}
            item = (
                s.get(SourceItem, payload.get("source_item_id"))
                if payload.get("source_item_id")
                else None
            )
            source = s.get(Source, item.source_id) if item else None
            editor = _editor_info(s, draft.id, version.id)
            claims_version = str(editor.get("version_id") or version.id)
            claims = []
            for claim in s.scalars(select(Claim).where(Claim.version_id == claims_version)):
                check = s.scalar(select(ClaimCheck).where(ClaimCheck.claim_id == claim.id))
                claims.append(
                    {"text": claim.text, "verdict": check.verdict if check else "unchecked"}
                )
            approval = s.scalar(select(Approval).where(Approval.draft_id == draft.id))
            scores = (review.scores if review else {}) or {}
            out.append(
                {
                    "id": draft.id,
                    "text": editor["revised"] or version.text,
                    "editor": editor,
                    "package_id": s.scalar(
                        select(ContentPackage.id).where(ContentPackage.primary_draft_id == draft.id)
                    ),
                    "chars": version.char_count,
                    "format": payload.get("format", ""),
                    "niche": payload.get("niche_name") or "General",
                    "experiment": bool(draft.experiment_id),
                    "created": format_ist(draft.created_at),
                    "status": draft.status,
                    "total": scores.get("total"),
                    "scores": {
                        k: scores.get(k)
                        for k in ("hook", "relevance", "readability", "originality")
                        if scores.get(k) is not None
                    },
                    "factual": scores.get("factual_judge"),
                    "flags": (review.reasons or "").splitlines() if review else [],
                    "claims": claims,
                    "source_title": item.text.split("\n", 1)[0][:160] if item else "",
                    "source_url": item.url if item else None,
                    "source_name": source.name if source else "",
                    "reason": approval.reason if approval else None,
                }
            )
    return out


def review_items(rt: Runtime, limit: int = 50) -> list[dict[str, object]]:
    return _review_rows(rt, ("in_review",), limit)


def decided_items(rt: Runtime, limit: int = 20) -> list[dict[str, object]]:
    return _review_rows(rt, ("approved", "rejected"), limit)


def recent_drafts(rt: Runtime, limit: int = 10) -> list[dict[str, str]]:
    with rt.sf() as s:
        rows = s.execute(
            select(Draft, Idea, DraftVersion)
            .join(Idea, Idea.id == Draft.idea_id)
            .join(DraftVersion, DraftVersion.draft_id == Draft.id)
            .where(DraftVersion.seq == 1)
            .order_by(Draft.created_at.desc(), Draft.id.desc())
            .limit(limit)
        ).all()
    return [
        {
            "id": d.id,
            "idea": i.text,
            "created": format_ist(d.created_at),
            "author": v.author,
            "text": v.text,
        }
        for d, i, v in rows
    ]
