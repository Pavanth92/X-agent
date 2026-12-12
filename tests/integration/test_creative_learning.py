"""Phase 2.5: evidence levels, arXiv ranking, creative production, asset review, learning.

Every model answer, image and metric here is SYNTHETIC. No image provider exists or is faked
as real: uploads are bytes made in this file.
"""

from __future__ import annotations

import json
import sqlite3
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from test_source_reliability import arxiv_rss, ingestor, only
from test_studio_optimiser import BODY, Scripted, make_rt, only_package, plan, run_pkg

from lgo.api.app import create_app
from lgo.api.security import CSRF_COOKIE
from lgo.content.editor import FactRecheck, Revision, assess
from lgo.content.evaluate import deterministic_checks
from lgo.content.packages import (
    DETAIL_FORMATS,
    FULL_TEXT_FORMATS,
    CreativeSpec,
    PackagePlan,
    guard_plan,
)
from lgo.content.pipeline import decide
from lgo.content.schemas import Candidate
from lgo.core.config import REPO_ROOT
from lgo.creative.production import (
    CarouselSpec,
    LineVerdicts,
    VideoSpec,
    apply_line_verdicts,
    image_prompt,
    produce,
    quotation_problems,
    repair_quote,
    required_slots,
    spec_model,
    verify,
)
from lgo.creative.providers import (
    CreativeFile,
    Design,
    ManualProvider,
    ProviderUnavailableError,
    load_creative,
)
from lgo.creative.quality import (
    CHECKLIST,
    ImageInfo,
    ReviewInput,
    assess_review,
    automatic_checks,
    image_info,
)
from lgo.db.migrate import downgrade_to, upgrade_to
from lgo.db.models import (
    PHASE25_TABLES,
    Approval,
    ContentPackage,
    CreativeAsset,
    CreativeBrief,
    Draft,
    DraftVersion,
    Idea,
    Niche,
    Source,
    SourceItem,
    SourceItemMeta,
    StrategyEvaluation,
    StrategyVersion,
)
from lgo.experiments import metrics as m
from lgo.research.enrich import item_evidence, source_text_for
from lgo.research.evidence import evidence_level, is_abstract_page, niche_relevance, overclaims
from lgo.research.sources import load_sources, parse_arxiv
from lgo.schemas.llm import JsonSchema, LLMRequest
from lgo.strategy import engine, evaluation
from lgo.strategy import performance as perf
from lgo.strategy.feedback import FeedbackRow
from lgo.studio import lifecycle as lc

ABS = "https://arxiv.org/abs/2612.00001"
QUOTE = "reaches 92% of the accuracy of a 70B model"
DESIGN = Design()


# --- evidence ---------------------------------------------------------------------------


def test_an_abstract_is_never_a_full_article() -> None:
    page = "x" * 5000
    assert evidence_level("Title", None) == "headline"
    assert evidence_level("Title\n" + "a" * 130, None) == "summary"
    assert evidence_level("Title\n" + "a" * 130, page, "https://github.blog/post") == "article"
    assert evidence_level("Title\n" + "a" * 130, page, ABS) == "summary"
    assert evidence_level("Title", page, ABS) == "summary"
    assert is_abstract_page("http://arxiv.org/abs/2612.1v2")
    assert not is_abstract_page("https://arxiv.org/pdf/2612.1")
    assert not is_abstract_page("https://arxiv.org.evil.example/abs/1")


def test_stored_abstract_page_is_not_used_as_article_text(session_factory) -> None:
    with session_factory() as s:
        src = Source(kind="arxiv", name="a", url="https://rss.arxiv.org/rss/cs.AI")
        s.add(src)
        s.flush()
        it = SourceItem(
            source_id=src.id,
            external_id="1",
            text="Paper\n" + "Abstract sentence. " * 10,
            url=ABS,
            content_hash="h",
        )
        s.add(it)
        s.flush()
        s.add(
            SourceItemMeta(
                item_id=it.id,
                article_url=ABS,
                article_text="page " * 300,
                article_status="fetched",
                evidence_level="summary",
                story_key="k",
            )
        )
        s.commit()
        assert item_evidence(s, it) == "summary"
        assert "ORIGINAL ARTICLE" not in source_text_for(s, it)


@pytest.mark.parametrize(("fmt", "alt"), sorted(FULL_TEXT_FORMATS.items()))
def test_full_text_formats_need_the_full_text(fmt: str, alt: str) -> None:
    p = PackagePlan.model_validate(plan(fmt))
    g = guard_plan(p, BODY, evidence="summary")
    assert g.plan.format == alt and "abstract or summary" in g.notes[0]
    assert guard_plan(p, BODY, evidence="article").plan.format == fmt


@pytest.mark.parametrize("fmt", sorted(DETAIL_FORMATS))
def test_headline_never_gets_a_detailed_format_or_visual(fmt: str) -> None:
    g = guard_plan(
        PackagePlan.model_validate(plan(fmt, needs_asset=True)), BODY, evidence="headline"
    )
    assert g.plan.format not in DETAIL_FORMATS and not g.plan.needs_asset


def test_visuals_are_not_forced_on_text_packages() -> None:
    for fmt in ("single_post", "thread", "news_update"):
        g = guard_plan(PackagePlan.model_validate(plan(fmt)), BODY, evidence="summary")
        assert not g.plan.needs_asset
    odd = PackagePlan.model_validate(
        {**plan("news_update", needs_asset=True), "asset_kind": "demo_video"}
    )
    assert not guard_plan(odd, BODY, evidence="article").plan.needs_asset


