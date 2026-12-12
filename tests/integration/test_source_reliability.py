"""Phase 2.4.1: feed redirects, arXiv RSS, independent source status, bounded retries.

Everything here is simulated (mock transport). Real fetches are reported separately.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from test_daily_operations import make_rt

from lgo.api.app import create_app
from lgo.core.config import REPO_ROOT
from lgo.core.time import utcnow
from lgo.db.models import Source, SourceFetch, SourceItem
from lgo.research import sources as src_mod
from lgo.research.enrich import ArticleFetcher
from lgo.research.fetch import MAX_BYTES, FetchFailedError, FetchRefusedError, SafeFetcher
from lgo.research.sources import (
    Ingestor,
    IngestReport,
    SourceConfig,
    SourcesFile,
    cooldown,
    ingest_all,
    load_sources,
    parse_arxiv,
    parse_rss,
    source_health,
    whole_items,
)

PUBLIC = "93.184.216.34"
CONFIG = REPO_ROOT / "config" / "sources.yaml"


def rss_item(n: int, kind: str = "new", version: int = 1) -> str:
    return (
        f"<item><title>Paper {n}</title><link>https://arxiv.org/abs/2612.0000{n}</link>"
        f"<description>arXiv:2612.0000{n}v{version} Announce Type: {kind} \nAbstract: Body {n}.</description>"
        f'<guid isPermaLink="false">oai:arXiv.org:2612.0000{n}v{version}</guid>'
        "<pubDate>Wed, 02 Dec 2026 00:00:00 -0500</pubDate>"
        f"<arxiv:announce_type>{kind}</arxiv:announce_type></item>"
    )


def arxiv_rss(*items: str) -> bytes:
    return (
        '<rss xmlns:arxiv="http://arxiv.org/schemas/atom" version="2.0"><channel><title>t</title>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


GH = b"""<rss version="2.0"><channel><item><title>Old post</title>
<link>https://blog.github.com/changelog/old/</link><guid>https://github.blog/changelog/old</guid>
<pubDate>Tue, 01 Dec 2026 22:10:45 +0000</pubDate><description>d</description></item></channel></rss>"""


def route(req: httpx.Request) -> httpx.Response:
    """All three sources healthy; GitHub redirects as it really does."""
    host, path = req.headers["host"], req.url.path
    if host == "github.blog":
        return httpx.Response(301, headers={"location": f"https://blog.github.com{path}"})
    if host == "blog.github.com":
        return httpx.Response(200, content=GH)
    if host == "rss.arxiv.org":
        return httpx.Response(200, content=arxiv_rss(rss_item(1), rss_item(2)))
    if path.endswith("topstories.json"):
        return httpx.Response(200, json=[1, 2])
    n = int(path.rsplit("/", 1)[1].split(".")[0])
    return httpx.Response(
        200, json={"id": n, "type": "story", "title": f"HN {n}", "time": 1796000000}
    )


def ingestor(
    sf: sessionmaker[Session], handler, cfg: SourcesFile, waits: list[float] | None = None
) -> Ingestor:
    safe = SafeFetcher(
        cfg.allowed_hosts(), resolver=lambda _h: [PUBLIC], transport=httpx.MockTransport(handler)
    )
    return Ingestor(sf, safe, sleep=(waits if waits is not None else []).append)


def by_key(reports: list[IngestReport]) -> dict[str, IngestReport]:
    return {r.source: r for r in reports}


def only(cfg: SourcesFile, key: str) -> SourceConfig:
    return next(s for s in cfg.sources if s.key == key)


# --- allowlist and redirects ---------------------------------------------------------


def test_allowlist_holds_exactly_the_needed_hosts() -> None:
    cfg = load_sources(CONFIG)
    assert cfg.allowed_hosts() == {
        "hacker-news.firebaseio.com",
        "rss.arxiv.org",
        "github.blog",
        "blog.github.com",
    }


@pytest.mark.parametrize(
    "host",
    [
        "*.github.com",
        "github",
        "127.0.0.1",
        "x.com",
        "api.twitter.com",
        "a b.com",
        "https://a.com",
        "a.com:8443",
    ],
)
def test_redirect_hosts_must_be_exact_names(host: str) -> None:
    with pytest.raises(ValidationError):
        SourceConfig.model_validate(
            {
                "key": "gh",
                "kind": "rss",
                "name": "GH",
                "url": "https://github.blog/f",
                "redirect_hosts": [host],
            }
        )


def test_github_redirect_chain_is_followed_pinned_and_hostname_checked() -> None:
    seen: list[tuple[str, str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.host, req.headers["host"], req.extensions["sni_hostname"]))
        return route(req)

    safe = SafeFetcher(
        load_sources(CONFIG).allowed_hosts(),
        resolver=lambda _h: [PUBLIC],
        transport=httpx.MockTransport(handler),
    )
    res = safe.get("https://github.blog/changelog/feed/")
    assert res.final_url == "https://blog.github.com/changelog/feed/"
    assert seen == [
        (PUBLIC, "github.blog", "github.blog"),
        (PUBLIC, "blog.github.com", "blog.github.com"),
    ]


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.github.com/changelog/feed/",
        "https://blog.github.com.evil.example/",
        "https://github.com/changelog",
        "http://blog.github.com/changelog/feed/",
        "https://blog.github.com:8443/changelog/feed/",
        "https://user@blog.github.com/",
        "https://169.254.169.254/latest/meta-data",
    ],
)
def test_other_redirect_targets_stay_refused(target: str) -> None:
    safe = SafeFetcher(
        load_sources(CONFIG).allowed_hosts(),
        resolver=lambda _h: [PUBLIC],
        transport=httpx.MockTransport(lambda r: httpx.Response(301, headers={"location": target})),
    )
    with pytest.raises(FetchRefusedError):
        safe.get("https://github.blog/changelog/feed/")


def test_redirect_host_resolving_to_a_private_address_is_refused() -> None:
    safe = SafeFetcher(
        load_sources(CONFIG).allowed_hosts(),
        resolver=lambda h: ["10.0.0.5"] if h == "blog.github.com" else [PUBLIC],
        transport=httpx.MockTransport(route),
    )
    with pytest.raises(FetchRefusedError, match="non-public"):
        safe.get("https://github.blog/changelog/feed/")


# --- arXiv ---------------------------------------------------------------------------


def test_arxiv_uses_the_official_feed_and_parses_it() -> None:
    assert str(only(load_sources(CONFIG), "arxiv_ai").url) == "https://rss.arxiv.org/rss/cs.AI"
    items = parse_arxiv(arxiv_rss(rss_item(1), rss_item(2, "replace", 3), rss_item(3, "cross")))
    assert [i.title for i in items] == ["Paper 1", "Paper 3"]  # replacements left out
    assert items[0].text == "Paper 1\nBody 1."
    assert items[0].external_id == "http://arxiv.org/abs/2612.00001v1"
    assert items[0].url == "https://arxiv.org/abs/2612.00001"
    assert items[0].published_at is not None
    assert parse_arxiv(arxiv_rss()) == []  # weekends: an empty feed is fine


def test_non_feed_responses_are_errors() -> None:
    for parse in (parse_arxiv, parse_rss):
        with pytest.raises(ValueError, match="not a feed"):
            parse(b"<html><body>blocked</body></html>")


def test_oversized_feed_is_capped_and_cut_to_whole_items(session_factory) -> None:
    pad = "x" * (MAX_BYTES // 2)
    big = arxiv_rss(
        rss_item(1),
        rss_item(2),
        f"<item><title>{pad}</title></item>",
        f"<item><title>{pad}</title></item>",
    )
    assert len(big) > MAX_BYTES
    cfg = load_sources(CONFIG)
    sc = only(cfg, "arxiv_ai")
    ing = ingestor(session_factory, lambda r: httpx.Response(200, content=big), cfg)
    rep = ing.ingest(sc, ing.sync_sources(cfg)["arxiv_ai"])
    assert rep.status == "ok" and rep.truncated and rep.added == 2
    with session_factory() as s:
        assert s.scalar(select(func.max(SourceFetch.bytes))) == MAX_BYTES  # cap not raised
    with pytest.raises(ValueError, match="cut off"):
        whole_items(b"<rss><channel>")


def test_paper_known_from_the_api_is_not_added_again(session_factory) -> None:
    cfg = load_sources(CONFIG)
    with session_factory() as s:
        old = Source(
            kind="arxiv", name="arXiv cs.AI latest", url="https://export.arxiv.org/api/query?x=1"
        )
        s.add(old)
        s.flush()
        s.add(
            SourceItem(
                source_id=old.id,
                external_id="http://arxiv.org/abs/2612.00001v2",
                text="Paper 1",
                content_hash="h",
            )
        )
        s.commit()
        old_id = old.id
    ing = ingestor(session_factory, route, cfg)
    ids = ing.sync_sources(cfg)
    assert ids["arxiv_ai"] == old_id  # same source at its new address
    rep = ing.ingest(only(cfg, "arxiv_ai"), old_id)
    assert (rep.added, rep.duplicates) == (1, 1)


# --- resilience ----------------------------------------------------------------------


def failing(host: str, status: int = 403):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(status) if req.headers["host"] == host else route(req)

    return handler


def test_http_403_is_recorded_not_retried_and_does_not_stop_others(session_factory) -> None:
    cfg, waits = load_sources(CONFIG), []
    reps = by_key(ingest_all(ingestor(session_factory, failing("rss.arxiv.org"), cfg, waits), cfg))
    assert reps["arxiv_ai"].status == "failed" and reps["arxiv_ai"].http_status == 403
    assert reps["arxiv_ai"].attempts == 1 and waits == []
    assert reps["hacker_news"].added == 2 and reps["github_changelog"].added == 1
    health = {h["key"]: h for h in source_health(session_factory, cfg)}
    assert [health[k]["status"] for k in ("hacker_news", "arxiv_ai", "github_changelog")] == [
        "ok",
        "failed",
        "ok",
    ]
    assert "HTTP 403" in health["arxiv_ai"]["error"] and health["arxiv_ai"]["retry_after"]
    assert health["github_changelog"]["final_url"] == "https://blog.github.com/changelog/feed/"
    with session_factory() as s:
        row = s.scalar(select(SourceFetch).where(SourceFetch.status_code == 403))
        assert row is not None and row.error_kind == "http_403"


def test_transient_errors_retry_once_then_stop(session_factory) -> None:
    cfg, waits, calls = load_sources(CONFIG), [], []

    def flaky(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(502) if len(calls) == 1 else route(req)

    sc = only(cfg, "arxiv_ai")
    ing = ingestor(session_factory, flaky, cfg, waits)
    rep = ing.ingest(sc, ing.sync_sources(cfg)["arxiv_ai"])
    assert rep.status == "ok" and rep.attempts == 2 and waits == [src_mod.RETRY_WAIT_S]

    down = ingestor(session_factory, failing("rss.arxiv.org", 502), cfg, waits)
    rep = down.ingest(sc, down.sync_sources(cfg)["arxiv_ai"], force=True)
    assert rep.status == "failed" and rep.attempts == src_mod.MAX_ATTEMPTS


@pytest.mark.parametrize("status", [429, 503])
def test_throttling_answers_are_not_retried_in_the_same_run(session_factory, status: int) -> None:
    cfg = load_sources(CONFIG)
    ing = ingestor(session_factory, failing("rss.arxiv.org", status), cfg)
    assert ing.ingest(only(cfg, "arxiv_ai"), ing.sync_sources(cfg)["arxiv_ai"]).attempts == 1


def test_failed_source_waits_before_the_next_run_tries_it(session_factory, monkeypatch) -> None:
    cfg, calls = load_sources(CONFIG), []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.headers["host"])
        return httpx.Response(403)

    sc = only(cfg, "arxiv_ai")
    ing = ingestor(session_factory, handler, cfg)
    sid = ing.sync_sources(cfg)["arxiv_ai"]
    ing.ingest(sc, sid)
    assert ing.ingest(sc, sid).status == "waiting" and len(calls) == 1
    later = utcnow() + timedelta(hours=21)  # the next daily run always tries again
    monkeypatch.setattr(src_mod, "utcnow", lambda: later)
    assert ing.ingest(sc, sid).status == "failed" and len(calls) == 2
    assert source_health(session_factory, cfg)[1]["failures"] == 2


def test_cooldown_is_bounded() -> None:
    assert cooldown(1, True, 43200) == timedelta(minutes=30)
    assert cooldown(1, False, 43200) == timedelta(hours=12)
    assert cooldown(99, False, 10**7) == src_mod.MAX_COOLDOWN < timedelta(days=1)


def test_unexpected_parser_crash_is_contained(session_factory, monkeypatch) -> None:
    def boom(_body: bytes) -> list:
        raise KeyError("surprise")

    monkeypatch.setattr(src_mod, "parse_arxiv", boom)
    cfg = load_sources(CONFIG)
    reps = by_key(ingest_all(ingestor(session_factory, route, cfg), cfg))
    assert reps["arxiv_ai"].status == "failed" and reps["github_changelog"].status == "ok"


def test_one_bad_hacker_news_item_gives_partial_status(session_factory) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if req.url.path.endswith("/1.json") else route(req)

    cfg = load_sources(CONFIG)
    ing = ingestor(session_factory, handler, cfg)
    rep = ing.ingest(only(cfg, "hacker_news"), ing.sync_sources(cfg)["hacker_news"])
    assert rep.status == "partial" and rep.added == 1 and rep.item_errors == 1


def test_hacker_news_outage_stops_after_three_items(session_factory) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("topstories.json"):
            return httpx.Response(200, json=list(range(1, 13)))
        return httpx.Response(404)

    cfg = load_sources(CONFIG)
    ing = ingestor(session_factory, handler, cfg)
    rep = ing.ingest(only(cfg, "hacker_news"), ing.sync_sources(cfg)["hacker_news"])
    assert rep.status == "failed" and rep.attempts == 4


def test_repeated_runs_add_no_duplicates(session_factory) -> None:
    cfg = load_sources(CONFIG)
    ing = ingestor(session_factory, route, cfg)
    ingest_all(ing, cfg)
    again = ingest_all(ing, cfg, force=True)
    assert [r.added for r in again] == [0, 0, 0] and [r.duplicates for r in again] == [2, 2, 1]
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(SourceItem)) == 5


def test_stop_switch_is_not_counted_as_a_source_failure(session_factory) -> None:
    cfg = load_sources(CONFIG)
    off = SafeFetcher(cfg.allowed_hosts(), enabled=lambda: False)
    reps = ingest_all(Ingestor(session_factory, off), cfg)
    assert {r.status for r in reps} == {"disabled"}
    assert {h["status"] for h in source_health(session_factory, cfg)} == {"not tried yet"}


def test_connection_lost_while_reading_is_a_normal_failure() -> None:
    class Broken(httpx.SyncByteStream):
        def __iter__(self):
            yield b"partial"
            raise httpx.ReadError("reset")

    safe = SafeFetcher(
        frozenset({"github.blog"}),
        resolver=lambda _h: [PUBLIC],
        transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Broken())),
    )
    with pytest.raises(FetchFailedError, match="reading") as e:
        safe.get("https://github.blog/a")
    assert e.value.transient


def test_article_fetch_honours_crawl_delay() -> None:
    waits: list[float] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 15\n")
        return httpx.Response(200, text="<p>short</p>", headers={"content-type": "text/html"})

    safe = SafeFetcher(
        frozenset({"arxiv.org"}),
        resolver=lambda _h: [PUBLIC],
        transport=httpx.MockTransport(handler),
    )
    art = ArticleFetcher(safe, ["arxiv.org"], sleep=waits.append, clock=lambda: 100.0)
    art.fetch("https://arxiv.org/abs/1")
    art.fetch("https://arxiv.org/abs/2")
    assert waits == [15.0]


def test_failed_source_is_visible_on_both_pages(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    ing = ingestor(rt.sf, lambda r: httpx.Response(403), rt.sources)
    ingest_all(ing, rt.sources)
    client = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    for page in ("/ops", "/research"):
        text = client.get(page).text
        assert "arXiv test feed" in text and "HTTP 403" in text and "Failures in a row: 1" in text
    assert datetime.fromisoformat(source_health(rt.sf, rt.sources)[0]["retry_after"])
