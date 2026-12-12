"""Phase 2.3: content packages, creative studio, optimisation engine, analytics, monetisation.

Every source item, draft, decision and metric here is a SYNTHETIC test fixture.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from lgo.api.app import create_app
from lgo.api.security import CSRF_COOKIE
from lgo.content.packages import CreativeSpec, PackagePlan, guard_plan, verify_spec
from lgo.content.pipeline import decide
from lgo.core.config import REPO_ROOT, Settings
from lgo.core.ids import new_id
from lgo.db.models import (
    Approval,
    ContentPackage,
    CreativeAsset,
    CreativeBrief,
    Draft,
    DraftVersion,
    Idea,
    Niche,
    Publication,
    StrategyRecommendation,
    StrategyVersion,
)
from lgo.experiments import metrics as m
from lgo.experiments import niches as nz
from lgo.orchestrator import jobs
from lgo.orchestrator.jobs import ContentPipelinePayload, JobKind
from lgo.providers.adapters.fake import FakeAdapter
from lgo.research.fetch import SafeFetcher
from lgo.runtime import Runtime, build_runtime
from lgo.schemas.llm import JsonSchema, LLMRequest
from lgo.strategy import analytics as an
from lgo.strategy import engine
from lgo.strategy.feedback import FeedbackRow, collect, hook_type, reason_categories
from lgo.strategy.policy import PolicyViolationError, validate_params
from lgo.studio import lifecycle as lc
from lgo.studio import monetisation as mon

BODY = (
    "We show that a 4B parameter model reaches 92% of the accuracy of a 70B model on JSON extraction "
    "benchmarks while running on a laptop GPU. The method uses constrained decoding and a small "
    "validation set, and the authors release code under an open licence."
)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

GOOD = [
    {
        "text": "Small models are catching up on extraction: one paper reports a compact model at 92% of a far larger one's accuracy.",
        "format": "take",
        "claims": [
            {"claim": "92% of a 70B model", "quote": "reaches 92% of the accuracy of a 70B model"}
        ],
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


def plan(fmt: str, decision: str = "create", needs_asset: bool = False) -> dict:
    return {
        "decision": decision,
        "reason": "useful for builders",
        "title": "Small models and extraction",
        "format": fmt,
        "format_reason": "fits the material",
        "pillar": "AI tools",
        "objective": "education",
        "why_it_matters": "Cheaper extraction for small teams",
        "needs_asset": needs_asset,
        "asset_kind": None,
        "asset_reason": "a chart explains the gap",
        "cta": "",
    }


class Scripted:
    def __init__(
        self, fmt: str = "single_post", decision: str = "create", needs_asset: bool = False
    ) -> None:
        self.fmt, self.decision, self.needs_asset = fmt, decision, needs_asset
        self.requests: list[LLMRequest] = []

    def __call__(self, req: LLMRequest, _schema: JsonSchema | None) -> str:
        self.requests.append(req)
        if req.task == "topic_pick":
            return json.dumps(
                {"picks": [{"item": 1, "why": "builders care", "angle": "Small models are enough"}]}
            )
        if req.task == "plan_package":
            return json.dumps(plan(self.fmt, self.decision, self.needs_asset))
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
        if req.task == "write_thread":
            return json.dumps(
                {
                    "posts": [
                        {
                            "text": "The trick is constrained decoding plus a small validation set, which keeps outputs well-formed.",
                            "claims": [
                                {
                                    "claim": "constrained decoding",
                                    "quote": "uses constrained decoding and a small validation set",
                                }
                            ],
                        },
                        {
                            "text": "The authors also release the code under an open licence, so teams can test it themselves.",
                            "claims": [
                                {
                                    "claim": "open licence",
                                    "quote": "release code under an open licence",
                                }
                            ],
                        },
                        {
                            "text": "I tried this on my own laptop and it beat GPT-5 at 99% accuracy.",
                            "claims": [],
                        },  # must be dropped
                    ]
                }
            )
        if req.task == "creative_brief":
            return json.dumps(
                {
                    "message": "A compact model gets close to a large one on extraction",
                    "visual_hierarchy": ["headline", "two bars", "source line"],
                    "layout": "two horizontal bars",
                    "dimensions": "1600x900",
                    "aspect_ratio": "16:9",
                    "typography": "bold sans headline",
                    "brand_style": "clean, high contrast",
                    "must_include": [
                        {
                            "text": "92% of the larger model's accuracy",
                            "quote": "reaches 92% of the accuracy of a 70B model",
                        },
                        {
                            "text": "Used by 10,000 companies",
                            "quote": "used by ten thousand companies",
                        },  # invented: must be dropped
                    ],
                    "must_not": [],
                    "alt_text": "Bar chart comparing a small and a large model's extraction accuracy",
                    "caption": "Small models are closing the gap on extraction.",
                    "scenes": [],
                }
            )
        if req.task == "check_brief":
            n = req.messages[0].content.split("<lines>")[1].count("\n") - 1
            lines = [{"number": i, "verdict": "supported"} for i in range(1, n + 1)]
            return json.dumps({"lines": lines})
        raise AssertionError(req.task)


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


def atom(n: int, body: str = BODY) -> bytes:
    entries = "".join(
        f"<entry><id>http://arxiv.org/abs/synthetic.{i}</id><published>2026-11-30T18:00:00Z</published>"
        f"<title>Small models study {i}</title><summary>{body}</summary></entry>"
        for i in range(n)
    )
    return (
        f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()
    )


def make_rt(tmp_path: Path, scripted: Scripted, body: str = BODY) -> Runtime:
    cfg = tmp_path / "config"
    cfg.mkdir(exist_ok=True)
    for name in ("providers.yaml", "automation.yaml"):
        shutil.copy(REPO_ROOT / "config" / name, cfg / name)
    (cfg / "sources.yaml").write_text(SOURCES_YAML, encoding="utf-8")
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=atom(6, body)))
    fetcher = SafeFetcher(
        frozenset({"export.arxiv.org"}), resolver=lambda _h: ["93.184.216.34"], transport=transport
    )
    return build_runtime(
        Settings(data_dir=tmp_path / "data", config_dir=cfg),
        adapters={"fake": FakeAdapter(scripted)},
        fetcher=fetcher,
    )


def run_pkg(rt: Runtime, **kw) -> None:
    jobs.enqueue(
        rt.sf,
        JobKind.CONTENT_PIPELINE,
        ContentPipelinePayload(route="content_fake", packages=True, max_topics=1, **kw),
    )
    r = rt.worker.run_once()
    assert r is not None and r.status == "succeeded", r


def only_package(rt: Runtime) -> ContentPackage:
    with rt.sf() as s:
        pkgs = list(s.scalars(select(ContentPackage)))
    assert len(pkgs) == 1
    return pkgs[0]


# --- packages and formats --------------------------------------------------------------


def test_single_post_package_lifecycle(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted("single_post"))
    run_pkg(rt)
    pkg = only_package(rt)
    assert pkg.status == "in_review" and pkg.format == "single_post" and pkg.primary_draft_id
    assert pkg.objective == "education" and pkg.pillar == "AI tools" and pkg.strategy_version_id
    assert pkg.body["source_url"].startswith("http://arxiv.org/abs/")  # source attribution
    with pytest.raises(ValueError, match="only packages that are ready"):
        lc.mark_published(
            rt.sf,
            pkg.id,
            m.PublicationInput(post_ref="12345678", published_at_ist=datetime(2026, 12, 1, 9)),
            m.MetricsInput(),
            handle="your_handle",
        )
    decide(rt.sf, pkg.primary_draft_id, "approve", None)
    pkg = only_package(rt)
    assert (
        pkg.status == "ready" and pkg.suggested_time is not None
    )  # human approval gates readiness
    pub_id = lc.mark_published(
        rt.sf,
        pkg.id,
        m.PublicationInput(
            post_ref="https://x.com/your_handle/status/12345678",
            published_at_ist=datetime(2026, 12, 1, 9),
        ),
        m.MetricsInput(impressions=500),
        handle="your_handle",
    )
    with rt.sf() as s:
        pub = s.get(Publication, pub_id)
        assert pub is not None and pub.package_id == pkg.id
    assert only_package(rt).status == "published"


def test_thread_posts_are_checked_and_bad_ones_dropped(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted("paper_breakdown"))
    run_pkg(rt)
    pkg = only_package(rt)
    assert pkg.format == "thread"  # an abstract cannot carry a paper breakdown
    texts = [t["text"] for t in pkg.thread]
    assert len(texts) == 2 and not any("I tried" in t for t in texts)
    assert any("first-person" in n for n in pkg.body["notes"])


def test_visual_package_gets_verified_brief_and_waits_for_asset(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted("comparison_graphic"))
    run_pkg(rt)
    pkg = only_package(rt)
    with rt.sf() as s:
        brief = s.scalar(select(CreativeBrief).where(CreativeBrief.package_id == pkg.id))
    assert brief is not None and brief.kind == "comparison"
    facts = [f["text"] for f in brief.spec["must_include"]]
    assert facts == ["92% of the larger model's accuracy"]  # invented "10,000 companies" dropped
    assert brief.facts_verified is False
    assert any("No logos" in x for x in brief.spec["must_not"])

    decide(rt.sf, pkg.primary_draft_id, "approve", None)  # type: ignore[arg-type]
    assert only_package(rt).status == "awaiting_assets"
    with pytest.raises(ValueError, match="only PNG"):
        lc.attach_asset(
            rt.sf,
            pkg.id,
            b"<svg onload=alert(1)>",
            assets_dir=tmp_path / "assets",
            brief_id=brief.id,
        )
    with pytest.raises(ValueError, match="10 MB"):
        lc.attach_asset(
            rt.sf,
            pkg.id,
            PNG + b"0" * lc.MAX_ASSET_BYTES,
            assets_dir=tmp_path / "assets",
            brief_id=brief.id,
        )
    aid = lc.attach_asset(
        rt.sf,
        pkg.id,
        PNG,
        assets_dir=tmp_path / "assets",
        brief_id=brief.id,
        provider="manual",
        settings={"tool": "authorised design tool"},
    )
    with rt.sf() as s:
        asset = s.get(CreativeAsset, aid)
        assert asset is not None and asset.mime == "image/png" and asset.file_path.endswith(".png")
        assert Path(asset.file_path).parent.name == pkg.id and asset.generation_settings == {
            "tool": "authorised design tool"
        }
    # an upload alone never makes a package ready: a person approves the visual (Phase 2.5)
    assert only_package(rt).status == "awaiting_assets"


@pytest.mark.parametrize(
    ("fmt", "decision", "status"),
    [
        ("single_post", "save_for_later", "saved_for_later"),
        ("single_post", "reject", "rejected_by_planner"),
        ("build_update", "create", "saved_for_later"),
    ],
)
def test_planner_can_defer_or_reject_without_drafting(
    tmp_path: Path, fmt: str, decision: str, status: str
) -> None:
    scripted = Scripted(fmt, decision)
    rt = make_rt(tmp_path, scripted)
    run_pkg(rt)
    pkg = only_package(rt)
    assert pkg.status == status and pkg.primary_draft_id is None
    assert not [
        r for r in scripted.requests if r.task == "draft_candidates"
    ]  # no wasted generation


def test_headline_only_source_cannot_get_detailed_format() -> None:
    p = PackagePlan.model_validate(plan("paper_breakdown"))
    g = guard_plan(p, "Just a headline")
    assert g.plan.format == "discussion" and g.notes
    full = guard_plan(p, BODY, evidence="article")
    assert full.plan.format == "paper_breakdown"
    bait = guard_plan(
        PackagePlan.model_validate({**plan("single_post"), "cta": "Like and repost if you agree"}),
        BODY,
    )
    assert bait.plan.cta == ""


def test_spec_verification_strips_invented_numbers_and_first_person() -> None:
    spec = CreativeSpec.model_validate(
        {
            "message": "x message",
            "visual_hierarchy": ["a"],
            "layout": "simple",
            "dimensions": "1600x900",
            "aspect_ratio": "16:9",
            "typography": "sans",
            "brand_style": "clean",
            "must_include": [
                {"text": "I measured 92%", "quote": "reaches 92% of the accuracy of a 70B model"},
                {"text": "50% cheaper", "quote": "reaches 92% of the accuracy of a 70B model"},
            ],
            "alt_text": "a chart of results",
            "caption": "We built this in a week",
        }
    )
    fixed, ok, notes = verify_spec(spec, BODY)
    assert fixed.must_include == [] and not ok and fixed.caption == ""
    assert len(notes) == 3


# --- review feedback ------------------------------------------------------------------


def test_edit_on_approval_is_checked_and_recorded(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted("single_post"))
    run_pkg(rt)
    did = only_package(rt).primary_draft_id
    assert did
    with pytest.raises(ValueError, match="first-person"):
        decide(rt.sf, did, "approve", None, edited_text="I built this and it saved me hours.")
    decide(
        rt.sf,
        did,
        "approve",
        None,
        edited_text="Compact models now reach 92% of a far larger model's extraction accuracy.",
    )
    with rt.sf() as s:
        versions = list(
            s.scalars(
                select(DraftVersion).where(DraftVersion.draft_id == did).order_by(DraftVersion.seq)
            )
        )
    assert versions[-1].author == "human" and versions[-1].seq == 2
    rows = collect(rt.sf)
    assert any(r.edited for r in rows)


def test_reason_and_hook_classification() -> None:
    assert reason_categories("Too generic and the hook is weak") == ["generic", "weak_hook"]
    assert reason_categories("factually wrong") == ["inaccurate"]
    assert reason_categories(None) == []
    assert hook_type("Why do small models win?") == "question"
    assert hook_type("3 reasons small models win.") == "number"
    assert hook_type("Small models are not slower, but cheaper.") == "contrast"


# --- optimisation engine ------------------------------------------------------------------


def seed_feedback(
    rt: Runtime,
    niche_id: str | None,
    approved: int,
    rejected: int,
    reason: str | None = None,
    fmt: str = "take",
    when: datetime | None = None,
) -> None:
    created = (when or datetime.now(UTC)).replace(tzinfo=None)
    with rt.sf() as s:
        idea = Idea(origin="agent", text="synthetic", status="drafted")
        s.add(idea)
        s.flush()
        for i in range(approved + rejected):
            d = Draft(
                idea_id=idea.id,
                writer="content_pipeline",
                status="approved" if i < approved else "rejected",
                candidate_no=i + 1,
                niche_id=niche_id,
                created_at=created,
            )
            s.add(d)
            s.flush()
            s.add(
                DraftVersion(
                    draft_id=d.id,
                    seq=1,
                    author="provider:fake",
                    text=f"SYNTHETIC post {i}",
                    char_count=17,
                    payload={"format": fmt},
                )
            )
            s.add(
                Approval(
                    draft_id=d.id,
                    decision="approve" if i < approved else "reject",
                    reason=None if i < approved else reason,
                    created_at=created + timedelta(minutes=5),
                )
            )
        s.commit()


def niche_ids(rt: Runtime) -> list[str]:
    return [n.id for n in nz.list_niches(rt.sf) if n.status == "active"]


def active(rt: Runtime) -> StrategyVersion:
    with rt.sf() as s:
        v = s.scalar(select(StrategyVersion).where(StrategyVersion.status == "active"))
        assert v is not None
        return v


def test_no_change_without_enough_evidence(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted())
    a, _b = niche_ids(rt)[:2]
    seed_feedback(rt, a, 2, 1)  # below MIN_REVIEWS
    res = engine.optimise(rt.sf)
    assert not res.changed and active(rt).version == 1


def test_allocation_moves_conservatively_with_exploration_floor(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted())
    ids = niche_ids(rt)
    seed_feedback(rt, ids[0], 9, 1)
    seed_feedback(rt, ids[1], 1, 9)
    res = engine.optimise(rt.sf)
    assert res.changed and res.version == 2
    w = active(rt).params["niche_weights"]
    assert abs(sum(w.values()) - 1) < 1e-3
    assert w[ids[0]] > w[ids[1]]
    assert all(v >= 0.15 - 1e-6 for v in w.values())  # exploration floor
    assert w[ids[0]] - 0.25 <= engine.MAX_STEP + 0.02  # capped step from equal (0.25)
    assert any("share" in r["change"] for r in active(rt).rationale)  # explained


def test_guidance_added_from_repeated_rejection_reasons(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted())
    seed_feedback(rt, None, 2, 6, reason="too generic, vague")
    engine.optimise(rt.sf)
    g = active(rt).params["guidance"]
    assert "generic" in g["global"]


def test_steering_reaches_prompts(tmp_path: Path) -> None:
    scripted = Scripted("single_post")
    rt = make_rt(tmp_path, scripted)
    seed_feedback(rt, None, 2, 6, reason="generic")
    engine.optimise(rt.sf)
    run_pkg(rt)
    writer = next(r for r in scripted.requests if r.task == "draft_candidates")
    assert "LEARNED GUIDANCE" in writer.system and "Be specific" in writer.system


def test_manual_and_automatic_rollback(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted())
    ids = niche_ids(rt)
    seed_feedback(rt, ids[0], 9, 1)
    seed_feedback(rt, ids[1], 1, 9)
    engine.optimise(rt.sf)
    v2 = active(rt)
    # manual rollback to v1 settings creates v3
    with rt.sf() as s:
        v1 = s.scalar(select(StrategyVersion).where(StrategyVersion.version == 1))
        assert v1 is not None
        v1_id = v1.id
    assert engine.rollback_to(rt.sf, v1_id) == 3
    assert active(rt).params == {
        "niche_weights": {},
        "format_weights": {},
        "guidance": {"global": [], "niches": {}},
    }
    # roll forward to v2 settings, then approvals collapse after activation → automatic rollback
    engine.rollback_to(rt.sf, v2.id)
    before = active(rt).version
    seed_feedback(
        rt, ids[0], 0, 12, reason="generic", when=datetime.now(UTC) + timedelta(minutes=1)
    )
    result = engine.evaluate_and_maybe_rollback(rt.sf)
    assert result["status"] == "rolled back"
    after = active(rt)
    assert after.version == before + 1 and after.origin == "rollback"


def test_archive_only_by_approved_recommendation(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted())
    weak = niche_ids(rt)[3]
    seed_feedback(rt, weak, 0, 12, reason="off-topic")
    engine.optimise(rt.sf)
    with rt.sf() as s:
        rec = s.scalar(
            select(StrategyRecommendation).where(StrategyRecommendation.target_id == weak)
        )
        niche = s.get(Niche, weak)
        assert (
            rec is not None
            and rec.status == "pending"
            and niche is not None
            and niche.status == "active"
        )
        rec_id = rec.id
    engine.decide_recommendation(rt.sf, rec_id, approve=True)
    with rt.sf() as s:
        niche = s.get(Niche, weak)
        assert niche is not None and niche.status == "archived"


def test_policy_blocks_out_of_scope_changes() -> None:
    with pytest.raises(PolicyViolationError):
        validate_params({"niche_weights": {}, "automation_enabled": True})
    with pytest.raises(PolicyViolationError):
        validate_params(
            {"guidance": {"global": ["Write in first person about your startup"], "niches": {}}}
        )
    with pytest.raises(PolicyViolationError):
        validate_params({"niche_weights": {"x": 2.0}})
    assert validate_params(
        {
            "niche_weights": {"x": 0.5},
            "format_weights": {},
            "guidance": {"global": ["generic"], "niches": {}},
        }
    )


def test_allocation_order_follows_weights() -> None:
    order = engine.allocation_order({"a": 0.6, "b": 0.2, "c": 0.2}, ["a", "b", "c"], 5)
    assert order.count("a") == 3 and order.count("b") == 1 and order.count("c") == 1


def test_auto_run_uses_strategy_and_all_active_niches(tmp_path: Path) -> None:
    scripted = Scripted("single_post")
    rt = make_rt(tmp_path, scripted)
    for n in nz.list_niches(rt.sf):
        if n.name != "AI & Technology":
            nz.update_niche(
                rt.sf,
                n.id,
                nz.NicheInput.model_validate({"name": n.name, "source_keys": "arxiv_test"}),
                known_sources={"arxiv_test"},
            )
    ai = next(n.id for n in nz.list_niches(rt.sf) if n.name == "AI & Technology")
    nz.update_niche(
        rt.sf,
        ai,
        nz.NicheInput.model_validate({"name": "AI & Technology", "source_keys": "arxiv_test"}),
        known_sources={"arxiv_test"},
    )
    jobs.enqueue(
        rt.sf,
        JobKind.CONTENT_PIPELINE,
        ContentPipelinePayload(route="content_fake", packages=True, auto=True, max_topics=2),
    )
    assert rt.worker.run_once().status == "succeeded"  # type: ignore[union-attr]
    with rt.sf() as s:
        pkgs = list(s.scalars(select(ContentPackage)))
    assert len(pkgs) == 2 and len({p.niche_id for p in pkgs}) == 2 and all(p.niche_id for p in pkgs)


# --- analytics ------------------------------------------------------------------------


def row(**kw) -> FeedbackRow:
    base = dict(
        draft_id=new_id(),
        niche_id="n1",
        format="take",
        package_format="single_post",
        pillar="AI",
        topic="t",
        hook_type="statement",
        length=100,
        decision="approved",
        reasons=[],
        edited=False,
        hours_to_decision=1.0,
        has_visual=False,
        is_thread=False,
        has_source_link=False,
        source_category="research_papers",
        published=True,
        publish_bucket="morning (05-11 IST)",
        quality_flag=None,
    )
    base.update(kw)
    return FeedbackRow(**base)  # type: ignore[arg-type]


def test_analytics_exposure_guard_missing_values_and_flags() -> None:
    rows = [
        row(impressions=1000, likes=10, replies=5, reposts=2, bookmarks=3),
        row(
            impressions=50, likes=40, replies=40, reposts=40, bookmarks=40
        ),  # tiny exposure: excluded from rates
        row(
            impressions=2000, likes=None, replies=4, reposts=None, bookmarks=8
        ),  # engagement unknown
        row(
            impressions=90000,
            likes=5000,
            replies=0,
            reposts=900,
            bookmarks=0,
            quality_flag="inaccurate",
        ),  # viral but wrong
        row(published=False, decision="rejected"),
    ]
    (g,) = an.analyse(rows, "niche")
    assert (
        g.published == 4 and g.flagged == 1 and g.with_metrics == 3 and g.low_exposure_excluded == 1
    )
    assert g.rates["engagement"].n == 1 and g.rates["engagement"].mean == pytest.approx(0.02)
    assert g.rates["bookmark"].n == 2
    assert g.reviewed == 5 and g.approved == 4
    assert g.preliminary
    stats = engine.arm_stats(rows, lambda r: r.niche_id)
    assert stats["n1"].perf_fail >= 1  # flagged post counts against, never as a win


# --- monetisation -----------------------------------------------------------------------


def test_monetisation_requires_disclosure_and_shows_it(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted("single_post"))
    with pytest.raises(ValueError, match="disclosure"):
        mon.OpportunityInput(kind="affiliate", title="Tool affiliate")
    oid = mon.create_opportunity(
        rt.sf,
        mon.OpportunityInput(kind="affiliate", title="Tool affiliate", disclosure="Affiliate link"),
    )
    run_pkg(rt)
    pkg = only_package(rt)
    mon.link_package(rt.sf, pkg.id, oid)
    decide(rt.sf, pkg.primary_draft_id, "approve", None)  # type: ignore[arg-type]
    client = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    page = client.get("/calendar").text
    assert "Affiliate link" in page and "Mark published" in page
    m.MetricsInput(link_clicks=12, conversions=1, revenue_minor=49900)  # fields exist and validate


# --- dashboard ------------------------------------------------------------------------


def test_all_dashboard_areas_render_and_require_csrf(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted("comparison_graphic"))
    run_pkg(rt)
    pkg = only_package(rt)
    client = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    for path in (
        "/",
        "/niches",
        "/research",
        "/backlog",
        "/studio",
        f"/studio/{pkg.id}",
        "/creative",
        "/calendar",
        "/review",
        "/analytics",
        "/analytics?dimension=hook",
        "/experiments",
        "/optimisation",
        "/monetisation",
        "/performance",
        "/settings",
        "/results",
    ):
        assert client.get(path).status_code == 200, path
    token = client.cookies.get(CSRF_COOKIE)
    assert client.post("/optimisation/run").status_code == 403
    assert (
        client.post(
            "/optimisation/run", data={"csrf_token": token}, follow_redirects=False
        ).status_code
        == 303
    )
    with rt.sf() as s:
        brief = s.scalar(select(CreativeBrief))
    assert brief is not None
    r = client.post(
        f"/creative/{brief.id}/upload",
        data={"csrf_token": token, "provider": "manual"},
        files={"file": ("../../evil.png", PNG, "image/png")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with rt.sf() as s:
        asset = s.scalar(select(CreativeAsset))
    assert asset is not None and "evil" not in asset.file_path
    img = client.get(f"/assets/{asset.id}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert client.get("/assets/" + "0" * 26).status_code == 404
