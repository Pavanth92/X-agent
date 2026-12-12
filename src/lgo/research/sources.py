"""Approved research sources: config, parsers and ingestion into source_items.

Parsers are deterministic (no model). Fetched text is stored as untrusted data.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element

import yaml
from defusedxml import ElementTree as SafeET
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import utcnow
from lgo.db.models import AuditLog, Niche, Source, SourceFetch, SourceItem
from lgo.research.evidence import niche_relevance
from lgo.research.fetch import (
    DENYLIST_SUFFIXES,
    FetchDisabledError,
    FetchFailedError,
    FetchRefusedError,
    FetchResult,
    SafeFetcher,
)
from lgo.research.text import html_to_text, normalise_space

SourceKind = Literal["hn_top", "arxiv", "rss"]
MAX_ITEM_CHARS = 8_000
_HOSTNAME = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}")


class SourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    kind: SourceKind
    name: str = Field(min_length=2, max_length=120)
    url: HttpUrl
    tier: int = Field(default=3, ge=1, le=4)
    max_items: int = Field(default=10, ge=1, le=30)
    min_interval_s: int = Field(default=6 * 3600, ge=900)
    enabled: bool = True
    # Exact extra hosts this source's own URL may redirect to (no wildcards).
    redirect_hosts: list[str] = Field(default_factory=list, max_length=3)
    category: Literal[
        "official_announcements",
        "company_blogs_changelogs",
        "research_papers",
        "technology_news",
        "product_launches",
        "open_source",
        "tools_resources",
        "industry",
        "public_discussions",
    ] = "technology_news"

    @field_validator("redirect_hosts")
    @classmethod
    def _exact_hosts(cls, hosts: list[str]) -> list[str]:
        clean = [h.strip().lower() for h in hosts]
        for h in clean:
            if not _HOSTNAME.fullmatch(h):
                raise ValueError("redirect_hosts must be exact host names (no wildcards or IPs)")
            if any(h == d or h.endswith("." + d) for d in DENYLIST_SUFFIXES):
                raise ValueError("X/Twitter hosts can never be research sources")
        return clean

    @field_validator("url")
    @classmethod
    def _https_not_x(cls, url: HttpUrl) -> HttpUrl:
        host = (url.host or "").lower()
        if url.scheme != "https":
            raise ValueError("sources must use https")
        if any(host == d or host.endswith("." + d) for d in DENYLIST_SUFFIXES):
            raise ValueError("X/Twitter hosts can never be research sources")
        return url


class ArticleFetchConfig(BaseModel):
    """Fetching the original article behind an item (e.g. the page a Hacker News link points
    to). Only hosts listed here are fetched, robots.txt is honoured, and the same safe
    fetcher (https only, public IPs, redirect checks, size and time limits) is used."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    allowed_hosts: list[str] = Field(default_factory=list, max_length=50)
    max_per_run: int = Field(default=6, ge=0, le=30)

    @field_validator("allowed_hosts")
    @classmethod
    def _no_x(cls, hosts: list[str]) -> list[str]:
        clean = [h.strip().lower() for h in hosts if h.strip()]
        for h in clean:
            if any(h == d or h.endswith("." + d) for d in DENYLIST_SUFFIXES):
                raise ValueError("X/Twitter hosts can never be fetched")
        return clean


class SourcesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[SourceConfig]
    article_fetch: ArticleFetchConfig = ArticleFetchConfig()

    def categories_by_url(self) -> dict[str, str]:
        return {str(s.url): s.category for s in self.sources}

    def allowed_hosts(self) -> frozenset[str]:
        hosts: set[str] = set()
        for s in self.sources:
            if not s.enabled:
                continue
            hosts.add((s.url.host or "").lower())
            hosts.update(s.redirect_hosts)
            if s.kind == "hn_top":
                hosts.add("hacker-news.firebaseio.com")
        return frozenset(hosts)


class AutomationFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    automation_enabled: bool = False
    network_research_enabled: bool = False
    daily_draft_target: int = Field(default=13, ge=0, le=50)
    review_backlog_limit: int = Field(default=26, ge=0, le=200)
    candidates_per_topic: int = Field(default=5, ge=2, le=8)
    selected_per_topic: int = Field(default=2, ge=1, le=3)
    max_topics_per_run: int = Field(default=4, ge=1, le=10)
    min_score: float = Field(default=3.2, ge=1.0, le=5.0)


def load_sources(path: Path) -> SourcesFile:
    return SourcesFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_automation(path: Path) -> AutomationFile:
    if not path.exists():
        return AutomationFile()
    return AutomationFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def automation_on(path: Path) -> bool:
    """The stop switch, read fresh. A missing or unreadable file means stopped."""
    try:
        return load_automation(path).automation_enabled
    except (OSError, ValueError, yaml.YAMLError):
        return False