def test_abstract_cannot_be_presented_as_the_full_paper() -> None:
    for bad in (
        "A full breakdown of the paper shows how small models win.",
        "After reading the paper, the trade-off is clear.",
        "See Table 3 for how the small model compares.",
    ):
        assert overclaims(bad, "summary"), bad
        cand = Candidate(text=bad + " It matters for small teams today.", format="take", claims=[])
        assert deterministic_checks(1, cand, BODY, [], "summary").hard_fails
        assert not overclaims(bad, "article")
    rev = Revision.model_validate(
        {"text": "Reading the full paper shows compact models do well.", "changes": "hook"}
    )
    ok = FactRecheck(factual="supported", same_meaning=True)
    assert not assess(
        rev, "Compact models do well on extraction.", BODY, [], ok, "summary"
    ).accepted


# --- arXiv ranking ------------------------------------------------------------------------


def test_papers_are_ranked_by_niche_not_feed_order(session_factory) -> None:
    def paper(n: int, title: str, body: str) -> str:
        return (
            f"<item><title>{title}</title><link>https://arxiv.org/abs/2612.1000{n}</link>"
            f"<description>arXiv:2612.1000{n}v1 Announce Type: new \nAbstract: {body}</description>"
            f"<guid>oai:arXiv.org:2612.1000{n}v1</guid></item>"
        )

    feed = arxiv_rss(
        paper(1, "Protein folding at scale", "Molecules and proteins."),
        paper(2, "Casino gambling agents for small teams", "Coding agents for gambling."),
        paper(3, "Planning survey", "Mentions coding agents once."),
        paper(4, "Coding agents for small teams", "Tool use and coding agents."),
    )
    with session_factory() as s:
        for n in s.scalars(select(Niche)):
            n.status = "paused"
        s.add(
            Niche(
                name="N",
                core_topics=["coding agents", "small teams"],
                keywords=["tool use"],
                excluded_topics=["gambling"],
                status="active",
            )
        )
        s.commit()
    cfg = load_sources(REPO_ROOT / "config" / "sources.yaml")
    sc = only(cfg, "arxiv_ai").model_copy(update={"max_items": 2})

    import httpx

    ing = ingestor(session_factory, lambda r: httpx.Response(200, content=feed), cfg)
    rep = ing.ingest(sc, ing.sync_sources(cfg)["arxiv_ai"])
    assert rep.parsed == 4 and rep.added == 2
    with session_factory() as s:
        titles = {t.split("\n")[0] for t in s.scalars(select(SourceItem.text))}
    assert titles == {"Coding agents for small teams", "Planning survey"}
    assert len(parse_arxiv(feed)) == 4


def test_relevance_is_bounded_and_respects_exclusions() -> None:
    n = [(["coding agents"], ["gambling"])]
    assert niche_relevance("Coding agents", "x", n) > niche_relevance("x", "coding agents", n) > 0
    assert niche_relevance("Coding agents and gambling", "", n) == 0
    assert niche_relevance("x", "agents", n) == 0  # half a term is not a match
    assert niche_relevance("t", "b", []) == 0


# --- creative briefs -----------------------------------------------------------------------


def graphic(**kw) -> CreativeSpec:
    return CreativeSpec.model_validate(
        {
            "message": "A compact model comes close to a large one",
            "visual_hierarchy": ["headline", "bars"],
            "layout": "two bars",
            "dimensions": "10x10",
            "aspect_ratio": "1:1",
            "typography": "any",
            "brand_style": "any",
            "must_include": [{"text": "92% of the accuracy", "quote": QUOTE}],
            "alt_text": "Two bars comparing two models",
            **kw,
        }
    )


def test_graphic_brief_is_verified_and_prompt_uses_only_verified_text() -> None:
    spec, ok, notes = verify(
        "infographic",
        graphic(labels=["Compact model", "Used by 5000 teams"], caption="I love this"),
        BODY,
        "summary",
        DESIGN,
    )
    assert spec is not None and not ok
    assert spec["labels"] == ["Compact model"] and spec["caption"] == ""
    assert any("5000" in n for n in notes)
    assert spec["dimensions"] == "1600x900" and spec["aspect_ratio"] == "16:9"
    prompt = image_prompt("infographic", spec, DESIGN)
    assert "92% of the accuracy" in prompt and "5000" not in prompt
    assert "exactly as written and nothing else" in prompt and "No logos" in prompt


def test_invented_number_in_the_message_drops_the_brief() -> None:
    spec, _, notes = verify(
        "image", graphic(message="Costs fell 87% this year"), BODY, "summary", DESIGN
    )
    assert spec is None and "87" in notes[-1]


def test_chart_needs_two_verified_data_points() -> None:
    good = {"label": "Compact model", "value": "92%", "quote": QUOTE}
    bad = {"label": "Other", "value": "55%", "quote": QUOTE}
    spec, _, notes = verify("chart", graphic(data_points=[good, bad]), BODY, "summary", DESIGN)
    assert spec is None and "two verified data points" in notes[-1]
    second = {"label": "Parameters", "value": "4B", "quote": "a 4B parameter model reaches 92%"}
    spec, _, _ = verify("chart", graphic(data_points=[good, second]), BODY, "summary", DESIGN)
    assert spec is not None and len(spec["data_points"]) == 2
    assert (
        guard_plan(
            PackagePlan.model_validate(plan("data_visualisation")), "Words only. " * 30
        ).plan.format
        == "single_post"
    )


