"""Phase 2.4: scheduling, reliability, backup/restore, research enrichment, editor stage,
daily editorial plan, operations dashboard, stop switch and optimiser safeguard.

All of these run in-process with a temporary database. Windows Task Scheduler itself is NOT
exercised here (see docs/DAILY_OPERATIONS.md, "Real Windows checks"); the scheduler logic it
triggers (`lgo tick`) is. Every source item and draft is a SYNTHETIC fixture.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lgo.api.app import create_app
from lgo.api.security import CSRF_COOKIE
from lgo.content.editor import FactRecheck, Revision, assess
from lgo.core.config import REPO_ROOT, Settings
from lgo.core.time import IST
from lgo.db.migrate import downgrade_to, head_revision, upgrade_to, upgrade_to_head
from lgo.db.models import (
    PHASE24_TABLES,
    AuditLog,
    Claim,
    ClaimCheck,
    ContentPackage,
    DraftVersion,
    EditorialPlan,
    Job,
    Review,
    Schedule,
    Source,
    SourceItem,
    SourceItemMeta,
)
from lgo.ops import scheduler as sch
from lgo.ops.backup import BackupError, backup_db, restore_db, revision_of
from lgo.ops.planning import build_plan, ensure_daily_plan, plan_hint
from lgo.ops.switch import advice, set_automation
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import ContentPipelinePayload, JobKind, OptimisePayload
from lgo.providers.adapters.fake import FakeAdapter
from lgo.providers.adapters.ollama import OllamaAdapter
from lgo.research.enrich import ArticleFetcher, enrich, evidence_level, signal_for
from lgo.research.fetch import SafeFetcher
from lgo.research.sources import ArticleFetchConfig, SourcesFile
from lgo.research.text import extract_article, title_similarity
from lgo.runtime import Runtime, build_runtime
from lgo.schemas.llm import JsonSchema, LLMRequest
from lgo.strategy import engine

BODY = (
    "We show that a 4B parameter model reaches 92% of the accuracy of a 70B model on JSON extraction "
    "benchmarks while running on a laptop GPU. The method uses constrained decoding and a small "
    "validation set, and the authors release code under an open licence."
)
CLAIM = {"claim": "92% of a 70B model", "quote": "reaches 92% of the accuracy of a 70B model"}
GOOD = [
    {
        "text": "Small models are catching up on extraction: one paper reports a compact model at 92% of a far larger one's accuracy.",
        "format": "take",
        "claims": [CLAIM],
    },
    {
        "text": "Do you really need the biggest model to pull clean JSON out of text? New research says a compact one gets surprisingly close.",
        "format": "question",
        "claims": [],
    },
    {
        "text": "Laptop-class hardware is enough for serious structured extraction, according to this study of compact language models.",
        "format": "explainer",
        "claims": [],
    },
    {
        "text": "Cheaper extraction pipelines could shift how small teams budget for AI features over the coming months.",
        "format": "observation",
        "claims": [],
    },
    {
        "text": "Plot twist: the small model was doing the paperwork all along, and doing it nearly as well as its giant cousin.",
        "format": "humour",
        "claims": [],
    },
]
SOURCES_YAML = """
sources:
  - key: arxiv_test
    kind: arxiv
    name: arXiv test feed
    url: https://export.arxiv.org/api/query?search_query=cat:cs.AI
    tier: 1
    category: research_papers
    max_items: 20
    min_interval_s: 3600
