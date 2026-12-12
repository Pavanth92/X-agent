"""Descriptive comparison of niches. No significance tests, no winner declared."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import IST
from lgo.db.models import Draft, DraftVersion, Niche, Publication
from lgo.experiments.metrics import NicheResult, describe, latest_metrics, rates

SELECTED_STATES = ("in_review", "approved", "rejected", "ready_to_post", "published")


@dataclass(frozen=True)
class Filters:
    date_from: date | None = None  # IST calendar days, applied to when the draft was generated
    date_to: date | None = None
    niche_id: str | None = None
    content_format: str | None = None
    experiment_id: str | None = None


def _utc_naive(d: date, end: bool) -> datetime:
    """Start or end of an IST calendar day, as the naive UTC the database stores."""
    local = datetime.combine(d, time.max if end else time.min, tzinfo=IST)
    return local.astimezone(UTC).replace(tzinfo=None)


def compute(sf: sessionmaker[Session], f: Filters) -> list[NicheResult]:
    with sf() as s:
        q = (
            select(Draft, DraftVersion)
            .join(DraftVersion, DraftVersion.draft_id == Draft.id)
            .where(Draft.writer == "content_pipeline", DraftVersion.seq == 1)
        )
        if f.niche_id:
            q = q.where(Draft.niche_id == f.niche_id)
        if f.experiment_id:
            q = q.where(Draft.experiment_id == f.experiment_id)
        if f.date_from:
            q = q.where(Draft.created_at >= _utc_naive(f.date_from, end=False))
        if f.date_to:
            q = q.where(Draft.created_at <= _utc_naive(f.date_to, end=True))
        rows = s.execute(q).all()

        names = {n.id: n.name for n in s.scalars(select(Niche))}
        results: dict[str | None, NicheResult] = {}
        per_niche_metrics: dict[str | None, list] = {}
        for draft, version in rows:
            fmt = (version.payload or {}).get("format")
            if f.content_format and fmt != f.content_format:
                continue
            key = draft.niche_id
            res = results.setdefault(
                key, NicheResult(key, names.get(key or "", "General (no niche)"))
            )
            res.generated += 1
            if draft.status in SELECTED_STATES:
                res.selected += 1
            if draft.status in ("approved", "ready_to_post", "published"):
                res.approved += 1
            pub = s.scalar(select(Publication).where(Publication.draft_id == draft.id))
            if pub is not None:
                res.published += 1
                m = latest_metrics(s, pub.id)
                if m is not None:
                    per_niche_metrics.setdefault(key, []).append(m)

        for key, res in results.items():
            ms = per_niche_metrics.get(key, [])
            rs = [rates(m) for m in ms]
            res.impressions = describe([m.impressions for m in ms])
            res.engagement_rate = describe([r.engagement_rate for r in rs])
            res.bookmark_rate = describe([r.bookmark_rate for r in rs])
            res.reply_rate = describe([r.reply_rate for r in rs])
            res.follows_per_1k = describe([r.follows_per_1k for r in rs])
        return sorted(results.values(), key=lambda r: (r.niche_id is None, r.niche_name))