SAID = (
    "The lead author, Dr Mira Sen, said “small models are ready for real extraction work” on Monday. "
    + BODY
)


def test_quote_card_needs_a_real_quotation_by_a_named_speaker() -> None:
    real = "small models are ready for real extraction work"
    assert quotation_problems(real, "Mira Sen", SAID) == []
    assert quotation_problems(real, "Someone Else", SAID)
    assert quotation_problems("The method uses constrained decoding", "Mira Sen", SAID)
    q = {"text": real, "speaker": "Mira Sen"}
    spec, _, _ = verify("quote_card", graphic(quotation=q), SAID, "summary", DESIGN)
    assert spec is not None and spec["dimensions"] == "1080x1080"
    spec, _, _ = verify("quote_card", graphic(quotation=q), BODY, "summary", DESIGN)
    assert spec is None
    g = guard_plan(PackagePlan.model_validate(plan("quote_card")), BODY, evidence="summary")
    assert g.plan.format == "single_post"


def test_carousel_slides_are_checked_one_by_one() -> None:
    def slide(h: str, body: str = "", quote: str = "") -> dict:
        return {"heading": h, "body": body, "visual": "simple shape", "quote": quote}

    spec = CarouselSpec.model_validate(
        {
            "message": "How a compact model keeps up",
            "slides": [
                slide("Small but close"),
                slide("The result", "92% of the larger model's accuracy", QUOTE),
                slide("Invented", "Adopted by 300 firms", QUOTE),
                slide("No source", "It is cheap to run", "never said this anywhere"),
            ],
            "alt_text": "Carousel about compact models",
        }
    )
    out, ok, notes = verify("carousel", spec, BODY, "summary", DESIGN)
    assert out is not None and not ok and len(out["slides"]) == 2 and len(notes) == 2
    assert required_slots("carousel", out) == [1, 2]
    prompts = [image_prompt("carousel", out, DESIGN, i) for i in (1, 2)]
    assert all(DESIGN.consistency in p for p in prompts) and "Slide 2 of 2" in prompts[1]
    with pytest.raises(ValidationError):  # X allows four images
        CarouselSpec.model_validate({**spec.model_dump(), "slides": [slide("abc")] * 5})


def scene(narration: str, quote: str = "", seconds: int = 4) -> dict:
    return {"visual": "screen", "narration": narration, "seconds": seconds, "quote": quote}


def video(scenes: list[dict], **kw) -> VideoSpec:
    return VideoSpec.model_validate(
        {
            "message": "Compact models keep up",
            "hook": "A small model keeps up",
            "scenes": scenes,
            "editing": ["Cut on each sentence"],
            "thumbnail_idea": "Two bars of similar height",
            "thumbnail_text": "Small keeps up",
            "alt_text": "Video about compact models",
            **kw,
        }
    )


def test_storyboard_structure_timing_and_facts() -> None:
    long = " ".join(["word"] * 30)
    out, ok, notes = verify(
        "video_script",
        video(
            [
                scene("A compact model keeps up."),
                scene("It reaches 92% of the accuracy.", QUOTE),
                scene("It was used 700 times.", QUOTE),
                scene("It reaches 92% of the accuracy."),  # number without a quote
                scene(long),
            ]
        ),
        BODY,
        "summary",
        DESIGN,
    )
    assert out is not None and not ok
    assert [s["number"] for s in out["scenes"]] == [1, 2, 3]
    assert out["scenes"][2]["seconds"] == 10  # 30 words need 10 seconds
    assert out["total_seconds"] == 18 <= 60
    assert out["dimensions"] == "1080x1920" and len(notes) == 3
    assert image_prompt("video_script", out, DESIGN).count("Small keeps up") == 1


def test_video_over_the_limit_or_too_thin_is_dropped() -> None:
    out, _, notes = verify(
        "video_script", video([scene("Talk.", seconds=30)] * 3), BODY, "summary", DESIGN
    )
    assert out is None and any("60s limit" in n for n in notes)


def test_screen_recording_needs_source_backed_steps() -> None:
    scenes = [scene("First part."), scene("Second part."), scene("Third part.")]
    out, _, notes = verify(
        "screen_recording",
        video(
            scenes, recording_steps=[{"text": "Click Export", "quote": "click the export button"}]
        ),
        BODY,
        "article",
        DESIGN,
    )
    assert out is None and "recording step" in notes[-1]
    out, _, _ = verify(
        "screen_recording",
        video(
            scenes,
            recording_steps=[
                {
                    "text": "Show constrained decoding",
                    "quote": "The method uses constrained decoding",
                }
            ],
        ),
        BODY,
        "article",
        DESIGN,
    )
    assert out is not None and len(out["recording_steps"]) == 1


def test_empty_or_copied_briefs_are_not_usable() -> None:
    spec, _, notes = verify("infographic", graphic(must_include=[]), BODY, "summary", DESIGN)
    assert spec is None and "no verified fact" in notes[-1]
    lifted = "The method uses constrained decoding and a small validation set, and the authors release code"
    slides = [
        {"heading": "One", "visual": "v v v"},
        {"heading": "Two", "visual": "v v v", "body": lifted, "quote": QUOTE},
    ]
    c = CarouselSpec.model_validate(
        {"message": "About models", "slides": slides, "alt_text": "carousel of two"}
    )
    out, _, notes = verify("carousel", c, BODY, "summary", DESIGN)
    assert out is None and "copies the source" in notes[0]


