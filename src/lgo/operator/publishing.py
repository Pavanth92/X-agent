"""Publishing queue and handoff. This program never contacts X or any publishing service.

An accepted item is queued with a fixed time slot, then written as one JSON file to the
outbox. A Claude Cowork or desktop task, using a connected publishing tool that the owner
signed in to, schedules it there and writes a receipt file. Receipts are checked against
what was exported; only a receipt with a real post link counts as published.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lgo.core.time import IST, ensure_utc, utcnow
from lgo.db.models import (
    AuditLog,
    AutopilotDecision,
    ContentPackage,
    Draft,
    DraftVersion,
    Publication,
    PublishItem,
)
from lgo.experiments import metrics as m
from lgo.operator import learning
from lgo.operator.alerts import raise_alert, resolve_alert
from lgo.operator.config import OperatorConfig

if TYPE_CHECKING:
    from lgo.runtime import Runtime

OWN_HANDLE = os.getenv("LGO_X_HANDLE", "your_handle").lstrip("@").lower()
EXPORT_AHEAD = timedelta(hours=24)
MAX_FILE = 256 * 1024
OPEN = ("queued", "exported", "scheduled")


def slots_for(day: date, cfg: OperatorConfig) -> list[datetime]:
    """Evenly spaced times (UTC, naive) for one IST day, never closer than min_gap_min."""
    first = datetime.combine(day, cfg.first_slot_ist, tzinfo=IST)
    last = datetime.combine(day, cfg.last_slot_ist, tzinfo=IST)
    n = cfg.publish_cap
    if n <= 0:
        return []
    span = (last - first).total_seconds() / 60
    gap = max(cfg.min_gap_min, span / max(n - 1, 1))
    out, t = [], first
    while t <= last + timedelta(minutes=1) and len(out) < n:
        out.append(t.astimezone(UTC).replace(tzinfo=None, microsecond=0))
        t += timedelta(minutes=gap)
    return out


def window_of(slot: datetime) -> str:
    h = ensure_utc(slot).astimezone(IST).hour
    return "morning" if h < 12 else ("afternoon" if h < 17 else "evening")


def _free_slots(s: Session, cfg: OperatorConfig, now: datetime) -> list[datetime]:
    today = ensure_utc(now).astimezone(IST).date()
    taken = set(s.scalars(select(PublishItem.scheduled_at)))
    gap = timedelta(minutes=cfg.min_gap_min)
    out = []
    for d in range(3):
        for slot in slots_for(today + timedelta(days=d), cfg):
            far = all(abs(slot - t) >= gap for t in taken)
            if slot > now + timedelta(minutes=30) and far:
                out.append(slot)
    return out


def fill_queue(rt: Runtime, cfg: OperatorConfig, now: datetime | None = None) -> int:
    """Give every automatically accepted, finished item one slot. Safe to repeat."""
    now = (now or utcnow()).replace(tzinfo=None)
    added = 0
    with rt.sf() as s:
        rows = list(
            s.scalars(
                select(Draft)
                .join(AutopilotDecision, AutopilotDecision.draft_id == Draft.id)
                .where(
                    Draft.status == "ready_to_post",
                    AutopilotDecision.decision == "accept",
                    AutopilotDecision.mode == "auto",
                    Draft.id.not_in(select(PublishItem.draft_id)),
                )
                .order_by(AutopilotDecision.created_at)
            )
        )
        for d in rows:
            pkg = s.scalar(select(ContentPackage).where(ContentPackage.primary_draft_id == d.id))
            if pkg is not None and pkg.status != "ready":
                continue  # waiting for a visual that a person must approve
            text = s.scalar(
                select(DraftVersion.text)
                .where(DraftVersion.draft_id == d.id)
                .order_by(DraftVersion.seq.desc())
            )
            posts = [text or "", *[t["text"] for t in (pkg.thread if pkg else [])]]
            digest = hashlib.sha256("\n".join(posts).strip().lower().encode()).hexdigest()
            if s.scalar(select(PublishItem.id).where(PublishItem.text_hash == digest)):
                continue
            free = _free_slots(s, cfg, now)
            if not free:
                break
            test = learning.window_arm(s, d.id)
            slot = next((x for x in free if test is None or window_of(x) == test), free[0])
            s.add(
                PublishItem(
                    draft_id=d.id,
                    package_id=pkg.id if pkg else None,
                    posts=posts,
                    text_hash=digest,
                    scheduled_at=slot,
                    window=window_of(slot),
                )
            )
            s.add(
                AuditLog(
                    actor="autopilot",
                    action="publish.queued",
                    target=d.id,
                    detail={"slot": slot.isoformat()},
                )
            )
            s.flush()
            added += 1
        s.commit()
    return added


# --- providers ---------------------------------------------------------------------------


class Publisher(Protocol):
    """Replaceable: hand one item over. Returns nothing; a receipt reports the outcome."""

    name: str

    def has(self, item: PublishItem) -> bool: ...

    def hand_over(self, item: PublishItem, cfg: OperatorConfig) -> None: ...


class CoworkHandoff:
    """Writes one file per item for a Cowork or desktop task to pick up."""

    name = "cowork_handoff"

    def __init__(self, folder: Path) -> None:
        self.outbox = folder / "outbox"
        self.done = folder / "outbox-done"

    def has(self, item: PublishItem) -> bool:
        """Waiting, or already taken by the task (which moves the file to outbox-done)."""
        return any((d / f"{item.id}.json").exists() for d in (self.outbox, self.done))

    def hand_over(self, item: PublishItem, cfg: OperatorConfig) -> None:
        self.outbox.mkdir(parents=True, exist_ok=True)
        target = self.outbox / f"{item.id}.json"
        data = {
            "item_id": item.id,
            "account": OWN_HANDLE,
            "provider": cfg.publishing_provider,
            "scheduled_at_utc": ensure_utc(item.scheduled_at).isoformat(),
            "posts": item.posts,
            "text_sha256": item.text_hash,
            "rule": "Schedule exactly this text once with the connected provider. Never open or script the X website.",
        }
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, target)


def export_due(
    rt: Runtime, cfg: OperatorConfig, publisher: Publisher, now: datetime | None = None
) -> int:
    now = (now or utcnow()).replace(tzinfo=None)
    if cfg.publishing_mode == "off":
        return 0
    sent = 0
    with rt.sf() as s:
        # Marked as handed over but the process died before the file was written.
        for it in s.scalars(select(PublishItem).where(PublishItem.status == "exported")):
            if it.scheduled_at > now and not publisher.has(it):
                publisher.hand_over(it, cfg)
        # An item whose time passed while waiting gets a new slot instead of going out late.
        for it in s.scalars(
            select(PublishItem).where(
                PublishItem.status == "queued", PublishItem.scheduled_at < now
            )
        ):
            free = _free_slots(s, cfg, now)
            if free:
                it.scheduled_at, it.window = free[0], window_of(free[0])
                s.flush()
        items = list(
            s.scalars(
                select(PublishItem)
                .where(
                    PublishItem.status == "queued",
                    PublishItem.scheduled_at > now + timedelta(minutes=10),
                    PublishItem.scheduled_at <= now + EXPORT_AHEAD,
                )
                .order_by(PublishItem.scheduled_at)
            )
        )
        for it in items:
            if cfg.publishing_mode == "test" and s.scalar(
                select(func.count())
                .select_from(PublishItem)
                .where(PublishItem.status.in_(("exported", "scheduled", "published")))
            ):
                break
            day = ensure_utc(it.scheduled_at).astimezone(IST).date()
            lo = datetime.combine(day, time(0), tzinfo=IST).astimezone(UTC).replace(tzinfo=None)
            out_today = (
                s.scalar(
                    select(func.count())
                    .select_from(PublishItem)
                    .where(
                        PublishItem.status.in_(("exported", "scheduled", "published")),
                        PublishItem.scheduled_at >= lo,
                        PublishItem.scheduled_at < lo + timedelta(days=1),
                    )
                )
                or 0
            )
            if out_today >= cfg.publish_cap:
                continue
            # Marked first: after a crash the file is simply written again with the same id.
            it.status, it.exported_at, it.provider = "exported", now, cfg.publishing_provider
            s.add(
                AuditLog(
                    actor="autopilot",
                    action="publish.exported",
                    target=it.id,
                    detail={"provider": cfg.publishing_provider, "mode": cfg.publishing_mode},
                )
            )
            s.commit()
            publisher.hand_over(it, cfg)
            sent += 1
        s.commit()
    return sent


# --- receipts ------------------------------------------------------------------------------


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str = Field(pattern=r"^[0-9A-Z]{26}$")
    text_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["scheduled", "published", "failed"]
    provider: str = Field(max_length=20)
    external_id: str = Field(default="", max_length=120)
    post_url: str = Field(default="", max_length=300)
    published_at_utc: datetime | None = None
    error: str = Field(default="", max_length=300)


def read_receipts(rt: Runtime, folder: Path) -> dict[str, int]:
    inbox, done, bad = (folder / n for n in ("receipts", "receipts-done", "receipts-bad"))
    out: dict[str, int] = {}
    for f in sorted(inbox.glob("*.json")) if inbox.is_dir() else []:
        try:
            if f.is_symlink() or f.stat().st_size > MAX_FILE:
                raise ValueError("file too large or a link")
            rec = Receipt.model_validate_json(f.read_bytes())
            result = apply_receipt(rt, rec)
            dest = done
        except (ValidationError, ValueError, LookupError, OSError) as exc:
            result, dest = "bad", bad
            raise_alert(rt.sf, "receipt.bad", "warning", f"Receipt {f.name} refused: {exc}"[:300])
        dest.mkdir(parents=True, exist_ok=True)
        os.replace(f, dest / f.name)
        out[result] = out.get(result, 0) + 1
    return out


def apply_receipt(rt: Runtime, rec: Receipt) -> str:
    when = ensure_utc(rec.published_at_utc or utcnow())
    with rt.sf() as s:
        it = s.get(PublishItem, rec.item_id)
        if it is None or it.status not in ("exported", "scheduled"):
            raise LookupError("no exported item with this id")
        if it.text_hash != rec.text_sha256:
            raise ValueError("the text does not match what was exported")
        if it.provider != rec.provider:
            raise ValueError("a different provider was used")
        draft_id, pkg_id = it.draft_id, it.package_id
    if rec.status == "published":
        if not m.is_post_url(rec.post_url) or f"/{OWN_HANDLE}/" not in rec.post_url.lower():
            raise ValueError("no link to a post of this account")
        if when > utcnow() + timedelta(minutes=10):
            raise ValueError("published in the future")
        # Recorded before the item is closed: after a crash the same receipt is applied again.
        with rt.sf() as s:
            known = s.scalar(select(Publication.id).where(Publication.draft_id == draft_id))
        if known is None:
            pub = m.PublicationInput(post_ref=rec.post_url, published_at_ist=when.astimezone(IST))
            m.record_publication(rt.sf, draft_id, pub, m.MetricsInput(), handle=OWN_HANDLE)
    with rt.sf() as s:
        it = s.get(PublishItem, rec.item_id)
        assert it is not None
        it.status = rec.status
        it.external_id = rec.external_id or it.external_id
        it.post_url = rec.post_url or it.post_url
        it.error = rec.error or None
        if rec.status == "published" and pkg_id and (pkg := s.get(ContentPackage, pkg_id)):
            pkg.status = "published"
            pub_row = s.scalar(select(Publication).where(Publication.draft_id == draft_id))
            if pub_row is not None:
                pub_row.package_id = pkg_id
        s.add(
            AuditLog(
                actor="provider",
                action=f"publish.{rec.status}",
                target=it.id,
                detail={"provider": rec.provider, "post_url": rec.post_url, "error": rec.error},
            )
        )
        s.commit()
    if rec.status == "failed":
        raise_alert(rt.sf, f"publish.{rec.item_id}", "critical", f"Publishing failed: {rec.error}")
    return rec.status


def watch(rt: Runtime, cfg: OperatorConfig, now: datetime | None = None) -> None:
    """Alerts for items that were handed over but never confirmed."""
    now = (now or utcnow()).replace(tzinfo=None)
    with rt.sf() as s:
        late = (
            s.scalar(
                select(func.count())
                .select_from(PublishItem)
                .where(
                    PublishItem.status.in_(("exported", "scheduled")),
                    PublishItem.scheduled_at < now - timedelta(hours=2),
                )
            )
            or 0
        )
    if late:
        raise_alert(
            rt.sf,
            "publish.unconfirmed",
            "critical",
            f"{late} item(s) were handed over over 2 hours ago with no confirmation of a post.",
        )
    else:
        resolve_alert(rt.sf, "publish.unconfirmed")


def cancel(rt: Runtime, item_id: str) -> None:
    with rt.sf() as s:
        it = s.get(PublishItem, item_id)
        if it is None:
            raise LookupError("item not found")
        if it.status != "queued":
            raise ValueError("only a queued item can be cancelled here; cancel others in the tool")
        it.status = "cancelled"
        s.add(AuditLog(actor="human", action="publish.cancelled", target=it.id, detail={}))
        s.commit()