"""


class Scripted:
    """Fake model. `edit` chooses the editor's behaviour: 'improve', 'add_number' or 'unchanged'."""

    def __init__(self, edit: str = "improve", recheck: str = "supported") -> None:
        self.edit, self.recheck = edit, recheck
        self.tasks: list[str] = []

    def __call__(self, req: LLMRequest, _schema: JsonSchema | None) -> str:
        self.tasks.append(req.task)
        if req.task == "topic_pick":
            return json.dumps(
                {"picks": [{"item": 1, "why": "builders care", "angle": "Small models are enough"}]}
            )
        if req.task == "plan_package":
            return json.dumps(
                {
                    "decision": "create",
                    "reason": "useful for builders",
                    "title": "Small models and extraction",
                    "format": "single_post",
                    "format_reason": "fits the material",
                    "pillar": "AI tools",
                    "objective": "education",
                    "why_it_matters": "Cheaper extraction for small teams",
                    "needs_asset": False,
                    "asset_kind": None,
                    "asset_reason": "",
                    "cta": "",
                }
            )
        if req.task == "draft_candidates":
            return json.dumps({"candidates": GOOD})
        if req.task == "judge_candidates":
            return json.dumps(
                {
                    "scores": [
                        {
                            "number": i,
                            "hook": 4,
                            "readability": 4,
                            "relevance": 4,
                            "factual": "supported",
                            "problem": "",
                        }
                        for i in range(1, 6)
                    ]
                }
            )
        if req.task == "edit_post":
            match = re.search(r"<post>\n(.*)\n</post>", req.messages[0].content, re.S)
            assert match is not None
            original = match.group(1)
            claims = [CLAIM] if "92%" in original else []
            if self.edit == "unchanged":
                text = original
            elif self.edit == "add_number":
                text = "Up 10x: " + original
            else:
                text = "Worth knowing: " + original
            return json.dumps({"text": text[:400], "claims": claims, "changes": "sharper opening"})
        if req.task == "recheck_revision":
            return json.dumps({"factual": self.recheck, "same_meaning": True, "problem": ""})
        if req.task == "editorial_plan":
            return json.dumps(
                {"summary": "A light day: one solid research post is enough.", "cautions": []}
            )
        raise AssertionError(req.task)


def atom(n: int) -> bytes:
    entries = "".join(
        f"<entry><id>http://arxiv.org/abs/synthetic.{i}</id><published>2026-11-30T18:00:00Z</published>"
        f"<title>Small models study {i}</title><summary>{BODY}</summary></entry>"
        for i in range(n)
    )
    return (
        f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()
    )


def make_rt(tmp_path: Path, scripted: Scripted | None = None) -> Runtime:
    """Runtime with the fake model on route content_fake and an UNREACHABLE Ollama
    (127.0.0.1:9) on route content, so nothing here can touch the real GPU."""
    cfg = tmp_path / "config"
    cfg.mkdir(exist_ok=True)
    providers = (REPO_ROOT / "config" / "providers.yaml").read_text(encoding="utf-8")
    (cfg / "providers.yaml").write_text(
        providers.replace("http://127.0.0.1:11434", "http://127.0.0.1:9"), encoding="utf-8"
    )
    shutil.copy(REPO_ROOT / "config" / "automation.yaml", cfg / "automation.yaml")
    (cfg / "sources.yaml").write_text(SOURCES_YAML, encoding="utf-8")
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=atom(6)))
    fetcher = SafeFetcher(
        frozenset({"export.arxiv.org"}), resolver=lambda _h: ["93.184.216.34"], transport=transport
    )
    return build_runtime(
        Settings(data_dir=tmp_path / "data", config_dir=cfg),
        adapters={
            "fake": FakeAdapter(scripted or Scripted()),
            "ollama": OllamaAdapter("http://127.0.0.1:9"),
        },
        fetcher=fetcher,
    )


def schedule(**kw: object) -> Schedule:
    base: dict[str, object] = {
        "name": sch.DAILY,
        "job_kind": "content_pipeline",
        "daily_at_ist": "07:00",
        "enabled": True,
        "days_of_week": ",".join(sch.DAYS),
        "last_slot": None,
    }
    base.update(kw)
    return Schedule(**base)


def ist(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=IST)


# --- scheduling and timezone (simulated clock) ---------------------------------------