def verdicts(*v: str) -> LineVerdicts:
    return LineVerdicts.model_validate(
        {"lines": [{"number": i, "verdict": x} for i, x in enumerate(v, 1)]}
    )


def test_failed_brief_is_retried_once_with_its_problems() -> None:
    seen: list[str] = []

    def gen(always_bad: bool):
        def call(req: LLMRequest, model: type) -> object:
            if model is LineVerdicts:
                return verdicts("supported")
            seen.append(req.messages[0].content)
            return graphic(must_include=[]) if always_bad or len(seen) == 1 else graphic()

        return call

    spec, ok, _ = produce(gen(False), "infographic", BODY, "m m m", "", DESIGN, "summary")  # type: ignore[arg-type]
    assert spec is not None and ok and len(seen) == 2 and "no verified fact" in seen[1]
    seen.clear()
    spec, _, _ = produce(gen(True), "infographic", BODY, "m m m", "", DESIGN, "summary")  # type: ignore[arg-type]
    assert spec is None and len(seen) == 2  # bounded


def test_lines_the_recheck_rejects_are_dropped_even_with_a_real_quote() -> None:
    scenes = [scene(t, QUOTE) for t in ("One part.", "Two part.", "Three part.", "Not said.")]
    out, _, _ = verify("video_script", video(scenes), BODY, "summary", DESIGN)
    assert out is not None
    notes: list[str] = []
    fixed = apply_line_verdicts(
        "video_script",
        out,
        verdicts("supported", "supported", "supported", "unclear", "unsupported"),
        notes,
    )
    assert fixed is not None and len(fixed["scenes"]) == 3 and fixed["total_seconds"] == 12
    assert "please verify" in notes[0] and "Not said" in notes[1]
    bad = verdicts("supported", "unsupported", "unsupported", "supported", "supported")
    assert apply_line_verdicts("video_script", out, bad, []) is None
    boiler = BODY + " The post Models appeared first on The Blog."
    spec, _, _ = verify(
        "video_script",
        video([*scenes[:2], scene("Filler.", "The post Models appeared first on The Blog.")]),
        boiler,
        "summary",
        DESIGN,
    )
    assert spec is None


def test_nearly_verbatim_quotes_are_replaced_by_the_source_sentence() -> None:
    near = "The method uses constrained decoding with a small validation set, and the authors release code under open licence."
    fixed = repair_quote(near, BODY)
    assert fixed in BODY and fixed.startswith("The method uses")
    assert repair_quote(QUOTE, BODY) == QUOTE
    wrong = "We show that a 4B parameter model reaches 95% of the accuracy of a 70B model on JSON extraction benchmarks while running on a laptop GPU."
    assert repair_quote(wrong, BODY) == wrong  # another number is never repaired
    other = "The company announced record revenue and a new office in another city."
    assert repair_quote(other, BODY) == other


def test_a_bad_hook_is_replaced_not_fatal_and_is_rechecked() -> None:
    scenes = [scene(t, QUOTE) for t in ("One part.", "Two part.", "Three part.")]
    out, ok, notes = verify(
        "video_script", video(scenes, hook="In 60 seconds I show why"), BODY, "summary", DESIGN
    )
    assert out is not None and not ok and out["hook"] == "One part."
    assert "hook replaced" in notes[0]
    again = apply_line_verdicts(
        "video_script",
        {**out, "hook": "Not supported"},
        verdicts("unsupported", "supported", "supported", "supported"),
        [],
    )
    assert again is not None and again["hook"] == "One part." and len(again["scenes"]) == 3


def test_every_kind_has_a_model() -> None:
    assert spec_model("carousel") is CarouselSpec
    assert spec_model("demo_video") is VideoSpec and spec_model("image") is CreativeSpec
    with pytest.raises(ValidationError):
        spec_model("release_card").model_validate(graphic(must_include=[]).model_dump())


# --- providers -------------------------------------------------------------------------------


def test_only_manual_providers_exist_and_api_cannot_be_switched_on() -> None:
    cfg = load_creative(REPO_ROOT / "config" / "creative.yaml")
    providers = cfg.available()
    assert providers and all(isinstance(p, ManualProvider) for p in providers)
    assert not any(p.can_generate for p in providers)
    with pytest.raises(ProviderUnavailableError):
        providers[0].generate("anything")
    assert providers[0].prepare("the prompt").prompt == "the prompt"
    with pytest.raises(ValidationError, match="none is approved"):
        CreativeFile.model_validate(
            {"providers": {"gemini_api": {"kind": "api", "label": "Gemini API", "enabled": True}}}
        )


# --- assets ------------------------------------------------------------------------------------


def png(w: int = 1600, h: int = 900, salt: bytes = b"") -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", w, h)
        + b"\x08\x02\x00\x00\x00"
        + salt
        + b"\x00" * 32
    )


MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
YES = {k: "yes" for k, _, _ in CHECKLIST}


def good_review(text: str = "92% of the larger model's accuracy") -> ReviewInput:
    return ReviewInput(answers=dict(YES), visible_text=text)


