"""Phase 2.7 operator. Model, clock, files and posts are SYNTHETIC; nothing is published."""

from __future__ import annotations

import json
import shutil
import threading
import time
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from test_daily_operations import BODY, CLAIM, atom
from test_daily_operations import Scripted as BaseScripted

from lgo.api.app import create_app
from lgo.api.security import CSRF_COOKIE
from lgo.cli import main
from lgo.core.config import REPO_ROOT, Settings
from lgo.core.time import IST, utcnow
from lgo.db.models import (
    AccountMetric,
    Alert,
    Approval,
    AutopilotDecision,
    ContentPackage,
    ContentTest,
    Draft,
    Job,
    Niche,
    PostMetric,
    Publication,
    PublishItem,
    TestAssignment,
)
from lgo.operator import editorial, ingest, learning, publishing, supervisor
from lgo.operator.alerts import open_alerts, raise_alert, resolve_alert
from lgo.operator.config import OperatorConfig, load_operator, operator_config, set_operator_enabled
from lgo.ops import scheduler as sch
from lgo.ops.switch import set_automation
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import ContentPipelinePayload, JobKind, OptimisePayload
from lgo.providers.adapters.fake import FakeAdapter
from lgo.research.fetch import SafeFetcher
from lgo.runtime import Runtime, build_runtime
from lgo.schemas.llm import JsonSchema, LLMRequest
from lgo.strategy.feedback import collect

NOW = datetime(2026, 12, 2, 4, 30, tzinfo=UTC)  # 10:00 IST
URL = "https://x.com/your_handle/status/1234567890"


class Scripted(BaseScripted):
    def __init__(self, factual: str = "supported", worth: int = 4) -> None:
        super().__init__(edit="unchanged")
        # drafts whose words and facts come from BODY
        self.drafts = [
            {"text": t, "format": f, "claims": [CLAIM]}
            for t, f in (
                (
                    "Running on a laptop GPU, a 4B model reaches 92% of 70B accuracy on JSON extraction benchmarks.",
                    "take",
                ),
                (
                    "The authors show 92% of a 70B model's accuracy on JSON extraction from a 4B parameter model.",
                    "explainer",
                ),
                (
                    "JSON extraction on a laptop GPU: 92% of 70B model accuracy, reached by a 4B parameter model.",
                    "observation",
                ),
                (
                    "A 4B parameter model with constrained decoding reaches 92% accuracy of a 70B model.",
                    "question",
                ),
                (
                    "Code released under an open licence: the 4B model reaches 92% of 70B accuracy.",
                    "humour",
                ),
            )
        ]
        self.factual, self.worth = factual, worth
        self.systems: list[str] = []

    def __call__(self, req: LLMRequest, schema: JsonSchema | None) -> str:
        self.systems.append(req.system)
        if req.task == "final_check":
            n = req.messages[0].content.split("<post>")[1].count("\n") - 1
            one = {"quote": "reaches 92% of the accuracy of a 70B model", "verdict": self.factual}
            return json.dumps(
                {
                    "sentences": [{"number": i, **one} for i in range(1, n + 1)],
                    "worth_reading": self.worth,
                    "clear": True,
                }
            )
        if req.task == "draft_candidates":
            return json.dumps({"candidates": self.drafts})
        return super().__call__(req, schema)