# --- parsed items -------------------------------------------------------------


@dataclass(frozen=True)
class ParsedItem:
    external_id: str
    title: str
    text: str
    url: str | None
    published_at: datetime | None


def _clip(text: str) -> str:
    return text[:MAX_ITEM_CHARS]


def _one_line(text: str) -> str:
    return " ".join(normalise_space(text).split())


_ATOM = "{http://www.w3.org/2005/Atom}"


def _find_text(el: Element, tag: str) -> str:
    child = el.find(tag)
    return (child.text or "") if child is not None else ""


def _feed_root(body: bytes) -> Element:
    root = SafeET.fromstring(body)
    if root.tag.rsplit("}", 1)[-1].lower() not in ("rss", "rdf", "feed"):
        raise ValueError(f"response is not a feed (root element <{root.tag[:40]}>)")
    return root


_ARXIV_NS = "{http://arxiv.org/schemas/atom}"
_ARXIV_ID = re.compile(r"(?:oai:arXiv\.org:|arxiv\.org/abs/)([\w.\-/]+?)(v\d+)?$", re.I)
_ARXIV_PREFIX = re.compile(r"^arXiv:\S+\s+Announce Type:\s*\S+\s*(?:Abstract:\s*)?", re.I)


def whole_items(body: bytes) -> bytes:
    """An RSS body cut off at the size cap, trimmed back to its last complete item."""
    end = body.rfind(b"</item>")
    if end < 0:
        raise ValueError("feed was cut off before its first complete item")
    return body[: end + len(b"</item>")] + b"</channel></rss>"


def parse_arxiv_rss(root: Element) -> list[ParsedItem]:
    """Official daily feed (rss.arxiv.org). Replacements of older papers are left out. Ids are
    written as the arXiv API writes them, so a paper known from the API is not added again."""
    items = []
    for item in root.iter("item"):
        if _find_text(item, f"{_ARXIV_NS}announce_type").strip() not in ("", "new", "cross"):
            continue
        title = _one_line(_find_text(item, "title"))
        link = _find_text(item, "link").strip()
        m = _ARXIV_ID.search(_find_text(item, "guid").strip()) or _ARXIV_ID.search(link)
        if not title or not m:
            continue
        summary = _ARXIV_PREFIX.sub("", normalise_space(_find_text(item, "description")))
        items.append(
            ParsedItem(
                external_id=f"http://arxiv.org/abs/{m.group(1)}{m.group(2) or ''}",
                title=title,
                text=_clip(f"{title}\n{summary}"),
                url=f"https://arxiv.org/abs/{m.group(1)}",
                published_at=_rfc822(_find_text(item, "pubDate").strip()),
            )
        )
    return items


def identity(kind: str, external_id: str) -> str:
    """Key used to recognise an item again. arXiv versions (v1, v2) are the same paper."""
    m = _ARXIV_ID.search(external_id) if kind == "arxiv" else None
    return f"arxiv:{m.group(1)}" if m else external_id


def parse_arxiv(body: bytes) -> list[ParsedItem]:
    root = _feed_root(body)
    if root.tag == "rss":
        return parse_arxiv_rss(root)
    items = []
    for entry in root.findall(f"{_ATOM}entry"):
        ext = _find_text(entry, f"{_ATOM}id").strip()
        title = _one_line(_find_text(entry, f"{_ATOM}title"))
        summary = normalise_space(_find_text(entry, f"{_ATOM}summary"))
        published = _find_text(entry, f"{_ATOM}published").strip()
        if not ext or not title:
            continue
        items.append(
            ParsedItem(
                external_id=ext,
                title=title,
                text=_clip(f"{title}\n{summary}"),
                url=ext,
                published_at=_iso(published),
            )
        )
    return items


def parse_rss(body: bytes) -> list[ParsedItem]:
    root = _feed_root(body)
    items = []
    for item in root.iter("item"):
        title = _one_line(_find_text(item, "title"))
        link = _find_text(item, "link").strip() or None
        guid = _find_text(item, "guid").strip() or link or title
        desc = html_to_text(_find_text(item, "description"))
        pub = _find_text(item, "pubDate").strip()
        if not title:
            continue
        items.append(
            ParsedItem(
                external_id=guid[:120],
                title=title,
                text=_clip(f"{title}\n{desc}"),
                url=link,
                published_at=_rfc822(pub),
            )
        )
    for entry in root.findall(f"{_ATOM}entry"):  # Atom feeds served at an RSS-style URL
        title = _one_line(_find_text(entry, f"{_ATOM}title"))
        ext = _find_text(entry, f"{_ATOM}id").strip() or title
        summary = html_to_text(
            _find_text(entry, f"{_ATOM}summary") or _find_text(entry, f"{_ATOM}content")
        )
        link_el = entry.find(f"{_ATOM}link")
        if title:
            items.append(
                ParsedItem(
                    external_id=ext[:120],
                    title=title,
                    text=_clip(f"{title}\n{summary}"),
                    url=link_el.get("href") if link_el is not None else None,
                    published_at=_iso(_find_text(entry, f"{_ATOM}updated")),
                )
            )
    return items