def test_image_sizes_are_read_from_headers() -> None:
    assert image_info(png(1200, 675), "image/png") == ImageInfo(1200, 675)
    gif = b"GIF89a" + struct.pack("<HH", 640, 360) + b"\x00" * 20
    assert image_info(gif, "image/gif") == ImageInfo(640, 360)
    jpeg = (
        b"\xff\xd8\xff\xe0\x00\x10"
        + b"\x00" * 14
        + b"\xff\xc0\x00\x11\x08"
        + struct.pack(">HH", 720, 1280)
        + b"\x03"
        + b"\x00" * 20
    )
    assert image_info(jpeg, "image/jpeg") == ImageInfo(1280, 720)
    webp = (
        b"RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00"
        + (1079).to_bytes(3, "little")
        + (1349).to_bytes(3, "little")
    )
    assert image_info(webp, "image/webp") == ImageInfo(1080, 1350)
    assert image_info(b"\x89PNG\r\n\x1a\n", "image/png") == ImageInfo(None, None)


def test_automatic_checks() -> None:
    def run(info: ImageInfo, t: str = "image", kind: str = "infographic", slot: int = 0) -> dict:
        return automatic_checks(info, t, kind, slot, "alt")

    assert run(ImageInfo(1600, 900))["fails"] == []
    assert "too small" in run(ImageInfo(300, 200))["fails"][0]
    assert "could not be read" in run(ImageInfo(None, None))["fails"][0]
    assert "differs from the brief" in run(ImageInfo(1200, 1200))["warnings"][0]
    assert run(ImageInfo(None, None), "video")["fails"] == ["this slot needs an image, not a video"]
    assert "MP4" in run(ImageInfo(1600, 900), "image", "video_script")["fails"][0]
    assert run(ImageInfo(None, None), "video", "video_script")["fails"] == []
    assert any("person" in x for x in run(ImageInfo(1600, 900))["not_checked"])


def test_review_rules() -> None:
    spec = {"must_include": [{"text": "92% of the accuracy", "quote": QUOTE}]}

    def check(rv: ReviewInput, fails: list[str] | None = None):
        return assess_review(rv, {"fails": fails or []}, "infographic", spec, BODY)

    assert check(good_review("92% of the accuracy")).approved
    assert not check(ReviewInput(answers=dict(YES))).approved  # nothing typed
    assert not check(good_review("97% of the accuracy")).approved  # fabricated number
    assert not check(good_review("92% of the accuracy"), ["too small"]).approved
    for key, _, na_ok in CHECKLIST:
        rv = ReviewInput(answers={**YES, key: "no"}, visible_text="plain words")
        assert not check(rv).approved
        na = ReviewInput(answers={**YES, key: "na"}, visible_text="plain words")
        assert check(na).approved is na_ok
    assert not check(ReviewInput({**YES, "numbers": "na"}, "92% of the accuracy")).approved
    missing = check(good_review("Something else"))
    assert missing.approved and "not seen" in missing.warnings[0]
    assert check(good_review("92% of 70B accuracy")).warnings[-1].startswith("numbers that are not")


def visual_package(tmp_path: Path):
    rt = make_rt(tmp_path, Scripted("comparison_graphic"))
    run_pkg(rt)
    pkg = only_package(rt)
    with rt.sf() as s:
        brief = s.scalar(select(CreativeBrief))
    assert brief is not None and pkg.primary_draft_id
    return rt, pkg, brief, pkg.primary_draft_id


def upload(rt, pkg, brief, tmp_path: Path, data: bytes, **kw) -> str:
    return lc.attach_asset(
        rt.sf, pkg.id, data, assets_dir=tmp_path / "assets", brief_id=brief.id, **kw
    )


def test_package_waits_for_visual_approval_and_keeps_versions(tmp_path: Path) -> None:
    rt, pkg, brief, draft_id = visual_package(tmp_path)
    assert pkg.evidence_level == "summary"
    decide(rt.sf, draft_id, "approve", None)
    a1 = upload(
        rt, pkg, brief, tmp_path, png(salt=b"1"), provider="gemini_app", settings={"tool": "x"}
    )
    assert only_package(rt).status == "awaiting_assets"  # an upload alone is not enough
    with rt.sf() as s:
        a = s.get(CreativeAsset, a1)
        assert a is not None
        assert (a.version, a.width, a.height, a.asset_type, a.provider, a.status) == (
            1,
            1600,
            900,
            "image",
            "gemini_app",
            "pending",
        )
    bad = lc.review_asset(rt.sf, a1, ReviewInput(answers={}), approve=True)
    assert not bad.approved and only_package(rt).status == "awaiting_assets"
    assert lc.review_asset(rt.sf, a1, good_review(), approve=True).approved
    assert only_package(rt).status == "ready"

    a2 = upload(rt, pkg, brief, tmp_path, png(salt=b"2"))
    with rt.sf() as s:
        assert s.get(CreativeAsset, a1).status == "approved"  # type: ignore[union-attr]
        assert s.get(CreativeAsset, a2).version == 2  # type: ignore[union-attr]
    lc.review_asset(rt.sf, a2, good_review(), approve=True)
    with rt.sf() as s:
        assert s.get(CreativeAsset, a1).status == "replaced"  # type: ignore[union-attr]
        assert Path(s.get(CreativeAsset, a1).file_path).exists()  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="already"):
        lc.review_asset(rt.sf, a1, good_review(), approve=True)
    lc.withdraw_asset(rt.sf, a2)
    assert only_package(rt).status == "awaiting_assets"


