"""Research enrichment: original articles, duplicate stories, signals and ranking.

All deterministic except the network fetch, which goes through SafeFetcher with its own
allowlist (config: sources.yaml → article_fetch). robots.txt is checked before any article
request; when it cannot be read reliably, the article is skipped (conservative).
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.parse import urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import ensure_utc, utcnow
from lgo.db.models import Niche, Source, SourceItem, SourceItemMeta
from lgo.research.evidence import evidence_level, is_abstract_page
from lgo.research.fetch import USER_AGENT, FetchFailedError, FetchRefusedError, SafeFetcher
from lgo.research.sources import SourcesFile
from lgo.research.text import extract_article, title_similarity, title_tokens, words

ARTICLE_MIN_CHARS = 400
MAX_CRAWL_DELAY_S = 30.0
DUPLICATE_SIMILARITY = 0.6
DUPLICATE_WINDOW = timedelta(days=7)
TIMELINESS_HALF_LIFE_H = 36.0
EVIDENCE_SCORE = {"headline": 0.2, "summary": 0.6, "article": 1.0}

_RELEASE = re.compile(
    r"\b(releas\w*|launch\w*|announc\w*|introduc\w*|now available|generally available|\bGA\b|v\d+(\.\d+)+|preview|deprecat\w*|update[sd]?)\b",
    re.I,
)
_TOOL = re.compile(
    r"\b(show hn|open[- ]source|library|framework|tool|cli|sdk|plugin|extension)\b", re.I
)
_DISCUSS = re.compile(r"\b(ask hn|why|should|debate|opinion)\b", re.I)


def signal_for(title: str, text: str, category: str | None) -> str:
    if category == "research_papers":
        return "research"
    if _RELEASE.search(title):
        return "release"
    if _TOOL.search(title):
        return "tool"
    if _DISCUSS.search(title):
        return "discussion"
    return "other"


def story_key(title: str) -> str:
    toks = sorted(title_tokens(title))[:10]
    return hashlib.sha1(" ".join(toks).encode()).hexdigest()[:16]  # noqa: S324 - grouping key, not security


def timeliness(published: datetime | None, fetched: datetime, now: datetime) -> float:
    ref = ensure_utc(published or fetched)
    hours = max(0.0, (ensure_utc(now) - ref).total_seconds() / 3600)
    return round(math.pow(0.5, hours / TIMELINESS_HALF_LIFE_H), 3)


def relevance(text: str, niches: list[Niche]) -> float:
    """Share of the best-matching niche's topics/keywords that appear in the text (0-1)."""
    have = set(words(text))
    best = 0.0
    for n in niches:
        terms = [t for t in (list(n.core_topics or []) + list(n.keywords or [])) if t]
        if not terms:
            continue
        hits = sum(1 for t in terms if set(words(t)) and set(words(t)) <= have)
        best = max(best, hits / min(len(terms), 6))
    return round(min(1.0, best), 3)


def _canonical(url: str | None) -> str | None:
    if not url:
        return None
    p = urlsplit(url)
    host = (p.hostname or "").lower().removeprefix("www.")
    return f"{host}{p.path.rstrip('/')}" if host else None