def parse_hn_item(body: bytes) -> ParsedItem | None:
    data = json.loads(body)
    if (
        not isinstance(data, dict)
        or data.get("type") != "story"
        or data.get("dead")
        or data.get("deleted")
    ):
        return None
    title = _one_line(str(data.get("title") or ""))
    if not title:
        return None
    text = html_to_text(str(data.get("text") or ""))
    ts = data.get("time")
    return ParsedItem(
        external_id=f"hn:{int(data['id'])}",
        title=title,
        text=_clip(f"{title}\n{text}".strip()),
        url=str(data.get("url") or f"https://news.ycombinator.com/item?id={int(data['id'])}"),
        published_at=datetime.fromtimestamp(int(ts), UTC) if isinstance(ts, int) else None,
    )


def _iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _rfc822(value: str) -> datetime | None:
    try:
        return parsedate_to_datetime(value).astimezone(UTC)
    except (TypeError, ValueError, IndexError):
        return None


# --- ingestion ------------------------------------------------------------------


@dataclass
class IngestReport:
    source: str
    fetched: int = 0
    added: int = 0
    skipped_recent: bool = False
    error: str | None = None
    status: str = "ok"  # ok | partial | failed | skipped | waiting | disabled
    parsed: int = 0
    duplicates: int = 0
    attempts: int = 0
    item_errors: int = 0
    http_status: int | None = None
    final_url: str | None = None
    newest_item: str | None = None
    truncated: bool = False


MAX_ATTEMPTS = 2  # per request and run, only for transient errors
RETRY_WAIT_S = 3.0  # also satisfies arXiv's one-request-per-3-seconds rule
MAX_COOLDOWN = timedelta(hours=20)  # under a day, so a daily run always tries again
HEALTH_ACTION = "source.fetch"


def cooldown(failures: int, transient: bool, min_interval_s: int) -> timedelta:
    """Wait before trying a failed source again: 30 min, doubling, capped. A refusal such as
    HTTP 403 also waits at least the source's normal interval."""
    wait = timedelta(minutes=30 * 2 ** min(max(failures - 1, 0), 6))
    if not transient:
        wait = max(wait, timedelta(seconds=min_interval_s))
    return min(wait, MAX_COOLDOWN)


def last_health(s: Session, key: str) -> dict | None:
    row = s.scalar(
        select(AuditLog)
        .where(AuditLog.action == HEALTH_ACTION, AuditLog.target == key)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(1)
    )
    return {**row.detail, "at": row.created_at} if row else None


def source_health(sf: sessionmaker[Session], cfg: SourcesFile) -> list[dict]:
    """One row per configured source for the dashboard (independent statuses)."""
    out = []
    with sf() as s:
        for sc in cfg.sources:
            d = last_health(s, sc.key)
            if d is not None and d.get("url") != str(sc.url):
                d = None  # recorded for an earlier address
            src = s.scalar(select(Source).where(Source.url == str(sc.url)))
            state = "off" if not sc.enabled else (d["status"] if d else "not tried yet")
            out.append(
                {
                    **(d or {}),
                    "key": sc.key,
                    "name": sc.name,
                    "url": str(sc.url),
                    "status": state,
                    "last_success": src.last_fetched_at if src else None,
                }
            )
    return out


def _naive(dt: datetime | None) -> datetime | None:
    return dt.astimezone(UTC).replace(tzinfo=None) if dt else None