def test_rejected_visual_keeps_waiting_and_brief_can_be_dropped(tmp_path: Path) -> None:
    rt, pkg, brief, draft_id = visual_package(tmp_path)
    decide(rt.sf, draft_id, "approve", None)
    a1 = upload(rt, pkg, brief, tmp_path, png())
    lc.review_asset(rt.sf, a1, ReviewInput(answers={}), approve=False)
    assert only_package(rt).status == "awaiting_assets"
    lc.discard_brief(rt.sf, brief.id)
    assert only_package(rt).status == "ready" and not only_package(rt).needs_asset
    with pytest.raises(ValueError, match="discarded"):
        upload(rt, pkg, brief, tmp_path, png())


def test_package_made_ready_before_visual_approval_cannot_be_published(tmp_path: Path) -> None:
    rt, pkg, brief, draft_id = visual_package(tmp_path)
    decide(rt.sf, draft_id, "approve", None)
    upload(rt, pkg, brief, tmp_path, png())
    with rt.sf() as s:
        s.get(ContentPackage, pkg.id).status = "ready"  # type: ignore[union-attr]
        s.commit()
    with pytest.raises(ValueError, match="needs your approval"):
        lc.mark_published(
            rt.sf,
            pkg.id,
            m.PublicationInput(post_ref="12345678", published_at_ist=datetime(2026, 12, 1, 9)),
            m.MetricsInput(),
            handle="your_handle",
        )


def test_performance_page_cannot_skip_visual_approval(tmp_path: Path) -> None:
    rt, pkg, brief, draft_id = visual_package(tmp_path)
    decide(rt.sf, draft_id, "approve", None)
    upload(rt, pkg, brief, tmp_path, png())
    pub = m.PublicationInput(post_ref="12345678", published_at_ist=datetime(2026, 12, 1, 9))
    with pytest.raises(ValueError, match="ready"):
        lc.record_for_draft(rt.sf, draft_id, pub, m.MetricsInput(), handle="your_handle")


def test_carousel_needs_every_slide_approved(tmp_path: Path) -> None:
    rt, pkg, brief, draft_id = visual_package(tmp_path)
    with rt.sf() as s:
        b = s.get(CreativeBrief, brief.id)
        assert b is not None
        b.kind = "carousel"
        b.spec = {
            "slides": [
                {"heading": "One", "body": "", "visual": "v"},
                {"heading": "Two", "body": "", "visual": "v"},
            ]
        }
        s.commit()
    decide(rt.sf, draft_id, "approve", None)
    with pytest.raises(ValueError, match="slide or slot"):
        upload(rt, pkg, brief, tmp_path, png(1080, 1350), slot=3)
    for slot, word in ((1, "One"), (2, "Two")):
        assert only_package(rt).status == "awaiting_assets"
        a = upload(rt, pkg, brief, tmp_path, png(1080, 1350, bytes([slot])), slot=slot)
        assert lc.review_asset(rt.sf, a, good_review(word), approve=True).approved
    assert only_package(rt).status == "ready"


def test_video_upload_type_and_slot(tmp_path: Path) -> None:
    rt, pkg, brief, _ = visual_package(tmp_path)
    with rt.sf() as s:
        b = s.get(CreativeBrief, brief.id)
        assert b is not None
        b.kind, b.spec = "video_script", {"scenes": []}
        s.commit()
    a = upload(rt, pkg, brief, tmp_path, MP4)
    with rt.sf() as s:
        row = s.get(CreativeAsset, a)
        assert row is not None and row.mime == "video/mp4" and row.checks["fails"] == []
    assert lc.sniff_media(b"\x00\x00\x00\x18ftypevil" + b"\x00" * 20) is None
    img = upload(rt, pkg, brief, tmp_path, png())
    assert not lc.review_asset(rt.sf, img, good_review("x"), approve=True).approved