class ArticleFetcher:
    def __init__(
        self,
        fetcher: SafeFetcher,
        allowed_hosts: list[str],
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sleep, self._clock = sleep, clock
        self._last: dict[str, float] = {}
        self._fetcher = fetcher
        self._allowed = set(allowed_hosts)
        self._robots: dict[str, RobotFileParser | None] = {}

    def allowed_host(self, url: str) -> bool:
        return (urlsplit(url).hostname or "").lower() in self._allowed

    def robots_ok(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        if host not in self._robots:
            rp = RobotFileParser()
            try:
                res = self._fetcher.get(f"https://{host}/robots.txt")
                rp.parse(res.body.decode("utf-8", "replace").splitlines())
                self._robots[host] = rp
            except FetchFailedError as exc:
                # 404 means "no rules"; any other failure → be conservative and skip.
                self._robots[host] = RobotFileParser() if "HTTP 404" in str(exc) else None
                if self._robots[host] is not None:
                    self._robots[host].parse([])  # type: ignore[union-attr]
            except FetchRefusedError:
                self._robots[host] = None
        rp = self._robots[host]
        return bool(rp and rp.can_fetch(USER_AGENT, url))

    def _wait_turn(self, host: str) -> bool:
        """Honour robots.txt Crawl-delay. False when the delay is too long for one run."""
        rp = self._robots.get(host)
        delay = float(rp.crawl_delay(USER_AGENT) or 0) if rp else 0.0
        if delay > MAX_CRAWL_DELAY_S:
            return False
        last = self._last.get(host)
        if last is not None and delay:
            self._sleep(max(0.0, delay - (self._clock() - last)))
        self._last[host] = self._clock()
        return True

    def fetch(self, url: str) -> tuple[str | None, str]:
        """(article text or None, status note)."""
        parts = urlsplit(url)
        if parts.scheme == "http":
            url = urlunsplit(("https", parts.netloc, parts.path, parts.query, ""))
        if not self.allowed_host(url):
            return None, "host not on the article allowlist"
        if not self.robots_ok(url):
            return None, "robots.txt does not allow it (or could not be read)"
        if not self._wait_turn((urlsplit(url).hostname or "").lower()):
            return None, "robots.txt crawl delay is too long for one run"
        try:
            res = self._fetcher.get(url)
        except (FetchFailedError, FetchRefusedError) as exc:
            return None, f"fetch failed: {exc}"[:200]
        if "html" not in res.content_type and res.content_type:
            return None, f"not an HTML page ({res.content_type[:40]})"
        text, published, site = extract_article(res.body.decode("utf-8", "replace"))
        if len(text) < ARTICLE_MIN_CHARS:
            return None, "page had too little readable text"
        return (
            f"{text}\n[published: {published or 'unknown'}; publisher: {site or urlsplit(url).hostname}]",
            "fetched",
        )


def enrich(
    sf: sessionmaker[Session],
    sources: SourcesFile,
    fetcher: SafeFetcher | None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Create/refresh metadata for recent items. Returns counters for the run summary."""
    now = ensure_utc(now or utcnow())
    cutoff = (now - DUPLICATE_WINDOW).replace(tzinfo=None)
    cfg = sources.article_fetch
    articles = ArticleFetcher(fetcher, cfg.allowed_hosts) if (fetcher and cfg.enabled) else None
    categories = sources.categories_by_url()
    counts = {"items": 0, "articles": 0, "duplicates": 0}
    with sf() as s:
        niches = list(s.scalars(select(Niche).where(Niche.status == "active")))
        srcs = {x.id: x for x in s.scalars(select(Source))}
        items = list(
            s.scalars(
                select(SourceItem)
                .where(SourceItem.origin == "fetched", SourceItem.fetched_at >= cutoff)
                .order_by(SourceItem.fetched_at, SourceItem.id)
            )
        )
        metas = {
            m.item_id: m
            for m in s.scalars(
                select(SourceItemMeta).where(SourceItemMeta.item_id.in_([i.id for i in items]))
            )
        }
        fetched_now = 0
        seen: list[tuple[SourceItem, SourceItemMeta]] = []
        for it in items:
            src = srcs.get(it.source_id)
            category = categories.get(src.url or "", None) if src else None
            title = it.text.split("\n", 1)[0]
            meta = metas.get(it.id)
            if meta is None:
                meta = SourceItemMeta(
                    item_id=it.id,
                    evidence_level="headline",
                    story_key=story_key(title),
                    article_status="none",
                )
                s.add(meta)
                counts["items"] += 1
            link = it.url
            if (
                articles
                and meta.article_status == "none"
                and link
                # an abstract page adds nothing to an item that already carries the abstract
                and not (is_abstract_page(link) and evidence_level(it.text, None) != "headline")
                and fetched_now < cfg.max_per_run
                and (src is None or src.kind in ("hn", "rss", "arxiv"))
            ):
                text, note = articles.fetch(link)
                fetched_now += 1 if note not in ("host not on the article allowlist",) else 0
                meta.article_url = link[:500]
                meta.article_note = note[:200]
                if text:
                    meta.article_text = text
                    meta.article_status = "fetched"
                    counts["articles"] += 1
                else:
                    meta.article_status = (
                        "skipped" if "allowlist" in note or "robots" in note else "failed"
                    )
            meta.publisher = (
                (urlsplit(link).hostname or "").removeprefix("www.")
                if (src and src.kind == "hn" and link)
                else (src.name if src else None)
            )
            meta.published_at = it.published_at
            meta.evidence_level = evidence_level(it.text, meta.article_text, meta.article_url)
            meta.signal = signal_for(title, it.text, category)
            meta.relevance = relevance(it.text + " " + (meta.article_text or "")[:2000], niches)
            meta.timeliness = timeliness(it.published_at, it.fetched_at, now)
            meta.evidence_quality = EVIDENCE_SCORE[meta.evidence_level]
            meta.duplicate_of = None
            canon = _canonical(link)
            for prev, pmeta in seen:
                same_link = canon is not None and canon == _canonical(prev.url)
                if (
                    same_link
                    or pmeta.story_key == meta.story_key
                    or title_similarity(title, prev.text.split("\n", 1)[0]) >= DUPLICATE_SIMILARITY
                ):
                    # keep the copy with the stronger evidence as the primary
                    if (
                        meta.evidence_quality > pmeta.evidence_quality
                        and pmeta.duplicate_of is None
                    ):
                        pmeta.duplicate_of = it.id
                        pmeta.rank_score = 0.0
                    else:
                        meta.duplicate_of = pmeta.duplicate_of or prev.id
                    counts["duplicates"] += 1
                    break
            meta.rank_score = (
                0.0
                if meta.duplicate_of
                else round(
                    0.4 * meta.relevance + 0.3 * meta.timeliness + 0.3 * meta.evidence_quality, 3
                )
            )
            seen.append((it, meta))
        s.commit()
    return counts


def item_evidence(s: Session, item: SourceItem) -> str:
    """Evidence level of one item, computed from what is stored (never from a model)."""
    meta = s.scalar(select(SourceItemMeta).where(SourceItemMeta.item_id == item.id))
    if meta is None:
        return evidence_level(item.text, None)
    return evidence_level(item.text, meta.article_text, meta.article_url)


def source_text_for(s: Session, item: SourceItem, max_chars: int = 7000) -> str:
    """Item text plus the fetched article, if any. This is the evidence the writer may use."""
    meta = s.scalar(select(SourceItemMeta).where(SourceItemMeta.item_id == item.id))
    if meta and meta.article_text and is_abstract_page(meta.article_url):
        if evidence_level(item.text, None) == "headline":
            return (item.text + "\n\nABSTRACT PAGE:\n" + meta.article_text)[:max_chars]
        return item.text
    if meta and meta.article_text:
        return (item.text + "\n\nORIGINAL ARTICLE:\n" + meta.article_text)[:max_chars]
    return item.text