def test_due_slot_uses_ist_not_utc() -> None:
    s = schedule()
    # 06:59 IST is 01:29 UTC: not yet due
    assert sch.due_slot(s, ist(2026, 12, 1, 6, 59).astimezone(UTC)) is None
    # 07:00 IST is 01:30 UTC on the same date
    assert sch.due_slot(s, datetime(2026, 12, 1, 1, 30, tzinfo=UTC)) == "2026-12-01"
    # 20:00 UTC on 30 Nov is 01:30 IST on 1 Dec: the IST date counts, and 07:00 has not passed
    assert sch.due_slot(s, datetime(2026, 11, 30, 20, 0, tzinfo=UTC)) is None
    # late evening IST still catches up the same day (laptop was asleep at 07:00)
    assert sch.due_slot(s, ist(2026, 12, 1, 22, 15)) == "2026-12-01"
    # already ran today
    assert sch.due_slot(schedule(last_slot="2026-12-01"), ist(2026, 12, 1, 22, 15)) is None
    # disabled
    assert sch.due_slot(schedule(enabled=False), ist(2026, 12, 1, 9)) is None


def test_days_of_week_and_next_run() -> None:
    tue = ist(2026, 12, 1, 9)  # 1 Dec 2026 is a Tuesday
    assert sch.DAYS[tue.weekday()] == "tue"
    weekdays = schedule(days_of_week="mon,wed,fri")
    assert sch.due_slot(weekdays, tue) is None
    assert sch.next_run(weekdays, tue) == ist(2026, 12, 2, 7)
    s = schedule(last_slot="2026-12-01")
    assert sch.next_run(s, tue) == ist(2026, 12, 2, 7)
    assert sch.next_run(schedule(), ist(2026, 12, 1, 6)) == ist(2026, 12, 1, 7)
    assert sch.next_run(schedule(enabled=False), tue) is None
    with pytest.raises(ValueError):
        sch.parse_days("mon,funday")
    with pytest.raises(ValueError):
        sch.parse_time("25:00")
    assert sch.parse_days("Fri, mon") == ["mon", "fri"]


def test_missed_days_are_listed_not_replayed() -> None:
    s = schedule(last_slot="2026-11-27", days_of_week="mon,tue,wed,thu,fri")
    # Fri 27 ran; Sat/Sun not scheduled; Mon 30 missed; today is Tue 1 Dec
    assert sch.missed_days(s, date(2026, 12, 1)) == ["2026-11-30"]
    assert sch.missed_days(schedule(), date(2026, 12, 1)) == []


# --- tick: duplicates, lock, stop switch, model unavailable ----------------------------


