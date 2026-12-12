"""Manual performance entry and descriptive metrics.

Rule: a missing value is None, never 0. A rate is None unless every input it needs is
present and the denominator is positive. Aggregates use only posts where the metric
exists, and always report how many posts that was (n).
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import IST
from lgo.db.models import Account, AuditLog, Draft, DraftVersion, PostMetric, Publication

_POST_URL = re.compile(
    r"^https://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/(\d{5,25})(?:[/?#].*)?$"
)
_POST_ID = re.compile(r"^\d{5,25}$")
PRELIMINARY_N = 10


def is_post_url(v: str) -> bool:
    return bool(_POST_URL.match(v))


class MetricsInput(BaseModel):
    """Numbers the owner copies from X by hand. Blank fields stay None."""

    model_config = ConfigDict(extra="forbid")

    impressions: int | None = Field(default=None, ge=0, le=10**10)
    likes: int | None = Field(default=None, ge=0, le=10**9)
    replies: int | None = Field(default=None, ge=0, le=10**9)
    reposts: int | None = Field(default=None, ge=0, le=10**9)
    bookmarks: int | None = Field(default=None, ge=0, le=10**9)
    profile_visits: int | None = Field(default=None, ge=0, le=10**9)
    follows: int | None = Field(default=None, ge=0, le=10**9)
    link_clicks: int | None = Field(default=None, ge=0, le=10**9)
    conversions: int | None = Field(default=None, ge=0, le=10**9)
    revenue_minor: int | None = Field(default=None, ge=0, le=10**12)  # paise

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_none(cls, v: object) -> object:
        if isinstance(v, str):
            v = v.strip().replace(",", "")
            return None if v == "" else v
        return v


class PublicationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    post_ref: str = Field(min_length=5, max_length=300, description="X post URL or numeric post id")
    published_at_ist: datetime
    final_text: str | None = Field(default=None, max_length=2000)

    @field_validator("post_ref")
    @classmethod
    def _post_ref(cls, v: str) -> str:
        if _POST_URL.match(v) or _POST_ID.match(v):
            return v
        raise ValueError("enter an x.com/…/status/<id> link or the numeric post id")

    def post_id(self) -> str:
        m = _POST_URL.match(self.post_ref)
        return m.group(2) if m else self.post_ref

    def published_at_utc(self) -> datetime:
        """Form input is IST wall-clock time; stored as naive UTC."""
        local = self.published_at_ist
        if local.tzinfo is None:
            local = local.replace(tzinfo=IST)
        return local.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class Rates:
    engagement_rate: float | None
    reply_rate: float | None
    repost_rate: float | None
    bookmark_rate: float | None
    profile_visit_rate: float | None
    follows_per_1k: float | None


def _rate(num: int | None, den: int | None, scale: float = 1.0) -> float | None:
    if num is None or den is None or den <= 0:
        return None
    return num / den * scale


def rates(m: MetricsInput | PostMetric) -> Rates:
    parts = (m.likes, m.replies, m.reposts, m.bookmarks)
    engagements = None if any(p is None for p in parts) else sum(p for p in parts if p is not None)
    return Rates(
        engagement_rate=_rate(engagements, m.impressions),
        reply_rate=_rate(m.replies, m.impressions),
        repost_rate=_rate(m.reposts, m.impressions),
        bookmark_rate=_rate(m.bookmarks, m.impressions),
        profile_visit_rate=_rate(m.profile_visits, m.impressions),
        follows_per_1k=_rate(m.follows, m.impressions, 1000.0),
    )


@dataclass
class Stat:
    n: int
    mean: float | None
    median: float | None = None


def describe(values: list[float | int | None]) -> Stat:
    present = [float(v) for v in values if v is not None]
    if not present:
        return Stat(0, None, None)
    return Stat(len(present), statistics.fmean(present), statistics.median(present))


def record_publication(
    sf: sessionmaker[Session],
    draft_id: str,
    pub: PublicationInput,
    metrics: MetricsInput,
    *,
    handle: str,
) -> str:
    """Mark an approved draft as manually published and store its first metrics snapshot."""
    with sf() as s:
        draft = s.get(Draft, draft_id)
        if draft is None:
            raise LookupError("draft not found")
        if draft.status not in ("approved", "ready_to_post", "published"):
            raise ValueError("only approved drafts can be recorded as published")
        if s.scalar(select(Publication).where(Publication.draft_id == draft_id)):
            raise ValueError(
                "this draft already has a publication; add a new metrics snapshot instead"
            )
        account = s.scalar(select(Account).where(Account.handle == handle))
        if account is None:
            account = Account(handle=handle, role="own")
            s.add(account)
            s.flush()
        text = (
            pub.final_text
            or s.scalar(
                select(DraftVersion.text)
                .where(DraftVersion.draft_id == draft_id)
                .order_by(DraftVersion.seq.desc())
            )
            or ""
        )
        url = pub.post_ref if pub.post_ref.startswith("https://") else None
        row = Publication(
            draft_id=draft_id,
            account_id=account.id,
            final_text=text,
            post_url=url or f"id:{pub.post_id()}",
            posted_at=pub.published_at_utc(),
        )
        s.add(row)
        s.flush()
        s.add(PostMetric(publication_id=row.id, **metrics.model_dump()))
        draft.status = "published"
        s.add(
            AuditLog(
                actor="human",
                action="publication.manual_record",
                target=row.id,
                detail={"draft_id": draft_id, "post_id": pub.post_id()},
            )
        )
        s.commit()
        return row.id


def add_snapshot(sf: sessionmaker[Session], publication_id: str, metrics: MetricsInput) -> str:
    with sf() as s:
        if s.get(Publication, publication_id) is None:
            raise LookupError("publication not found")
        row = PostMetric(publication_id=publication_id, **metrics.model_dump())
        s.add(row)
        s.add(AuditLog(actor="human", action="metrics.snapshot", target=publication_id, detail={}))
        s.commit()
        return row.id


def latest_metrics(s: Session, publication_id: str) -> PostMetric | None:
    return s.scalar(
        select(PostMetric)
        .where(PostMetric.publication_id == publication_id)
        .order_by(PostMetric.captured_at.desc(), PostMetric.id.desc())
        .limit(1)
    )


@dataclass
class NicheResult:
    niche_id: str | None
    niche_name: str
    generated: int = 0
    selected: int = 0
    approved: int = 0
    published: int = 0
    impressions: Stat = field(default_factory=lambda: Stat(0, None, None))
    engagement_rate: Stat = field(default_factory=lambda: Stat(0, None))
    bookmark_rate: Stat = field(default_factory=lambda: Stat(0, None))
    reply_rate: Stat = field(default_factory=lambda: Stat(0, None))
    follows_per_1k: Stat = field(default_factory=lambda: Stat(0, None))

    @property
    def preliminary(self) -> bool:
        return self.published < PRELIMINARY_N