def test_dashboard_flow_and_guards(tmp_path: Path) -> None:
    rt, pkg, brief, _ = visual_package(tmp_path)
    client = TestClient(create_app(rt), base_url=f"http://127.0.0.1:{rt.settings.port}")
    page = client.get(f"/studio/{pkg.id}").text
    assert "abstract or summary only" in page and "Prompt to paste" in page
    assert "Approve package" in page and f"/studio/{pkg.id}" in client.get("/review").text
    token = client.cookies.get(CSRF_COOKIE)
    form = {"csrf_token": token, "provider": "other_tool", "slot": "0", "back": f"/studio/{pkg.id}"}
    files = {"file": ("x.png", png(), "image/png")}
    url = f"/creative/{brief.id}/upload"
    assert client.post(url, files=files).status_code == 403
    assert client.post(url, data={**form, "provider": "openai_api"}, files=files).status_code == 422
    r = client.post(url, data=form, files=files, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/studio/{pkg.id}"
    r = client.post(
        url, data={**form, "back": "//evil.example"}, files=files, follow_redirects=False
    )
    assert r.headers["location"] == "/creative"
    with rt.sf() as s:
        a = s.scalar(select(CreativeAsset).order_by(CreativeAsset.version))
    assert a is not None and "prompt" in a.generation_settings
    assert "no, uploaded" in a.generation_settings["generated_by_this_app"]
    review = f"/creative/assets/{a.id}/review"
    r = client.post(review, data={"csrf_token": token, "decision": "approve"})
    assert r.status_code == 422 and "not confirmed" in r.text
    answers = {f"q_{k}": "yes" for k in YES}
    r = client.post(
        review,
        data={
            "csrf_token": token,
            "decision": "approve",
            "visible_text": "92% accuracy",
            **answers,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    for path in ("/creative", "/optimisation", "/analytics", "/research", f"/studio/{pkg.id}"):
        assert client.get(path).status_code == 200, path
    assert "learning is limited to editorial feedback" in client.get("/optimisation").text
    assert "nothing can be compared" in client.get("/analytics").text


class BadBrief(Scripted):
    def __call__(self, req: LLMRequest, schema: JsonSchema | None) -> str:
        if req.task == "creative_brief":
            return json.dumps({"nonsense": True})
        return super().__call__(req, schema)


def test_unusable_brief_falls_back_to_a_post(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, BadBrief("comparison_graphic"))
    run_pkg(rt)
    pkg = only_package(rt)
    assert pkg.status == "in_review" and pkg.format == "single_post" and not pkg.needs_asset
    assert any("without a visual" in n for n in pkg.body["notes"])


# --- performance learning -----------------------------------------------------------------------


def row(i: int, arm: str = "a", **kw) -> FeedbackRow:
    base = {
        "draft_id": f"{arm}{i}",
        "niche_id": arm,
        "format": "take",
        "package_format": None,
        "pillar": None,
        "topic": None,
        "hook_type": "statement",
        "length": 100,
        "decision": "approved",
        "reasons": [],
        "edited": False,
        "hours_to_decision": 1.0,
        "has_visual": False,
        "is_thread": False,
        "has_source_link": False,
        "source_category": None,
        "published": True,
        "publish_bucket": None,
        "quality_flag": None,
        "impressions": 1000,
        "replies": 5,
        "reposts": 5,
        "bookmarks": 5,
    }
    return FeedbackRow(**{**base, **kw})


def arm(name: str, n: int, value: int) -> list[FeedbackRow]:
    return [row(i, name, replies=value + i % 3, reposts=value, bookmarks=value) for i in range(n)]


def test_likes_and_impressions_alone_never_score() -> None:
    assert (
        perf.audience_scores([row(1, replies=None, reposts=None, bookmarks=None, likes=9999)]) == {}
    )
    quiet, loud = row(1, likes=0, impressions=1000), row(2, likes=90000, impressions=1000)
    scores = perf.audience_scores([quiet, loud])
    assert scores["a1"] == scores["a2"]


def test_missing_metrics_are_skipped_not_zero() -> None:
    partial = row(1, bookmarks=None, follows=5)
    assert "a1" in perf.audience_scores([partial, row(2, follows=1)])
    assert "a1" not in perf.audience_scores([row(1, bookmarks=None)])  # only two metrics
    assert perf.audience_scores([row(1, impressions=50)]) == {}
    assert perf.audience_scores([row(1, quality_flag="misleading")]) == {}
    assert perf.commercial_scores([row(1)]) == {}
    assert set(perf.commercial_scores([row(1, link_clicks=3), row(2, link_clicks=1)])) == {
        "a1",
        "a2",
    }


def test_one_viral_post_is_flagged_and_cannot_dominate() -> None:
    rows = [row(i, impressions=900 + 10 * i) for i in range(9)]
    viral = row(99, impressions=5_000_000, replies=500_000, reposts=500_000, bookmarks=500_000)
    assert perf.outliers([*rows, viral]) == ["a99"]
    assert max(perf.audience_scores([*rows, viral]).values()) <= 1.0


def test_no_premature_winner() -> None:
    def key(r: FeedbackRow) -> str | None:
        return r.niche_id

    assert perf.verdict([], key).winner is None
    small = perf.verdict(arm("a", 5, 50) + arm("b", 5, 1), key)
    assert small.winner is None and "Too early" in small.text
    same = perf.verdict(arm("a", 14, 5) + arm("b", 14, 5), key)
    assert same.winner is None and "No clear winner" in same.text
    clear = perf.verdict(arm("a", 15, 50) + arm("b", 15, 1), key)
    assert clear.winner == "a" and "not a controlled test" in clear.text


def test_three_signals_stay_separate_and_grow_with_sample_size() -> None:
    few = engine.ArmStat("x", approved=9, rejected=1, perf_success=0, perf_fail=4)
    assert few.score == few.editorial  # below MIN_PERF audience data has no say
    some = engine.ArmStat("x", approved=9, rejected=1, perf_success=0, perf_fail=5)
    many = engine.ArmStat("x", approved=9, rejected=1, perf_success=0, perf_fail=15)
    assert many.score < some.score < some.editorial
    comm = engine.ArmStat("x", approved=9, rejected=1, comm_success=8)
    assert comm.score > comm.editorial - 1e-9 and comm.evidence()["commercial_estimate"] == 0.9
    ev = some.evidence()
    assert ev["approval_estimate"] != ev["audience_estimate"] and ev["commercial_estimate"] is None


def test_exploration_floor_holds_with_performance_data() -> None:
    stats = engine.arm_stats(arm("a", 20, 50) + arm("b", 20, 1), lambda r: r.niche_id)
    w, changes = engine.rebalance({}, stats, ["a", "b", "c"])
    assert w["a"] > w["b"] and changes
    assert all(v >= engine.EXPLORATION_FLOOR - 0.01 for v in w.values())
    assert abs(w["a"] - 1 / 3) <= engine.MAX_STEP + 0.02


# --- evaluation records ------------------------------------------------------------------------


def counts(reviews: int, approved: int, posts: int, above: int) -> dict:
    return {
        "editorial": {"reviews": reviews, "approved": approved},
        "audience": {"posts": posts, "above_median": above},
        "commercial": {"posts": 0, "above_median": 0},
    }


def test_conclusions_need_enough_performance_data() -> None:
    j = evaluation.judge
    assert j(counts(50, 50, 50, 50), None)[0] == "insufficient_data"
    assert j(counts(5, 5, 0, 0), counts(5, 0, 0, 0))[0] == "insufficient_data"
    verdict, text, _ = j(counts(30, 30, 3, 3), counts(30, 5, 3, 0))
    assert verdict == "editorial_only" and "limited to editorial feedback" in text
    assert "nothing about audience" in text
    assert j(counts(30, 15, 15, 8), counts(30, 15, 15, 7))[0] == "no_clear_change"
    assert j(counts(30, 15, 15, 14), counts(30, 15, 15, 2))[0] == "improved"
    assert j(counts(30, 15, 15, 2), counts(30, 15, 15, 14))[0] == "worse"
    # better reach but clearly worse editorial quality is not an improvement
    assert j(counts(30, 3, 15, 14), counts(30, 28, 15, 2))[0] == "worse"


def feed_reviews(rt, niche: str, approved: int, rejected: int) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    with rt.sf() as s:
        idea = Idea(origin="agent", text="synthetic", status="drafted")
        s.add(idea)
        s.flush()
        for i in range(approved + rejected):
            ok = i < approved
            d = Draft(
                idea_id=idea.id,
                writer="content_pipeline",
                status="approved" if ok else "rejected",
                candidate_no=i + 1,
                niche_id=niche,
                created_at=now,
            )
            s.add(d)
            s.flush()
            s.add(
                DraftVersion(
                    draft_id=d.id,
                    seq=1,
                    author="provider:fake",
                    text=f"SYNTHETIC {i}",
                    char_count=11,
                    payload={"format": "take"},
                )
            )
            s.add(
                Approval(
                    draft_id=d.id,
                    decision="approve" if ok else "reject",
                    created_at=now + timedelta(minutes=1),
                )
            )
        s.commit()


def test_every_version_gets_a_record_and_rollback_still_works(tmp_path: Path) -> None:
    rt = make_rt(tmp_path, Scripted())
    with rt.sf() as s:
        ids = list(s.scalars(select(Niche.id).where(Niche.status == "active")))
    feed_reviews(rt, ids[0], 9, 1)
    feed_reviews(rt, ids[1], 1, 9)
    assert engine.optimise(rt.sf).version == 2
    evaluation.refresh(rt.sf)
    evaluation.refresh(rt.sf)  # idempotent
    with rt.sf() as s:
        rows = {
            v.version: e
            for e, v in s.execute(
                select(StrategyEvaluation, StrategyVersion).join(
                    StrategyVersion, StrategyVersion.id == StrategyEvaluation.strategy_version_id
                )
            ).all()
        }
        assert set(rows) == {1, 2}
        e = rows[2]
        assert e.changes and e.reasons and "hypothesis" in e.expected
        assert e.evidence["reviews"] == 20 and e.evidence["audience_posts"] == 0
        assert e.conclusion == "insufficient_data"
        assert "limited to editorial feedback" in e.observed["statement"]
        assert rows[1].reviews_n == 20 and rows[1].published_n == 0
        v1 = s.scalar(select(StrategyVersion.id).where(StrategyVersion.version == 1))
    assert v1 is not None
    assert engine.rollback_to(rt.sf, v1) == 3
    with rt.sf() as s:
        active = s.scalar(select(StrategyVersion).where(StrategyVersion.status == "active"))
        assert active is not None and active.version == 3
        assert s.scalar(
            select(StrategyEvaluation).where(StrategyEvaluation.strategy_version_id == active.id)
        )


# --- migration ----------------------------------------------------------------------------------


def test_migration_0006_up_down_and_data_fix(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    upgrade_to(path, "0005")
    now = "2026-12-01 08:00:00"
    with sqlite3.connect(path) as c:
        c.execute(
            "INSERT INTO sources (id,created_at,kind,name,enabled,trust) VALUES ('s',?,'arxiv','a',1,'untrusted')",
            (now,),
        )
        for i, url in (("i1", "http://arxiv.org/abs/1"), ("i2", "https://github.blog/x")):
            c.execute(
                "INSERT INTO source_items (id,created_at,source_id,external_id,text,fetched_at,untrusted,content_hash) VALUES (?,?,'s',?,'t',?,1,'h')",
                (i, now, i, now),
            )
            c.execute(
                "INSERT INTO source_item_meta (id,created_at,item_id,article_url,article_status,evidence_level,story_key,signal,relevance,timeliness,evidence_quality,rank_score,updated_at) VALUES (?,?,?,?,'fetched','article','k','other',0.5,0.5,1.0,0.65,?)",
                ("m" + i, now, i, url, now),
            )
    upgrade_to(path, "0006")
    with sqlite3.connect(path) as c:
        got = dict(c.execute("SELECT item_id, evidence_level FROM source_item_meta"))
        assert got == {"i1": "summary", "i2": "article"}
        assert (
            c.execute("SELECT rank_score FROM source_item_meta WHERE item_id='i1'").fetchone()[0]
            == 0.53
        )
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        sql = c.execute("SELECT sql FROM sqlite_master WHERE name='content_packages'").fetchone()[0]
        assert "quote_card" in sql
        assert any(
            "source_items" in r[0]
            for r in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        )
    downgrade_to(path, "0005")
    with sqlite3.connect(path) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (PHASE25_TABLES & tables)
        assert "version" not in {r[1] for r in c.execute("PRAGMA table_info(creative_assets)")}
    upgrade_to(path, "0006")