SOURCES = """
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


def make_rt(tmp_path: Path, scripted: Scripted | None = None, **cfg: object) -> Runtime:
    import httpx

    folder = tmp_path / "config"
    folder.mkdir(exist_ok=True)
    for name in ("providers.yaml", "automation.yaml", "creative.yaml"):
        shutil.copy(REPO_ROOT / "config" / name, folder / name)
    # The operator uses route "content"; here it points at the fake model.
    text = (folder / "providers.yaml").read_text(encoding="utf-8")
    text = text.replace('content: ["ollama:small"]', 'content: ["fake:echo"]')
    text = text.replace('final: ["ollama:medium"]', 'final: ["fake:echo"]')
    (folder / "providers.yaml").write_text(text, encoding="utf-8")
    (folder / "sources.yaml").write_text(SOURCES, encoding="utf-8")
    write_cfg(folder, **cfg)
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=atom(3)))
    return build_runtime(
        Settings(data_dir=tmp_path / "data", config_dir=folder, backup_dir=tmp_path / "bk"),
        adapters={"fake": FakeAdapter(scripted or Scripted())},
        fetcher=SafeFetcher(
            frozenset({"export.arxiv.org"}),
            resolver=lambda _h: ["93.184.216.34"],
            transport=transport,
        ),
    )


def write_cfg(folder: Path, **cfg: object) -> None:
    import yaml

    base = {"operator_enabled": True, "keep_awake": False, "editorial_mode": "auto"} | cfg
    (folder / "operator.yaml").write_text(yaml.safe_dump(base), encoding="utf-8")


def produce(rt: Runtime, n: int = 1) -> None:
    jobs.enqueue(
        rt.sf,
        JobKind.CONTENT_PIPELINE,
        ContentPipelinePayload(route="content", packages=True, max_topics=n, operator=True),
    )
    r = rt.worker.run_once()
    assert r is not None and r.status == "succeeded", r


def cfg_of(rt: Runtime) -> OperatorConfig:
    cfg, problem = supervisor.config_of(rt)
    assert problem is None
    return cfg


def statuses(rt: Runtime) -> list[str]:
    with rt.sf() as s:
        return sorted(s.scalars(select(Draft.status).where(Draft.writer == "content_pipeline")))


# --- settings -----------------------------------------------------------------------------


def test_shipped_settings_are_off() -> None:
    cfg = load_operator(REPO_ROOT / "config" / "operator.yaml")
    assert not cfg.operator_enabled and cfg.publishing_mode == "off" and not cfg.owner_consent


@pytest.mark.parametrize(
    "bad",
    [
        {"publishing_mode": "test"},
        {"publishing_mode": "test", "owner_consent": "Lokesh"},
        {"publishing_mode": "handoff", "owner_consent": "L", "publishing_provider": "buffer"},
        {
            "publishing_mode": "handoff",
            "owner_consent": "L",
            "publishing_provider": "buffer",
            "publishing_verified": "yes",
        },
        {"publishing_provider": "x_website"},
        {"unknown": 1},
        {"publish_cap": 500},
    ],
)
def test_bad_settings_turn_everything_off(tmp_path: Path, bad: dict) -> None:
    write_cfg(tmp_path, **bad)
    cfg, problem = operator_config(tmp_path / "operator.yaml")
    assert problem and not cfg.operator_enabled and cfg.publishing_mode == "off"
    (tmp_path / "operator.yaml").write_text("a: [", encoding="utf-8")
    assert operator_config(tmp_path / "operator.yaml")[1]
    assert operator_config(tmp_path / "none.yaml")[1]


def test_dashboard_switch_changes_one_line(tmp_path: Path) -> None:
    p = tmp_path / "operator.yaml"
    shutil.copy(REPO_ROOT / "config" / "operator.yaml", p)
    before = p.read_text(encoding="utf-8").splitlines()
    set_operator_enabled(p, True)
    after = p.read_text(encoding="utf-8").splitlines()
    assert sum(a != b for a, b in zip(before, after, strict=True)) == 1
    assert operator_config(p)[0].operator_enabled


def test_local_file_wins_and_is_not_in_git(tmp_path: Path) -> None:
    p = tmp_path / "operator.yaml"
    shutil.copy(REPO_ROOT / "config" / "operator.yaml", p)
    local = "operator_enabled: false" + chr(10) + "daily_items: 5" + chr(10)
    (tmp_path / "operator.local.yaml").write_text(local, encoding="utf-8")
    set_operator_enabled(p, True)
    cfg, problem = operator_config(p)
    assert problem is None and cfg.operator_enabled and cfg.daily_items == 5
    assert "operator_enabled: false" in p.read_text(encoding="utf-8")
    assert "config/*.local.yaml" in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")


def test_leaked_notes_are_rejected() -> None:
    assert editorial._LEAK.search("53 tasks. Claim: 'pass rates span'.")
    assert not editorial._LEAK.search("The company claims a faster model.")


# --- editorial ----------------------------------------------------------------------------


def test_auto_decisions_are_not_human_feedback(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    produce(rt)
    got = editorial.run_editorial(rt, cfg_of(rt))
    assert got == {"accept": 1, "reject": 1}  # same story: only the best one
    with rt.sf() as s:
        assert s.scalar(select(func.count()).select_from(Approval)) == 0
        rej = s.scalar(select(AutopilotDecision).where(AutopilotDecision.decision == "reject"))
        assert rej is not None and "same story" in rej.reasons[0]
        assert editorial.accepted_today(s) == 1
    assert "ready_to_post" in statuses(rt)
    assert all(r.decision == "pending" for r in collect(rt.sf))  # the optimiser sees no approval
    assert editorial.run_editorial(rt, cfg_of(rt)) == {}  # decided once


def test_shadow_mode_changes_nothing_and_auto_decides_again(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, editorial_mode="shadow")
    produce(rt)
    before = statuses(rt)
    assert editorial.run_editorial(rt, cfg_of(rt))["accept"] >= 1
    assert statuses(rt) == before
    write_cfg(rt.settings.config_dir)
    assert editorial.run_editorial(rt, cfg_of(rt))["accept"] == 1
    assert "ready_to_post" in statuses(rt)


@pytest.mark.parametrize(
    ("scripted", "why"),
    [(Scripted(factual="unclear"), "unclear"), (Scripted(worth=2), "not worth reading")],
)
def test_final_check_rejects(tmp_path: Path, scripted: Scripted, why: str) -> None:
    rt = make_rt(tmp_path, scripted)
    produce(rt)
    assert "accept" not in editorial.run_editorial(rt, cfg_of(rt))
    with rt.sf() as s:
        reasons = [x for a in s.scalars(select(AutopilotDecision)) for x in a.reasons]
    assert any(why in r for r in reasons)
    assert "ready_to_post" not in statuses(rt)


def test_rules_reject_without_a_model_and_sensitive_is_held(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, min_total=5.0)
    produce(rt)
    assert editorial.run_editorial(rt, cfg_of(rt)) == {"reject": 2}
    assert editorial.SENSITIVE.search("The election result") and not editorial.SENSITIVE.search(
        BODY
    )
    with rt.sf() as s:
        ok = s.scalar(select(AutopilotDecision).where(AutopilotDecision.decision == "reject"))
        assert ok is not None and "below 5.0" in ok.reasons[0] and ok.llm_call_id is None


REAL_MISSES = [  # accepted by the first version of the gate on 2 Dec 2026, all overstated
    (
        "Amazon's new open-weights pricing model cuts costs without sacrificing control.",
        "Amazon Ergo: A fast, cost-effective open-weights model",
    ),
    (
        "Use keyboard shortcuts to find repos, issues, or files faster than clicking.",
        "GitHub's command palette has been rebuilt from the ground up, and it's now generally available. After five years in feature preview, the rebuilt palette brings keyboard-first navigation and search to...",
    ),
    (
        "Prevents edge cases that disrupt scale.",
        "Starting January 5, 2027, GitHub will introduce platform limits for key enterprise and organization capabilities. These limits are intended to help maintain platform stability, availability, and perf...",
    ),
    (
        "Organizations must update AI tools before this date to avoid disruptions.",
        "As of today, November 30, 2026, we have deprecated Claude Opus 4.8 (fast) across all GitHub Copilot experiences (including Copilot Chat, inline edits, ask and agent modes, and code completions).",
    ),
]


@pytest.mark.parametrize(("sentence", "source"), REAL_MISSES)
def test_real_overstatements_are_caught_without_a_model(sentence: str, source: str) -> None:
    assert editorial.word_support(sentence, source) < editorial.MIN_WORD_SUPPORT


def test_links_and_boilerplate_are_not_evidence() -> None:
    from lgo.research.evidence import evidence_level

    links = (
        "Amazon Ergo\nhttps://techcrunch.com/2026/12/01/"
        + "a" * 90
        + " https://huggingface.co/"
        + "b" * 60
    )
    assert evidence_level(links, None) == "headline"
    feed = "Title\nShort teaser... The post " + "word " * 30 + "appeared first on The GitHub Blog."
    assert evidence_level(feed, None) == "headline"


def test_proof_needs_every_sentence_and_a_real_passage() -> None:
    text = "The 4B model reaches 92% of 70B accuracy. It runs on a laptop GPU."
    q = "reaches 92% of the accuracy of a 70B model"

    def fc(*rows: tuple[int, str, str]) -> editorial.FinalCheck:
        return editorial.FinalCheck.model_validate(
            {
                "sentences": [{"number": n, "quote": t, "verdict": v} for n, t, v in rows],
                "worth_reading": 5,
                "clear": True,
            }
        )

    good = (2, "while running on a laptop GPU", "supported")
    assert editorial.proof_problems(fc((1, q, "supported"), good), text, BODY) == []
    assert "skipped" in editorial.proof_problems(fc((1, q, "supported")), text, BODY)[0]
    made_up = (2, "it runs on any phone in the world", "supported")
    assert (
        "no real source"
        in editorial.proof_problems(fc((1, q, "supported"), made_up), text, BODY)[0]
    )
    assert editorial.proof_problems(fc((1, q, "unclear"), good), text, BODY)
    ask = "Is a laptop GPU enough for extraction?"
    assert "question" in editorial.proof_problems(fc((1, q, "supported")), ask, BODY)[0]


def test_a_persons_decision_always_wins(tmp_path: Path) -> None:
    from lgo.content.pipeline import decide

    rt = make_rt(tmp_path)
    produce(rt)
    with rt.sf() as s:
        did = s.scalar(select(Draft.id).where(Draft.status == "in_review"))
    assert did
    decide(rt.sf, did, "reject", "no")
    assert editorial.decide_one(rt, cfg_of(rt), did) == "skipped"
    with rt.sf() as s:
        assert s.get(Draft, did).status == "rejected"  # type: ignore[union-attr]


def test_capacity_aims_at_the_target_without_filling_it(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, daily_items=2)
    cfg = cfg_of(rt)
    assert editorial.operator_capacity(rt, cfg) == 4
    produce(rt)
    assert editorial.operator_capacity(rt, cfg) == 2  # two waiting
    editorial.run_editorial(rt, cfg)
    assert editorial.operator_capacity(rt, cfg) == 2
    assert editorial.operator_capacity(rt, cfg.model_copy(update={"daily_items": 1})) == 0


# --- publishing -----------------------------------------------------------------------------

ON = {
    "publishing_mode": "handoff",
    "owner_consent": "Owner, 2 Dec 2026",
    "publishing_provider": "buffer",
    "publishing_verified": URL,
}


def ready(tmp_path: Path, **cfg: object) -> Runtime:
    rt = make_rt(tmp_path, None, **cfg)  # type: ignore[arg-type]
    produce(rt)
    editorial.run_editorial(rt, cfg_of(rt))
    return rt


def item(rt: Runtime) -> PublishItem:
    with rt.sf() as s:
        it = s.scalar(select(PublishItem))
        assert it is not None
        return it


def test_slots_fit_thirteen_a_day_in_ist() -> None:
    cfg = OperatorConfig()
    slots = publishing.slots_for(date(2026, 12, 3), cfg)
    assert len(slots) == 13
    local = [s.replace(tzinfo=UTC).astimezone(IST) for s in slots]
    assert (local[0].hour, local[0].minute) == (8, 0) and local[-1].hour <= 22
    assert all(b - a >= timedelta(minutes=45) for a, b in pairwise(slots))
    assert publishing.slots_for(date(2026, 12, 3), cfg.model_copy(update={"publish_cap": 0})) == []


def test_queue_is_filled_once_and_nothing_leaves_when_off(tmp_path: Path) -> None:
    rt = ready(tmp_path)
    cfg = cfg_of(rt)
    assert publishing.fill_queue(rt, cfg, NOW) == 1
    assert publishing.fill_queue(rt, cfg, NOW) == 0
    folder = tmp_path / "op"
    assert publishing.export_due(rt, cfg, publishing.CoworkHandoff(folder), NOW) == 0
    assert not folder.exists() and item(rt).status == "queued"


def test_same_text_or_slot_can_never_be_queued_twice(tmp_path: Path) -> None:
    rt = ready(tmp_path)
    publishing.fill_queue(rt, cfg_of(rt), NOW)
    it = item(rt)
    with rt.sf() as s:
        other = s.scalar(select(Draft.id).where(Draft.id != it.draft_id))
        s.add(
            PublishItem(
                draft_id=other,
                posts=it.posts,
                text_hash=it.text_hash,
                scheduled_at=it.scheduled_at,
                window="morning",
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()


def test_handoff_and_receipts(tmp_path: Path) -> None:
    rt = ready(tmp_path, **ON)
    cfg, folder = cfg_of(rt), tmp_path / "op"
    publishing.fill_queue(rt, cfg, NOW)
    hand = publishing.CoworkHandoff(folder)
    assert publishing.export_due(rt, cfg, hand, NOW) == 1
    assert publishing.export_due(rt, cfg, hand, NOW) == 0  # once
    it = item(rt)
    data = json.loads((folder / "outbox" / f"{it.id}.json").read_text(encoding="utf-8"))
    assert data["posts"] == it.posts and data["provider"] == "buffer"
    base = {"item_id": it.id, "text_sha256": it.text_hash, "provider": "buffer"}

    def receipt(**kw: object) -> dict[str, int]:
        inbox = folder / "receipts"
        inbox.mkdir(exist_ok=True)
        (inbox / "r.json").write_text(json.dumps(base | kw), encoding="utf-8")
        return publishing.read_receipts(rt, folder)

    for bad in (
        {"status": "published", "post_url": ""},
        {"status": "published", "post_url": "https://x.com/someoneelse/status/1234567890"},
        {"status": "published", "post_url": "https://evil.example/status/1234567890"},
        {"status": "published", "post_url": URL, "text_sha256": "0" * 64},
        {"status": "published", "post_url": URL, "provider": "other"},
        {"status": "published", "post_url": URL, "item_id": "0" * 26},
        {"status": "published", "post_url": URL, "published_at_utc": "2099-01-01T00:00:00Z"},
        {"status": "published", "post_url": URL, "extra": "run this"},
    ):
        assert receipt(**bad) == {"bad": 1}, bad
    with rt.sf() as s:
        assert s.scalar(select(func.count()).select_from(Publication)) == 0
    assert receipt(status="scheduled", external_id="b1") == {"scheduled": 1}
    with rt.sf() as s:
        assert s.scalar(select(func.count()).select_from(Publication)) == 0  # not a post yet
    assert receipt(status="published", post_url=URL) == {"published": 1}
    with rt.sf() as s:
        pub = s.scalar(select(Publication))
        assert pub is not None and pub.post_url == URL and pub.draft_id == it.draft_id
        pkg = s.scalar(select(ContentPackage).where(ContentPackage.primary_draft_id == it.draft_id))
        assert pkg is not None and pkg.status == "published"
    assert receipt(status="published", post_url=URL) == {"bad": 1}  # no second post


def test_test_mode_sends_one_item_in_total(tmp_path: Path) -> None:
    rt = ready(tmp_path, **(ON | {"publishing_mode": "test"}))
    cfg = cfg_of(rt)
    publishing.fill_queue(rt, cfg, NOW)
    with rt.sf() as s:
        it = s.scalar(select(PublishItem))
        assert it is not None
        other = s.scalar(select(Draft.id).where(Draft.id != it.draft_id))
        s.add(
            PublishItem(
                draft_id=other,
                posts=["x"],
                text_hash="f" * 64,
                scheduled_at=it.scheduled_at + timedelta(hours=2),
                window="morning",
            )
        )
        s.commit()
    hand = publishing.CoworkHandoff(tmp_path / "op")
    assert publishing.export_due(rt, cfg, hand, NOW) == 1
    assert publishing.export_due(rt, cfg, hand, NOW) == 0


def test_crash_between_mark_and_file_does_not_create_a_second_item(tmp_path: Path) -> None:
    rt = ready(tmp_path, **ON)
    cfg = cfg_of(rt)
    publishing.fill_queue(rt, cfg, NOW)

    class Crash:
        name = "crash"

        def has(self, item: PublishItem) -> bool:
            return True

        def hand_over(self, item: PublishItem, cfg: OperatorConfig) -> None:
            raise OSError("disk full")

    with pytest.raises(OSError):
        publishing.export_due(rt, cfg, Crash(), NOW)
    hand = publishing.CoworkHandoff(tmp_path / "op")
    publishing.export_due(rt, cfg, hand, NOW)
    files = list((tmp_path / "op" / "outbox").glob("*.json"))
    assert [f.stem for f in files] == [item(rt).id]


def test_missed_slot_moves_and_unconfirmed_posts_raise_an_alert(tmp_path: Path) -> None:
    rt = ready(tmp_path, **ON)
    cfg = cfg_of(rt)
    publishing.fill_queue(rt, cfg, NOW)
    old = item(rt).scheduled_at
    later = NOW + timedelta(days=1, hours=3)
    publishing.export_due(rt, cfg, publishing.CoworkHandoff(tmp_path / "op"), later)
    assert item(rt).scheduled_at > old and item(rt).status == "exported"
    publishing.watch(rt, cfg, later + timedelta(days=2))
    assert any(a.key == "publish.unconfirmed" for a in open_alerts(rt.sf))


# --- metrics --------------------------------------------------------------------------------


def put(folder: Path, name: str, data: str) -> None:
    (folder / "metrics").mkdir(parents=True, exist_ok=True)
    (folder / "metrics" / name).write_text(data, encoding="utf-8")


def test_account_csv_keeps_missing_apart_from_zero(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, goal_start="2026-12-01")
    folder = tmp_path / "op"
    put(
        folder,
        "a.csv",
        'Date,Impressions,Likes,Profile visits\n2026-12-01,"1,200",5,0\n2026-12-02,,1,3\n',
    )
    assert ingest.read_inbox(rt, folder) == {"files": 1, "duplicates": 0, "bad": 0}
    put(
        folder,
        "copy.csv",
        'Date,Impressions,Likes,Profile visits\n2026-12-01,"1,200",5,0\n2026-12-02,,1,3\n',
    )
    assert ingest.read_inbox(rt, folder)["duplicates"] == 1
    with rt.sf() as s:
        rows = {a.day: a for a in s.scalars(select(AccountMetric))}
    assert rows["2026-12-01"].impressions == 1200 and rows["2026-12-01"].profile_visits == 0
    assert rows["2026-12-02"].impressions is None and "impressions" in rows["2026-12-02"].missing
    assert "followers" in rows["2026-12-01"].missing and rows["2026-12-01"].source == "x_csv"
    g = ingest.goal_progress(rt, cfg_of(rt), date(2026, 12, 2))
    assert g["measured"] == 1200 and g["days_with_data"] == 1 and "incomplete" in g["statement"]


def test_goal_is_unknown_without_data_and_never_adds_sources(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, goal_start="2026-12-01")
    assert ingest.goal_progress(rt, cfg_of(rt), date(2026, 12, 2))["measured"] is None
    folder = tmp_path / "op"
    for i, src in enumerate(("buffer", "metricool")):
        put(
            folder,
            f"{src}.json",
            json.dumps(
                {
                    "source": src,
                    "captured_at_utc": f"2026-12-02T0{i + 1}:00:00Z",
                    "days": [{"day": "2026-12-01", "impressions": 1000 + i}],
                }
            ),
        )
    ingest.read_inbox(rt, folder)
    assert ingest.goal_progress(rt, cfg_of(rt), date(2026, 12, 2))["measured"] == 1001
    rt2 = make_rt(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path)
    assert "not started" in ingest.goal_progress(rt2, cfg_of(rt2))["statement"]


def test_post_metrics_match_only_our_posts(tmp_path: Path) -> None:
    rt = ready(tmp_path, **ON)
    cfg, folder = cfg_of(rt), tmp_path / "op"
    publishing.fill_queue(rt, cfg, NOW)
    publishing.export_due(rt, cfg, publishing.CoworkHandoff(folder), NOW)
    it = item(rt)
    publishing.apply_receipt(
        rt,
        publishing.Receipt(
            item_id=it.id,
            text_sha256=it.text_hash,
            status="published",
            provider="buffer",
            post_url=URL,
        ),
    )
    put(folder, "p.csv", "Post id,Impressions,Likes,Replies\n1234567890,500,0,\n999999,5,5,5\n")
    ingest.read_inbox(rt, folder)
    with rt.sf() as s:
        rows = list(s.scalars(select(PostMetric).where(PostMetric.source == "x_csv")))
    assert len(rows) == 1 and rows[0].impressions == 500 and rows[0].likes == 0
    assert rows[0].replies is None and "replies" in rows[0].missing


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.csv", "a,b\n1,2\n"),
        ("b.csv", "Date,Impressions\nsoon,5\n"),
        ("c.csv", "Date,Impressions\n2026-12-01,-5\n"),
        ("d.json", '{"source":"me","captured_at_utc":"2026-12-01T00:00:00Z"}'),
        ("e.json", '{"source":"buffer","captured_at_utc":"2099-12-01T00:00:00Z"}'),
        ("f.json", "{"),
    ],
)
def test_bad_metrics_files_are_set_aside(tmp_path: Path, name: str, data: str) -> None:
    rt = make_rt(tmp_path)
    put(tmp_path / "op", name, data)
    assert ingest.read_inbox(rt, tmp_path / "op")["bad"] == 1
    assert (tmp_path / "op" / "metrics-bad" / name).exists()
    with rt.sf() as s:
        assert s.scalar(select(func.count()).select_from(AccountMetric)) == 0
    assert any(a.key == "metrics.bad" for a in open_alerts(rt.sf))


# --- tests (experiments) ----------------------------------------------------------------------


def test_assignment_is_balanced_stable_and_reaches_the_prompt(tmp_path: Path) -> None:
    scripted = Scripted()
    rt = make_rt(tmp_path, scripted)
    learning.ensure_tests(rt.sf)
    learning.ensure_tests(rt.sf)
    with rt.sf() as s:
        active = list(s.scalars(select(ContentTest)))
    assert sorted(t.dimension for t in active) == ["hook", "window"]
    got = [learning.writing_instructions(rt.sf, f"{i:026d}")[-1] for i in range(20)]
    assert len(set(got)) == 2 and got.count(got[0]) == 10
    assert learning.writing_instructions(rt.sf, f"{3:026d}")[-1] == got[3]
    produce(rt)
    options = learning.WRITING["hook"].values()
    assert any(o in sys for o in options for sys in scripted.systems)


def test_a_test_with_changed_options_is_stopped_not_fatal(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    with rt.sf() as s:
        s.add(ContentTest(dimension="hook", arms=["gone", "question"]))
        s.commit()
    assert len(learning.writing_instructions(rt.sf, "0" * 26)) == 1
    with rt.sf() as s:
        got = {
            t.status: t.arms
            for t in s.scalars(select(ContentTest).where(ContentTest.dimension == "hook"))
        }
    assert got["stopped"] == ["gone", "question"] and "actor" in got["active"]


def test_conclusion_needs_enough_measured_posts(tmp_path: Path, monkeypatch) -> None:
    from test_creative_learning import row

    rt = make_rt(tmp_path)
    learning.ensure_tests(rt.sf)
    with rt.sf() as s:
        t = s.scalar(select(ContentTest).where(ContentTest.dimension == "window"))
        assert t is not None
        for i in range(40):
            arm = "morning" if i % 2 else "evening"
            s.add(TestAssignment(test_id=t.id, unit_id=f"a{i}", arm=arm))
        s.commit()

    def rows(n: int) -> list:
        return [
            row(
                i,
                replies=50 if i % 2 else 1,
                reposts=50 if i % 2 else 1,
                bookmarks=50 if i % 2 else 1,
            )
            for i in range(n)
        ]

    monkeypatch.setattr(learning, "collect", lambda *_a, **_k: rows(10))
    out = {o["dimension"]: o for o in learning.evaluate(rt.sf)}
    assert out["window"]["status"] == "active" and "Too early" in out["window"]["statement"]
    monkeypatch.setattr(learning, "collect", lambda *_a, **_k: rows(40))
    out = {o["dimension"]: o for o in learning.evaluate(rt.sf)}
    assert out["window"]["status"] == "concluded"
    with rt.sf() as s:
        t = s.scalar(select(ContentTest).where(ContentTest.dimension == "window"))
        assert t is not None and t.winner == "morning"
    with rt.sf() as s:  # still explores other times
        arms = [learning.window_arm(s, f"{i:026d}") for i in range(60)]
    assert 20 < arms.count("morning") < 60


# --- supervisor -----------------------------------------------------------------------------


def test_one_step_does_the_whole_day_part_and_repeats_nothing(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    with rt.sf() as s:  # the seeded niches read other sources
        for n in s.scalars(select(Niche)):
            n.source_keys = []
        s.commit()
    r = supervisor.step(rt)
    assert r.state == "ran" and "content_pipeline:succeeded" in r.done
    assert "editorial:succeeded" in r.done and "publish:succeeded" in r.done
    with rt.sf() as s:
        assert editorial.accepted_today(s) >= 1
        assert (s.scalar(select(func.count()).select_from(PublishItem)) or 0) >= 1
        before = s.scalar(select(func.count()).select_from(Job)) or 0
    assert list((tmp_path / "bk").glob("lgo-auto-daily*.db"))
    again = supervisor.step(rt)
    with rt.sf() as s:
        keys = [k for k in s.scalars(select(Job.idempotency_key)) if k]
        assert len(keys) == len(set(keys))
        produced = [k for k in keys if k.startswith("op:produce")]
        assert (
            len(produced) == 1
            and (s.scalar(select(func.count()).select_from(Job)) or 0) <= before + 5
        )
    assert again.state in ("idle", "ran")
    assert sch.lock_holder(rt.sf) is None


def test_priority_decides_the_order(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    note = OptimisePayload(reason="x")
    low = jobs.enqueue(rt.sf, JobKind.OPTIMISE, note, priority=60)
    high = jobs.enqueue(rt.sf, JobKind.EDITORIAL, note, priority=10)
    first, second = rt.worker.run_once(), rt.worker.run_once()
    assert first is not None and second is not None
    assert (first.job_id, second.job_id) == (high, low)


def test_stop_switch_and_off_do_no_work(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, operator_enabled=False)
    assert supervisor.step(rt).state == "off"
    write_cfg(rt.settings.config_dir)
    set_automation(rt.settings.config_dir / "automation.yaml", enabled=False)
    assert supervisor.step(rt).state == "stopped"
    with rt.sf() as s:
        assert s.scalar(select(func.count()).select_from(Job)) == 0


def test_budgets_stop_production(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, max_produce_runs=1)
    cfg = cfg_of(rt)
    assert supervisor.produce_reason(rt, cfg, NOW) is None
    supervisor.enqueue_due(rt, cfg, NOW)
    assert "already queued" in str(supervisor.produce_reason(rt, cfg, NOW))
    with rt.sf() as s:
        for j in s.scalars(select(Job)):
            j.status = "succeeded"
        s.commit()
    assert "limit 1" in str(supervisor.produce_reason(rt, cfg, NOW))


def test_only_one_supervisor_and_tick_steps_aside(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    assert sch.acquire_lock(rt.sf, "first", supervisor.LOCK_TTL, name=supervisor.LOCK)
    assert supervisor.supervise(rt, max_steps=1) == 3
    t = sch.tick(rt)
    assert t.status == "busy" and "supervisor" in t.message
    sch.release_lock(rt.sf, "first", name=supervisor.LOCK)
    assert supervisor.supervise(rt, max_steps=1, step_s=0) == 0
    assert sch.lock_holder(rt.sf, name=supervisor.LOCK) is None


def test_crashed_supervisor_is_replaced_and_its_job_is_finished(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    cfg = cfg_of(rt)
    supervisor.enqueue_due(rt, cfg, utcnow())
    # the dead process: holds the lock and leased a job, then vanished
    assert sch.acquire_lock(rt.sf, "dead", timedelta(seconds=-1), name=supervisor.LOCK)
    leased = jobs.lease_next(rt.sf, "dead-worker", lease=timedelta(seconds=-1))
    assert leased is not None
    assert supervisor.supervise(rt, max_steps=1, step_s=0) == 0
    with rt.sf() as s:
        job = s.get(Job, leased.id)
        assert job is not None and job.status == "succeeded" and job.attempts == 2
        dup = s.execute(
            select(Job.idempotency_key, func.count()).group_by(Job.idempotency_key)
        ).all()
        assert all(n == 1 for k, n in dup if k)


def test_only_locks_of_dead_processes_are_freed(tmp_path: Path) -> None:
    import os

    from lgo.ops.process import owner_alive, pid_alive

    assert pid_alive(os.getpid()) and not pid_alive(4_194_301)
    assert owner_alive("scheduled run")  # unknown form: assume alive
    rt = make_rt(tmp_path)
    dead = "4194301-0123abcd"
    assert sch.acquire_lock(rt.sf, dead)
    assert sch.acquire_lock(rt.sf, f"{os.getpid()}-0123abcd", name="supervisor")
    jobs.enqueue(rt.sf, JobKind.OPTIMISE, OptimisePayload())
    assert jobs.lease_next(rt.sf, "worker-" + dead) is not None
    assert sch.recover_dead(rt.sf) == ["lock pipeline", "job optimise"]
    assert sch.lock_holder(rt.sf) is None
    assert sch.lock_holder(rt.sf, name="supervisor") is not None
    r = rt.worker.run_once()
    assert r is not None and r.status == "succeeded"


def test_lost_lock_ends_the_supervisor(tmp_path: Path, monkeypatch) -> None:
    rt = make_rt(tmp_path, operator_enabled=False)
    monkeypatch.setattr(supervisor, "HEARTBEAT_S", 0.05)

    def steal() -> None:
        time.sleep(0.2)
        holder = sch.lock_holder(rt.sf, name=supervisor.LOCK)
        assert holder is not None
        sch.release_lock(rt.sf, holder.owner, name=supervisor.LOCK)

    t = threading.Thread(target=steal)
    t.start()
    assert supervisor.supervise(rt, max_steps=200, step_s=0.05) == 4
    t.join()


def test_a_failing_step_raises_an_alert_and_the_loop_continues(tmp_path: Path, monkeypatch) -> None:
    rt = make_rt(tmp_path, operator_enabled=False)
    calls = []

    def flaky(_rt: Runtime) -> supervisor.StepResult:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return supervisor.StepResult("idle", [], [])

    monkeypatch.setattr(supervisor, "step", flaky)
    assert supervisor.supervise(rt, max_steps=2, step_s=0) == 0 and len(calls) == 2
    with rt.sf() as s:
        a = s.scalar(select(Alert).where(Alert.key == "supervisor.step"))
        assert a is not None and "boom" in a.message and a.resolved_at is not None


def test_deadline_stops_a_long_job_cleanly(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    rt.worker.deadline = timedelta(seconds=-1)
    jobs.enqueue(
        rt.sf,
        JobKind.CONTENT_PIPELINE,
        ContentPipelinePayload(route="content", packages=True, operator=True),
        max_attempts=1,
    )
    r = rt.worker.run_once()
    assert r is not None and r.status == "failed"
    assert "in_review" not in statuses(rt)


def test_alerts_count_resolve_and_redact(tmp_path: Path) -> None:
    rt = make_rt(tmp_path)
    for _ in range(3):
        raise_alert(rt.sf, "k", "critical", "key ghp_abcdefghijklmnopqrstuvwxyz0123456789")
    a = open_alerts(rt.sf)[0]
    assert a.count == 3 and "ghp_abcdef" not in a.message
    resolve_alert(rt.sf, "k")
    assert open_alerts(rt.sf) == []


def test_operator_page_and_controls(tmp_path: Path) -> None:
    rt = ready(tmp_path)
    publishing.fill_queue(rt, cfg_of(rt), utcnow())
    raise_alert(rt.sf, "x.y", "warning", "look here")
    c = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    page = c.get("/operator")
    assert page.status_code == 200
    for text in ("not running", "look here", "never used as your feedback", "unknown"):
        assert text in page.text, text
    tok = {"csrf_token": str(c.cookies.get(CSRF_COOKIE))}
    assert c.post("/operator/enabled", data={"state": "off"}).status_code == 403
    no = {"follow_redirects": False}
    assert c.post("/operator/queue/" + item(rt).id + "/cancel", data=tok, **no).status_code == 303  # type: ignore[arg-type]
    assert item(rt).status == "cancelled"
    assert c.post("/operator/alerts/x.y/resolve", data=tok, **no).status_code == 303  # type: ignore[arg-type]
    write_cfg(rt.settings.config_dir)
    assert c.post("/operator/enabled", data=tok | {"state": "maybe"}).status_code == 422
    assert c.post("/operator/enabled", data=tok | {"state": "off"}, **no).status_code == 303  # type: ignore[arg-type]
    assert not cfg_of(rt).operator_enabled


def test_supervise_command(tmp_path: Path, monkeypatch) -> None:
    rt = make_rt(tmp_path, operator_enabled=False)
    monkeypatch.setattr("lgo.runtime.build_runtime", lambda *a, **k: rt)
    assert sch.acquire_lock(rt.sf, "x", name=supervisor.LOCK)
    assert main(["supervise"]) == 3


def test_no_module_here_touches_the_network() -> None:
    import re

    net = re.compile(
        r"^\s*(?:import|from)\s+(?:httpx|socket|urllib|http|webbrowser|subprocess)\b", re.M
    )
    for p in (REPO_ROOT / "src" / "lgo" / "operator").glob("*.py"):
        assert not net.search(p.read_text(encoding="utf-8")), p.name