def test_tick_queues_once_per_day_and_respects_the_lock(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    sch.update_schedule(rt.sf, enabled=True, at="07:00", days="mon,tue,wed,thu,fri,sat,sun")
    now = ist(2026, 12, 1, 8).astimezone(UTC)
    r1 = sch.tick(rt, now, run_worker=False)
    r2 = sch.tick(rt, now + timedelta(minutes=30), run_worker=False)
    assert r1.queued and r2.queued is None
    with rt.sf() as s:
        keys = sorted(k for k in s.scalars(select(Job.idempotency_key)) if k)
        assert keys == ["daily:2026-12-01", "optimise:2026-12-01"]
        assert s.scalar(select(EditorialPlan).where(EditorialPlan.plan_date == "2026-12-01"))
    # same idempotency key from anywhere returns the same job
    again = jobs.enqueue(
        rt.sf,
        JobKind.CONTENT_PIPELINE,
        ContentPipelinePayload(),
        idempotency_key="daily:2026-12-01",
    )
    assert again == r1.queued
    # a second process holding the run lock makes the tick back off
    assert sch.acquire_lock(rt.sf, "other-process")
    assert sch.tick(rt, now + timedelta(days=1), run_worker=False).status == "busy"
    assert not sch.acquire_lock(rt.sf, "third-process")
    sch.release_lock(rt.sf, "other-process")
    assert sch.tick(rt, now + timedelta(days=1), run_worker=False).queued
    assert sch.lock_holder(rt.sf) is None  # released after the tick


def test_expired_lock_is_taken_over(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    assert sch.acquire_lock(rt.sf, "crashed", ttl=timedelta(seconds=-1))
    assert sch.acquire_lock(rt.sf, "fresh")


def test_stop_switch_pauses_tick_and_keeps_comments(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    sch.update_schedule(rt.sf, enabled=True)
    path = rt.settings.config_dir / "automation.yaml"
    set_automation(path, enabled=False)
    text = path.read_text(encoding="utf-8")
    assert "automation_enabled: false" in text and "# Global switches" in text
    assert "daily_draft_target: 13" in text
    res = sch.tick(rt, ist(2026, 12, 1, 9).astimezone(UTC))
    assert res.status == "paused"
    with rt.sf() as s:
        assert s.scalar(select(func.count()).select_from(Job)) == 0
        assert s.scalar(select(Schedule.last_status)) == "paused"
    set_automation(path, enabled=True)
    assert "automation_enabled: true" in path.read_text(encoding="utf-8")


def test_model_unavailable_is_retried_later_with_a_fix(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    sch.update_schedule(rt.sf, enabled=True)
    res = sch.tick(rt, ist(2026, 12, 1, 9).astimezone(UTC))
    assert res.status == "ran"
    with rt.sf() as s:
        job = s.scalar(select(Job).where(Job.idempotency_key == "daily:2026-12-01"))
        assert job is not None
        assert job.status == "queued" and job.attempts == 1  # will retry, not failed
        assert "Ollama" in (job.last_error or "")
        assert job.run_after >= datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=29)
        sched = s.scalar(select(Schedule))
        assert sched is not None and sched.last_status == "retrying"
        plan = s.scalar(select(EditorialPlan))
        assert plan is not None and (plan.rationale or "").startswith("Rule-based plan")
    assert "ollama serve" in advice(job.last_error)


def test_stale_job_is_recovered_by_the_next_worker(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    jid = jobs.enqueue(rt.sf, JobKind.OPTIMISE, OptimisePayload(reason="test"), max_attempts=2)
    leased = jobs.lease_next(rt.sf, "worker-that-died", lease=timedelta(seconds=-5))
    assert leased is not None and leased.id == jid
    assert [j.id for j in jobs.stale_jobs(rt.sf)] == [jid]
    r = rt.worker.run_once()
    assert r is not None and r.job_id == jid and r.status == "succeeded"
    assert jobs.stale_jobs(rt.sf) == []


def test_run_now_is_deduplicated_per_minute(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    assert sch.run_now(rt) == sch.run_now(rt)


# --- backup / restore and migration 0005 ---------------------------------------------


def test_backup_and_restore_round_trip(tmp_path: Path, db_path: Path) -> None:
    backups = tmp_path / "backups"
    snap = backup_db(db_path, backups, "manual")
    assert revision_of(snap) == head_revision()
    with sqlite3.connect(db_path) as c:
        c.execute("UPDATE schedules SET daily_at_ist='21:45'")
    safety = restore_db(snap, db_path, backups)
    with sqlite3.connect(db_path) as c:
        assert c.execute("SELECT daily_at_ist FROM schedules").fetchone()[0] == "07:00"
    with sqlite3.connect(safety) as c:  # the pre-restore copy holds the replaced state
        assert c.execute("SELECT daily_at_ist FROM schedules").fetchone()[0] == "21:45"


def test_restore_refuses_damaged_or_foreign_files(tmp_path: Path, db_path: Path) -> None:
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database" * 100)
    with pytest.raises((BackupError, sqlite3.DatabaseError)):
        restore_db(junk, db_path, tmp_path / "b")
    foreign = tmp_path / "foreign.db"
    with sqlite3.connect(foreign) as c:
        c.execute("CREATE TABLE t (x)")
    with pytest.raises(BackupError, match="not a Lokesh"):
        restore_db(foreign, db_path, tmp_path / "b")
    assert revision_of(db_path) == head_revision()  # live DB untouched


def test_upgrade_backs_up_first(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    upgrade_to(path, "0004")
    backup = upgrade_to_head(path, tmp_path / "backups")
    assert backup is not None and revision_of(backup) == "0004"
    assert revision_of(path) == head_revision()
    assert upgrade_to_head(path, tmp_path / "backups") is None  # already current: no copy


def test_migration_0005_seeds_disabled_schedule_and_downgrades(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    upgrade_to(path, "0004")
    upgrade_to(path, "0005")
    with sqlite3.connect(path) as c:
        row = c.execute(
            "SELECT name, daily_at_ist, enabled, days_of_week FROM schedules"
        ).fetchone()
        assert row == ("daily_content", "07:00", 0, "mon,tue,wed,thu,fri,sat,sun")
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    downgrade_to(path, "0004")
    with sqlite3.connect(path) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (PHASE24_TABLES & tables)
        assert "days_of_week" not in {r[1] for r in c.execute("PRAGMA table_info(schedules)")}
    upgrade_to(path, "0005")


def test_real_database_copy_upgrades_to_0005(tmp_path: Path) -> None:
    real = REPO_ROOT / "data" / "lgo.db"
    if not real.exists():
        pytest.skip("no local data/lgo.db")
    src = sqlite3.connect(f"file:{real.as_posix()}?mode=ro", uri=True)
    try:
        version = src.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        copy = tmp_path / "real-copy.db"
        dst = sqlite3.connect(copy)
        src.backup(dst)
        dst.close()
    finally:
        src.close()
    if version != "0004":
        pytest.skip(f"local database at {version}")
    tables = ("drafts", "niches", "approvals", "llm_calls", "content_packages", "source_items")
    with sqlite3.connect(copy) as c:
        before = {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    upgrade_to(copy, "0005")
    with sqlite3.connect(copy) as c:
        assert {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables} == before
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        # FTS triggers on source_items survive (the table is never batch-altered)
        triggers = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        assert any("source_items" in t for t in triggers)


# --- research: extraction, allowlist/robots, dedup, ranking --------------------------

ARTICLE_HTML = """<html><head>
<meta property="og:site_name" content="The GitHub Blog">
<meta property="article:published_time" content="2026-11-30T10:00:00Z">
<script>alert('x')</script></head><body>
<nav>Home Pricing Login Subscribe</nav>
<article><h1>Copilot ships a new code review agent</h1>
<p>{para} One.</p><p>Second point: {para}</p><p>Third point: {para}</p></article>
<footer>Cookie settings</footer></body></html>""".replace(
    "{para}",
    "The new agent reviews pull requests, explains the changes it suggests and runs the test suite before commenting. "
    "Teams can turn it on per repository and limit which branches it reviews.",
)


def test_extract_article_keeps_body_and_metadata() -> None:
    text, published, site = extract_article(ARTICLE_HTML)
    assert "reviews pull requests" in text
    assert "Pricing" not in text and "alert" not in text and "Cookie" not in text
    assert published == "2026-11-30T10:00:00Z" and site == "The GitHub Blog"


def article_fetcher(
    robots: str = "User-agent: *\nDisallow: /private\n",
) -> tuple[ArticleFetcher, list[str]]:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=robots, headers={"content-type": "text/plain"})
        return httpx.Response(
            200, text=ARTICLE_HTML, headers={"content-type": "text/html; charset=utf-8"}
        )

    safe = SafeFetcher(
        frozenset({"github.blog"}),
        resolver=lambda _h: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
    )
    return ArticleFetcher(safe, ["github.blog"]), seen


def test_article_fetch_honours_allowlist_and_robots() -> None:
    fetcher, seen = article_fetcher()
    text, note = fetcher.fetch("http://github.blog/changelog/agent")  # upgraded to https
    assert note == "fetched" and text and "publisher: The GitHub Blog" in text
    assert all(u.startswith("https://") for u in seen)
    assert fetcher.fetch("https://github.blog/private/post")[1].startswith("robots.txt")
    assert fetcher.fetch("https://example.com/post")[1] == "host not on the article allowlist"
    with pytest.raises(ValidationError):
        ArticleFetchConfig(enabled=True, allowed_hosts=["x.com"])
    with pytest.raises(ValidationError):
        ArticleFetchConfig(enabled=True, allowed_hosts=["mobile.twitter.com"])


def test_signal_and_evidence_levels() -> None:
    assert signal_for("Anything", "", "research_papers") == "research"
    assert evidence_level("Title only", None) == "headline"
    assert evidence_level("Title\n" + "x" * 130, None) == "summary"
    assert evidence_level("Title", "y" * 500) == "article"
    assert (
        title_similarity("OpenAI releases new coding model", "OpenAI releases a new coding model")
        >= 0.6
    )


def test_enrich_dedupes_and_ranks(tmp_path: Path, session_factory) -> None:
    sf = session_factory
    now = datetime.now(UTC)
    with sf() as s:
        src = Source(
            kind="rss", name="Synthetic feed", url="https://example.com/feed", enabled=True
        )
        s.add(src)
        s.flush()

        def item(ext: str, text: str, url: str) -> SourceItem:
            return SourceItem(
                source_id=src.id,
                external_id=ext,
                url=url,
                text=text,
                published_at=now.replace(tzinfo=None) - timedelta(hours=2),
                fetched_at=now.replace(tzinfo=None),
                content_hash=ext,
            )

        weak = item("a", "OpenAI releases new coding model", "https://example.com/a")
        strong = item(
            "b",
            "OpenAI releases a new coding model\n" + "Details of the release. " * 10,
            "https://example.org/b",
        )
        other = item("c", "Ask HN: why is my build slow", "https://example.net/c")
        s.add_all([weak, strong, other])
        s.commit()
        ids = (weak.id, strong.id, other.id)
    counts = enrich(sf, SourcesFile(sources=[]), None, now)
    assert counts == {"items": 3, "articles": 0, "duplicates": 1}
    with sf() as s:
        metas = {m.item_id: m for m in s.scalars(select(SourceItemMeta))}
    w, st, o = (metas[i] for i in ids)
    assert w.duplicate_of == st.item_id and w.rank_score == 0.0  # stronger evidence kept
    assert st.duplicate_of is None and st.evidence_level == "summary" and st.rank_score > 0
    assert o.signal == "discussion" and o.duplicate_of is None
    assert enrich(sf, SourcesFile(sources=[]), None, now)["items"] == 0  # idempotent


# --- editor stage --------------------------------------------------------------------


def rev(text: str, claims: list[dict] | None = None) -> Revision:
    return Revision.model_validate({"text": text, "claims": claims or [], "changes": "tightened"})


OK = FactRecheck(factual="supported", same_meaning=True)


def test_assess_rejects_unsafe_revisions() -> None:
    original = GOOD[2]["text"]
    assert assess(rev(original), original, BODY, [], OK).reasons == ["no change suggested"]
    assert assess(rev("Worth knowing: " + original), original, BODY, [], OK).accepted
    added = assess(rev("Up 10x: " + original), original, BODY, [], OK)
    assert not added.accepted and any("introduced numbers" in r for r in added.reasons)
    generic = assess(rev("In today's fast-paced world, " + original), original, BODY, [], OK)
    assert not generic.accepted
    unsupported = assess(
        rev("Worth knowing: " + original),
        original,
        BODY,
        [],
        FactRecheck(factual="unsupported", same_meaning=True),
    )
    assert not unsupported.accepted
    drift = assess(
        rev("Worth knowing: " + original),
        original,
        BODY,
        [],
        FactRecheck(factual="supported", same_meaning=False),
    )
    assert not drift.accepted and "re-check: meaning changed" in drift.reasons
    first_person = assess(rev("I tested this myself: " + original), original, BODY, [], OK)
    assert not first_person.accepted
    assert not assess(rev("Worth knowing: " + original), original, BODY, [], None).accepted


def run_content(rt: Runtime) -> None:
    jobs.enqueue(
        rt.sf,
        JobKind.CONTENT_PIPELINE,
        ContentPipelinePayload(route="content_fake", packages=True, max_topics=1),
    )
    r = rt.worker.run_once()
    assert r is not None and r.status == "succeeded", r


def latest_text(s: Session) -> str:
    pkg = s.scalar(select(ContentPackage))
    assert pkg is not None and pkg.primary_draft_id
    v = s.scalar(
        select(DraftVersion)
        .where(DraftVersion.draft_id == pkg.primary_draft_id)
        .order_by(DraftVersion.seq.desc())
        .limit(1)
    )
    assert v is not None
    return v.text


def test_editor_revision_is_kept_with_history_and_rechecked(tmp_path: Path) -> None:
    scripted = Scripted(edit="improve")
    rt = make_rt(tmp_path, scripted)
    run_content(rt)
    assert "edit_post" in scripted.tasks and "recheck_revision" in scripted.tasks
    with rt.sf() as s:
        v2s = list(s.scalars(select(DraftVersion).where(DraftVersion.seq == 2)))
        assert v2s and all(
            v.author == "agent:editor" and v.text.startswith("Worth knowing") for v in v2s
        )
        for v in v2s:
            v1 = s.get(DraftVersion, v.parent_id)
            assert v1 is not None and v1.seq == 1 and not v1.text.startswith("Worth knowing")
            assert s.scalar(
                select(Review).where(Review.version_id == v.id, Review.reviewer == "editor")
            )
            for claim in s.scalars(select(Claim).where(Claim.version_id == v.id)):
                check = s.scalar(select(ClaimCheck).where(ClaimCheck.claim_id == claim.id))
                assert check is not None and check.verdict == "supported"
        assert latest_text(s).startswith("Worth knowing")  # the package's post is the edit
    client = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    page = client.get("/review").text
    assert "Edited by the editor stage" in page and "Worth knowing" in page


def test_editor_revision_with_new_number_is_rejected_and_original_kept(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted(edit="add_number"))
    run_content(rt)
    with rt.sf() as s:
        assert (
            s.scalar(select(func.count()).select_from(DraftVersion).where(DraftVersion.seq == 2))
            == 0
        )
        fails = list(
            s.scalars(select(Review).where(Review.reviewer == "editor", Review.verdict == "fail"))
        )
        assert fails and all("introduced numbers" in (r.reasons or "") for r in fails)
        assert all(
            (r.scores or {}).get("rejected_revision", "").startswith("Up 10x") for r in fails
        )
        assert not latest_text(s).startswith("Up 10x")
    client = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    assert "Editor revision rejected" in client.get("/review").text


def test_editor_rejects_when_fact_recheck_fails(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted(edit="improve", recheck="unsupported"))
    run_content(rt)
    with rt.sf() as s:
        assert (
            s.scalar(select(func.count()).select_from(DraftVersion).where(DraftVersion.seq == 2))
            == 0
        )
        assert s.scalar(select(Review).where(Review.reviewer == "editor", Review.verdict == "fail"))


# --- editorial plan ------------------------------------------------------------------


def test_plan_has_no_quota_and_is_written_once_per_day(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    plan = build_plan(rt)
    assert plan["recommended_pieces"] == 0 and plan["light_day"] is True  # nothing worth posting
    assert plan["recommended_pieces"] <= plan["daily_capacity_left"]
    pid = ensure_daily_plan(rt, "2026-12-01", route="content_fake")
    assert ensure_daily_plan(rt, "2026-12-01", route="content_fake") == pid
    with rt.sf() as s:
        row = s.get(EditorialPlan, pid)
        assert row is not None and "light day" in (row.rationale or "").lower()
    assert plan_hint(rt.sf, "2026-12-01") == ""  # no mix to suggest


def test_plan_does_not_count_near_duplicate_stories(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    run_content(rt)  # 6 synthetic items, all the same story ("Small models study N")
    with rt.sf() as s:
        metas = list(s.scalars(select(SourceItemMeta)))
        assert len(metas) == 6
        assert sum(1 for m in metas if m.duplicate_of is None) == 1
    plan = build_plan(rt)
    # the one primary story was used for today's package, its duplicates are not opportunities
    assert plan["opportunities_considered"] == 0 and plan["recommended_pieces"] == 0


# --- optimiser safeguard -------------------------------------------------------------


def test_repeated_optimiser_runs_change_nothing_without_new_reviews(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    for _ in range(5):
        res = engine.optimise(rt.sf)
        assert not res.changed and res.version == 1
    with rt.sf() as s:
        n = s.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "strategy.no_change")
        )
    assert n == 5


# --- operations dashboard ------------------------------------------------------------


def test_ops_page_and_controls(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    client = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    page = client.get("/ops")
    assert page.status_code == 200
    assert "Daily operations" in page.text and "next scheduled run" in page.text
    assert "Ollama is not reachable" in page.text
    token = client.cookies.get(CSRF_COOKIE)
    assert client.post("/ops/schedule", data={"enabled": "on", "at": "06:30"}).status_code == 403
    r = client.post(
        "/ops/schedule",
        data={"csrf_token": token, "enabled": "on", "at": "06:30", "days": ["mon", "fri"]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    s = sch.get_schedule(rt.sf)
    assert s.enabled and s.daily_at_ist == "06:30" and s.days_of_week == "mon,fri"
    bad = client.post(
        "/ops/schedule", data={"csrf_token": token, "at": "99:99"}, follow_redirects=False
    )
    assert bad.status_code == 422
    r = client.post(
        "/ops/stop-switch", data={"csrf_token": token, "state": "off"}, follow_redirects=False
    )
    assert r.status_code == 303
    assert "STOPPED" in client.get("/ops").text
    # a failed job shows its error, a fix, and can be retried
    jid = jobs.enqueue(rt.sf, JobKind.OPTIMISE, OptimisePayload(), max_attempts=1)
    leased = jobs.lease_next(rt.sf, "w")
    assert leased is not None
    jobs.fail(rt.sf, jid, "w", "Local model server (Ollama) is not running.", retry_in=timedelta(0))
    page = client.get("/ops").text
    assert "How to fix" in page and "ollama serve" in page
    assert (
        client.post(
            f"/ops/jobs/{jid}/retry", data={"csrf_token": token}, follow_redirects=False
        ).status_code
        == 303
    )
    with rt.sf() as s2:
        job = s2.get(Job, jid)
        assert job is not None and job.status == "queued" and job.attempts == 0


def test_ops_counts_match_the_plan_definition_and_are_labelled(tmp_path: Path) -> None:
    from lgo.api.ops_routes import ops_context
    from lgo.experiments.niches import today_ist
    from lgo.ops.planning import narrative_facts, open_opportunity_counts

    rt = make_rt(tmp_path)
    run_content(rt)
    plan = build_plan(rt)
    opp = open_opportunity_counts(rt.sf)
    assert opp["strong"] == plan["strong_opportunities"]
    assert opp["open"] == plan["opportunities_considered"]
    ctx = ops_context(rt)
    rows = {label: (value, how) for label, value, how in ctx["counts"]}
    assert rows["Strong opportunities right now"][0] == plan["strong_opportunities"]
    assert rows["Drafts selected today"][0].endswith("of 13")
    assert all(how for _, how in rows.values())  # every number says how it is counted
    facts = narrative_facts(plan)
    assert facts["drafts_already_created_today"] == plan["drafts_selected_today"]
    assert "backlog" not in json.dumps(list(facts))  # no ambiguous key for the model to misread
    ensure_daily_plan(rt, today_ist(), route="content_fake")
    client = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    page = client.get("/ops").text
    assert "Counted how" in page and "snapshot from that moment" in page
