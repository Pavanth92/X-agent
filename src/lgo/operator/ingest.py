"""Performance files dropped in the metrics inbox.

JSON from a connected publishing tool, or a CSV the owner exported from X. Nothing is
estimated: a column that is absent or empty is stored as missing, never as zero.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select

from lgo.core.time import ensure_utc, utcnow
from lgo.db.models import AccountMetric, AuditLog, PostMetric, Publication
from lgo.operator.alerts import raise_alert
from lgo.operator.config import OperatorConfig

if TYPE_CHECKING:
    from lgo.runtime import Runtime

MAX_FILE = 5 * 1024 * 1024
MAX_ROWS = 5000
POST_FIELDS = (
    "impressions",
    "likes",
    "replies",
    "reposts",
    "bookmarks",
    "profile_visits",
    "follows",
    "link_clicks",
)
DAY_FIELDS = (
    "impressions",
    "engagements",
    "profile_visits",
    "new_follows",
    "unfollows",
    "followers",
)
Count = Field(default=None, ge=0, le=10**10)


class PostRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    post_id: str = Field(pattern=r"^\d{5,25}$")
    impressions: int | None = Count
    likes: int | None = Count
    replies: int | None = Count
    reposts: int | None = Count
    bookmarks: int | None = Count
    profile_visits: int | None = Count
    follows: int | None = Count
    link_clicks: int | None = Count


class DayRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    impressions: int | None = Count
    engagements: int | None = Count
    profile_visits: int | None = Count
    new_follows: int | None = Count
    unfollows: int | None = Count
    followers: int | None = Count


class MetricsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["buffer", "typefully", "metricool", "x_csv"]
    captured_at_utc: datetime
    posts: list[PostRow] = Field(default_factory=list, max_length=MAX_ROWS)
    days: list[DayRow] = Field(default_factory=list, max_length=MAX_ROWS)


# Column names as they appear in exports, lower case. Unknown columns are ignored.
POST_COLUMNS = {
    "post id": "post_id",
    "tweet id": "post_id",
    "impressions": "impressions",
    "likes": "likes",
    "replies": "replies",
    "reposts": "reposts",
    "retweets": "reposts",
    "bookmarks": "bookmarks",
    "profile visits": "profile_visits",
    "user profile clicks": "profile_visits",
    "new follows": "follows",
    "follows": "follows",
    "url clicks": "link_clicks",
}
DAY_COLUMNS = {
    "date": "day",
    "impressions": "impressions",
    "engagements": "engagements",
    "profile visits": "profile_visits",
    "new follows": "new_follows",
    "unfollows": "unfollows",
}


def _cell(v: str) -> str | None:
    v = v.strip().replace(",", "")
    return None if v in ("", "-", "—") else v


def _day(v: str) -> date:
    for fmt in ("%Y-%m-%d", "%a, %b %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(v.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unreadable date: {v[:30]}")


def parse_csv(data: bytes, captured: datetime) -> MetricsFile:
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    names = {n: n.strip().lower() for n in (reader.fieldnames or []) if n}
    lower = set(names.values())
    by_post = bool(lower & {"post id", "tweet id"})
    columns = POST_COLUMNS if by_post else DAY_COLUMNS
    if not by_post and not {"date", "impressions"} <= lower:
        raise ValueError("not a known export: needs a post id, or date and impressions")
    rows: list[dict[str, Any]] = []
    for raw in reader:
        row: dict[str, Any] = {}
        for col, low in names.items():
            key = columns.get(low)
            if key is None or raw.get(col) is None:
                continue
            row[key] = _day(raw[col]) if key == "day" else _cell(raw[col])
        rows.append(row)
        if len(rows) > MAX_ROWS:
            raise ValueError("too many rows")
    body = {"posts": rows} if by_post else {"days": rows}
    return MetricsFile.model_validate({"source": "x_csv", "captured_at_utc": captured, **body})


def store(rt: Runtime, mf: MetricsFile, digest: str) -> dict[str, int]:
    captured = ensure_utc(mf.captured_at_utc)
    if captured > utcnow() + timedelta(minutes=10):
        raise ValueError("captured in the future")
    when = captured.replace(tzinfo=None)
    out = {"posts": 0, "unmatched": 0, "days": 0}
    with rt.sf() as s:
        pubs = {
            m.group(1): p.id
            for p in s.scalars(select(Publication))
            if p.post_url and (m := re.search(r"(?:/status/|^id:)(\d{5,25})", p.post_url))
        }
        for r in mf.posts:
            pid = pubs.get(r.post_id)
            if pid is None:
                out["unmatched"] += 1
                continue
            vals = {f: getattr(r, f) for f in POST_FIELDS}
            s.add(
                PostMetric(
                    publication_id=pid,
                    captured_at=when,
                    entered_by="ingest",
                    source=mf.source,
                    missing=[f for f, v in vals.items() if v is None],
                    **vals,
                )
            )
            out["posts"] += 1
        for d in mf.days:
            vals = {f: getattr(d, f) for f in DAY_FIELDS}
            s.add(
                AccountMetric(
                    day=d.day.isoformat(),
                    source=mf.source,
                    captured_at=when,
                    missing=[f for f, v in vals.items() if v is None],
                    file_sha256=digest,
                    **vals,
                )
            )
            out["days"] += 1
        s.add(
            AuditLog(
                actor="system",
                action="metrics.ingest",
                target=digest,
                detail={"source": mf.source, "captured_at": captured.isoformat(), **out},
            )
        )
        s.commit()
    return out


def read_inbox(rt: Runtime, folder: Path) -> dict[str, int]:
    inbox, done, bad = (folder / n for n in ("metrics", "metrics-done", "metrics-bad"))
    total = {"files": 0, "duplicates": 0, "bad": 0}
    files = [f for f in sorted(inbox.glob("*")) if f.suffix.lower() in (".json", ".csv")]
    for f in files if inbox.is_dir() else []:
        dest = done
        try:
            if f.is_symlink() or f.stat().st_size > MAX_FILE:
                raise ValueError("file too large or a link")
            data = f.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            with rt.sf() as s:
                seen = s.scalar(
                    select(AuditLog.id).where(
                        AuditLog.action == "metrics.ingest", AuditLog.target == digest
                    )
                )
            if seen:
                total["duplicates"] += 1
            else:
                if f.suffix.lower() == ".json":
                    mf = MetricsFile.model_validate_json(data)
                else:
                    mf = parse_csv(data, datetime.fromtimestamp(f.stat().st_mtime, UTC))
                store(rt, mf, digest)
                total["files"] += 1
        except (ValidationError, ValueError, OSError, csv.Error) as exc:
            dest = bad
            total["bad"] += 1
            raise_alert(
                rt.sf, "metrics.bad", "warning", f"Metrics file {f.name} refused: {str(exc)[:200]}"
            )
        dest.mkdir(parents=True, exist_ok=True)
        os.replace(f, dest / f.name)
    return total


def goal_progress(rt: Runtime, cfg: OperatorConfig, today: date | None = None) -> dict[str, Any]:
    """Measured impressions against the goal. Unknown stays unknown."""
    today = today or utcnow().date()
    out: dict[str, Any] = {
        "target": cfg.goal_impressions,
        "days": cfg.goal_days,
        "start": cfg.goal_start,
        "measured": None,
        "days_with_data": 0,
        "sources": [],
        "statement": "",
    }
    if cfg.goal_start is None:
        out["statement"] = "The 30-day period has not started: goal_start is not set."
        return out
    end = min(today, cfg.goal_start + timedelta(days=cfg.goal_days - 1))
    elapsed = max(0, (end - cfg.goal_start).days + 1)
    with rt.sf() as s:
        latest = (
            select(AccountMetric.day, func.max(AccountMetric.captured_at).label("c"))
            .where(
                AccountMetric.impressions.is_not(None),
                AccountMetric.day >= cfg.goal_start.isoformat(),
                AccountMetric.day <= end.isoformat(),
            )
            .group_by(AccountMetric.day)
            .subquery()
        )
        # One figure per day, the newest capture: sources are never added together.
        per_day: dict[str, AccountMetric] = {}
        for a in s.scalars(
            select(AccountMetric)
            .join(
                latest,
                (latest.c.day == AccountMetric.day) & (latest.c.c == AccountMetric.captured_at),
            )
            .where(AccountMetric.impressions.is_not(None))
        ):
            per_day[a.day] = a
    out["elapsed"] = elapsed
    out["days_with_data"] = len(per_day)
    out["sources"] = sorted({a.source for a in per_day.values()})
    if not per_day:
        out["statement"] = "No account impressions have been received, so progress is unknown."
        return out
    total = sum(a.impressions or 0 for a in per_day.values())
    out["measured"] = total
    left = cfg.goal_days - elapsed
    need = max(0, cfg.goal_impressions - total)
    per = need / left if left > 0 else None
    out["statement"] = (
        f"{total:,} impressions measured on {len(per_day)} of {elapsed} days"
        + (" (incomplete)" if len(per_day) < elapsed else "")
        + (f"; {per:,.0f} a day needed for the remaining {left} days." if per is not None else ".")
    )
    return out
