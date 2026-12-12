"""Collect review and performance feedback into flat, explainable rows (no model calls)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import IST, ensure_utc, utcnow
from lgo.db.models import (
    Approval,
    ContentPackage,
    CreativeAsset,
    Draft,
    DraftVersion,
    Publication,
    Source,
    SourceItem,
)
from lgo.experiments.metrics import latest_metrics

SELECTED = ("in_review", "approved", "rejected", "ready_to_post", "published")

REASON_PATTERNS: dict[str, re.Pattern[str]] = {
    "generic": re.compile(r"\b(generic|vague|bland|boring|obvious|shallow|filler)\b", re.I),
    "inaccurate": re.compile(
        r"\b(wrong|inaccurate|incorrect|false|misleading|not true|hallucinat\w*)\b", re.I
    ),
    "off_topic": re.compile(
        r"\b(off[- ]topic|irrelevant|not relevant|wrong niche|not for (us|this))\b", re.I
    ),
    "tone": re.compile(r"\b(tone|cringe|salesy|hype|clickbait|too formal|too casual)\b", re.I),
    "length": re.compile(r"\b(too long|too short|wordy|verbose|rambl\w*)\b", re.I),
    "weak_hook": re.compile(r"\b(weak hook|hook|boring opening|weak opening|no hook)\b", re.I),
}


def reason_categories(reason: str | None) -> list[str]:
    if not reason:
        return []
    return [k for k, p in REASON_PATTERNS.items() if p.search(reason)]


def hook_type(text: str) -> str:
    first = re.split(r"(?<=[.!?])\s+|\n", text.strip(), maxsplit=1)[0]
    low = first.lower()
    if first.endswith("?") or low.startswith(
        ("why ", "how ", "what ", "do ", "does ", "is ", "are ", "can ", "should ")
    ):
        return "question"
    if re.match(r"^\W*\d", first):
        return "number"
    if low.startswith(("how to", "here's how", "here is how", "a guide", "step")):
        return "how_to"
    if re.search(r"\b(but|instead|not .* but|actually|myth)\b", low):
        return "contrast"
    return "statement"


def time_bucket(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    h = ensure_utc(dt).astimezone(IST).hour
    if 5 <= h < 11:
        return "morning (05-11 IST)"
    if 11 <= h < 16:
        return "midday (11-16 IST)"
    if 16 <= h < 21:
        return "evening (16-21 IST)"
    return "night (21-05 IST)"


@dataclass
class FeedbackRow:
    draft_id: str
    niche_id: str | None
    format: str
    package_format: str | None
    pillar: str | None
    topic: str | None
    hook_type: str
    length: int
    decision: str  # approved | rejected | pending
    reasons: list[str]
    edited: bool
    hours_to_decision: float | None
    has_visual: bool
    is_thread: bool
    has_source_link: bool
    source_category: str | None
    published: bool
    publish_bucket: str | None
    quality_flag: str | None
    impressions: int | None = None
    likes: int | None = None
    replies: int | None = None
    reposts: int | None = None
    bookmarks: int | None = None
    profile_visits: int | None = None
    follows: int | None = None
    link_clicks: int | None = None
    conversions: int | None = None
    revenue_minor: int | None = None
    created_at: datetime | None = None
    decided_at: datetime | None = None
    posted_at: datetime | None = None
    strategy_version_id: str | None = None


def collect(
    sf: sessionmaker[Session],
    *,
    window_days: int = 90,
    since: datetime | None = None,
    source_categories: dict[str, str] | None = None,
) -> list[FeedbackRow]:
    """One row per draft that reached the review queue in the window."""
    cutoff = since or (utcnow() - timedelta(days=window_days)).replace(tzinfo=None)
    rows: list[FeedbackRow] = []
    with sf() as s:
        drafts = list(
            s.scalars(
                select(Draft).where(
                    Draft.writer == "content_pipeline",
                    Draft.status.in_(SELECTED),
                    Draft.created_at >= cutoff,
                )
            )
        )
        for d in drafts:
            versions = list(
                s.scalars(
                    select(DraftVersion)
                    .where(DraftVersion.draft_id == d.id)
                    .order_by(DraftVersion.seq)
                )
            )
            if not versions:
                continue
            first, last = versions[0], versions[-1]
            payload = first.payload or {}
            approval = s.scalar(select(Approval).where(Approval.draft_id == d.id))
            pkg = s.scalar(select(ContentPackage).where(ContentPackage.primary_draft_id == d.id))
            pub = s.scalar(select(Publication).where(Publication.draft_id == d.id))
            metrics = latest_metrics(s, pub.id) if pub else None
            item = (
                s.get(SourceItem, payload.get("source_item_id"))
                if payload.get("source_item_id")
                else None
            )
            source = s.get(Source, item.source_id) if item else None
            category = (source_categories or {}).get(source.url or "", None) if source else None
            has_visual = bool(
                pkg
                and s.scalar(
                    select(CreativeAsset.id)
                    .where(CreativeAsset.package_id == pkg.id, CreativeAsset.status == "approved")
                    .limit(1)
                )
            )
            decision = "pending"
            hours = None
            if approval:
                decision = "approved" if approval.decision == "approve" else "rejected"
                hours = (approval.created_at - d.created_at).total_seconds() / 3600
            rows.append(
                FeedbackRow(
                    draft_id=d.id,
                    niche_id=d.niche_id,
                    format=str(payload.get("format") or "unknown"),
                    package_format=pkg.format if pkg else None,
                    pillar=pkg.pillar if pkg else None,
                    topic=str(payload.get("topic") or "") or None,
                    hook_type=hook_type(last.text),
                    length=len(last.text),
                    decision=decision,
                    reasons=reason_categories(approval.reason if approval else None),
                    edited=last.author == "human",
                    hours_to_decision=hours,
                    has_visual=has_visual,
                    is_thread=bool(pkg and pkg.thread),
                    has_source_link=bool(pkg and pkg.has_source_link),
                    source_category=category or (source.kind if source else None),
                    published=pub is not None,
                    publish_bucket=time_bucket(pub.posted_at) if pub else None,
                    quality_flag=pub.quality_flag if pub else None,
                    created_at=d.created_at,
                    decided_at=approval.created_at if approval else None,
                    posted_at=pub.posted_at if pub else None,
                    strategy_version_id=pkg.strategy_version_id if pkg else None,
                    **(
                        {
                            k: getattr(metrics, k)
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
                        if metrics
                        else {}
                    ),
                )
            )
    return rows