class Ingestor:
    def __init__(
        self,
        sf: sessionmaker[Session],
        fetcher: SafeFetcher,
        *,
        job_id: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._sleep = sleep
        self._sf = sf
        self._fetcher = fetcher
        self._job_id = job_id

    def sync_sources(self, cfg: SourcesFile) -> dict[str, str]:
        """Make sure each configured source has a `sources` row. Returns key -> id."""
        ids: dict[str, str] = {}
        db_kind = {"hn_top": "hn", "arxiv": "arxiv", "rss": "rss"}
        with self._sf() as s:
            for sc in cfg.sources:
                row = s.scalar(select(Source).where(Source.url == str(sc.url)))
                if row is None:  # same source at a new address: keep its history
                    row = s.scalar(
                        select(Source).where(
                            Source.kind == db_kind[sc.kind], Source.name == sc.name
                        )
                    )
                    if row is not None:
                        row.url = str(sc.url)
                if row is None:
                    row = Source(
                        kind=db_kind[sc.kind], name=sc.name, url=str(sc.url), trust="untrusted"
                    )
                    s.add(row)
                row.name = sc.name
                row.enabled = sc.enabled
                row.tier = sc.tier
                row.min_interval_s = sc.min_interval_s
                s.flush()
                ids[sc.key] = row.id
            s.commit()
        return ids

    def _record_fetch(
        self,
        source_id: str,
        url: str,
        result: FetchResult | None,
        error: str | None,
        status_code: int | None = None,
        final_url: str | None = None,
    ) -> None:
        with self._sf() as s:
            s.add(
                SourceFetch(
                    source_id=source_id,
                    job_id=self._job_id,
                    url=url[:500],
                    final_url=result.final_url[:500] if result else (final_url or "")[:500] or None,
                    resolved_ip=result.resolved_ip if result else None,
                    status_code=result.status_code if result else status_code,
                    bytes=len(result.body) if result else None,
                    content_hash=hashlib.sha256(result.body).hexdigest() if result else None,
                    error_kind=error[:40] if error else None,
                    finished_at=utcnow().replace(tzinfo=None),
                )
            )
            s.commit()

    def _get(
        self, source_id: str, url: str, report: IngestReport, *, truncate: bool = False
    ) -> FetchResult:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            report.attempts += 1
            try:
                result = self._fetcher.get(url, truncate=truncate)
            except FetchFailedError as exc:
                self._record_fetch(
                    source_id,
                    url,
                    None,
                    f"http_{exc.status_code}" if exc.status_code else str(exc),
                    exc.status_code,
                    exc.final_url,
                )
                report.http_status, report.final_url = exc.status_code, exc.final_url or url
                if exc.transient and attempt < MAX_ATTEMPTS:
                    self._sleep(RETRY_WAIT_S)
                    continue
                raise
            except FetchRefusedError as exc:
                self._record_fetch(source_id, url, None, str(exc))
                raise
            self._record_fetch(source_id, url, result, None)
            report.http_status, report.final_url = result.status_code, result.final_url
            report.truncated = report.truncated or result.truncated
            return result
        raise AssertionError("unreachable")

    def _save_health(self, sc: SourceConfig, report: IngestReport, transient: bool) -> None:
        with self._sf() as s:
            prev = last_health(s, sc.key)
            same = prev is not None and prev.get("url") == str(sc.url)
            fails = (prev or {}).get("failures", 0) + 1 if same else 1
            if report.status != "failed":
                fails = 0
            retry = (
                utcnow().replace(tzinfo=None) + cooldown(fails, transient, sc.min_interval_s)
                if fails
                else None
            )
            s.add(
                AuditLog(
                    actor="system",
                    action=HEALTH_ACTION,
                    target=sc.key,
                    detail={
                        "url": str(sc.url),
                        "status": report.status,
                        "http_status": report.http_status,
                        "final_url": report.final_url,
                        "parsed": report.parsed,
                        "added": report.added,
                        "duplicates": report.duplicates,
                        "attempts": report.attempts,
                        "item_errors": report.item_errors,
                        "truncated": report.truncated,
                        "newest_item": report.newest_item,
                        "error": (report.error or "")[:300] or None,
                        "failures": fails,
                        "retry_after": retry.isoformat() if retry else None,
                    },
                )
            )
            s.commit()

    def ingest(self, sc: SourceConfig, source_id: str, *, force: bool = False) -> IngestReport:
        report = IngestReport(source=sc.key)
        now = utcnow().replace(tzinfo=None)
        with self._sf() as s:
            src = s.get(Source, source_id)
            assert src is not None
            last, kind = src.last_fetched_at, src.kind
            health = last_health(s, sc.key)
        if not force and last and now - last < timedelta(seconds=sc.min_interval_s):
            report.skipped_recent, report.status = True, "skipped"
            return report
        blocked = health if health and health.get("url") == str(sc.url) else {}
        retry_after = blocked.get("retry_after")
        if not force and retry_after and now < datetime.fromisoformat(retry_after):
            report.status = "waiting"
            report.error = f"waiting to retry after: {blocked.get('error')}"
            return report

        try:
            items = self._fetch_items(sc, source_id, report)
            self._store(source_id, kind, items, report)
        except FetchDisabledError as exc:
            report.status, report.error = "disabled", str(exc)
            return report
        except Exception as exc:  # one broken source must never stop the others
            report.status, report.error = "failed", f"{type(exc).__name__}: {exc}"
            self._save_health(sc, report, getattr(exc, "transient", False))
            return report
        report.status = "partial" if report.item_errors else "ok"
        self._save_health(sc, report, False)
        return report

    def _rank_papers(self, sc: SourceConfig, papers: list[ParsedItem]) -> list[ParsedItem]:
        """Papers that fit the active niches first; feed order only breaks ties."""
        with self._sf() as s:
            niches = [
                (list(n.core_topics or []) + list(n.keywords or []), list(n.excluded_topics or []))
                for n in s.scalars(select(Niche).where(Niche.status == "active"))
                if not n.source_keys or sc.key in n.source_keys
            ]
        if not niches:
            return papers
        scores = [niche_relevance(p.title, p.text.partition("\n")[2], niches) for p in papers]
        order = sorted(range(len(papers)), key=lambda i: (-scores[i], i))
        return [papers[i] for i in order]

    def _store(
        self, source_id: str, kind: str, items: list[ParsedItem], report: IngestReport
    ) -> None:
        report.fetched = len(items)
        newest = max((i.published_at for i in items if i.published_at), default=None)
        report.newest_item = newest.isoformat() if newest else None
        with self._sf() as s:
            known = {
                identity(kind, e)
                for e in s.scalars(
                    select(SourceItem.external_id).where(SourceItem.source_id == source_id)
                )
            }
            added = 0
            for it in items:
                key = identity(kind, it.external_id)
                if key in known:
                    report.duplicates += 1
                    continue
                s.add(
                    SourceItem(
                        source_id=source_id,
                        external_id=it.external_id,
                        url=(it.url or "")[:500] or None,
                        text=it.text,
                        published_at=_naive(it.published_at),
                        untrusted=True,
                        content_hash=hashlib.sha256(it.text.encode("utf-8")).hexdigest(),
                        origin="fetched",
                    )
                )
                known.add(key)
                added += 1
            src = s.get(Source, source_id)
            assert src is not None
            src.last_fetched_at = utcnow().replace(tzinfo=None)
            s.commit()
            report.added = added

    def _fetch_items(
        self, sc: SourceConfig, source_id: str, report: IngestReport
    ) -> list[ParsedItem]:
        url = str(sc.url)
        if sc.kind in ("arxiv", "rss"):
            res = self._get(source_id, url, report, truncate=sc.kind == "arxiv")
            body = whole_items(res.body) if res.truncated else res.body
            parsed = parse_arxiv(body) if sc.kind == "arxiv" else parse_rss(body)
            report.parsed = len(parsed)
            if sc.kind == "arxiv":
                parsed = self._rank_papers(sc, parsed)
            return parsed[: sc.max_items]
        # hn_top: list of ids, then one request per item
        listing = self._get(source_id, url, report)
        ids = json.loads(listing.body)
        if not isinstance(ids, list):
            raise ValueError("unexpected Hacker News response")
        base = f"https://{urlsplit(url).hostname}/v0/item/"
        out: list[ParsedItem] = []
        last_error: Exception | None = None
        in_a_row = 0
        for item_id in ids[: sc.max_items]:
            if not isinstance(item_id, int):
                continue
            try:
                parsed_item = parse_hn_item(
                    self._get(source_id, f"{base}{item_id}.json", report).body
                )
            except FetchDisabledError:
                raise
            except (FetchFailedError, FetchRefusedError, ValueError, KeyError, TypeError) as exc:
                report.item_errors += 1
                last_error, in_a_row = exc, in_a_row + 1
                if in_a_row >= 3:  # the service is down: stop asking
                    break
                continue
            in_a_row = 0
            if parsed_item:
                out.append(parsed_item)
        if last_error is not None:
            if not out:
                raise last_error
            report.error = f"{report.item_errors} item(s) failed, last: {last_error}"
        report.parsed = len(out)
        report.http_status, report.final_url = listing.status_code, listing.final_url
        return out


def ingest_all(
    ingestor: Ingestor,
    cfg: SourcesFile,
    *,
    force: bool = False,
    on_report: Callable[[IngestReport], None] | None = None,
) -> list[IngestReport]:
    ids = ingestor.sync_sources(cfg)
    reports = []
    for sc in cfg.sources:
        if not sc.enabled:
            continue
        rep = ingestor.ingest(sc, ids[sc.key], force=force)
        reports.append(rep)
        if on_report:
            on_report(rep)
    return reports
