from __future__ import annotations

import pytest
from defusedxml import EntitiesForbidden

from lgo.content.evaluate import apply_judge, deterministic_checks, select
from lgo.content.schemas import Candidate, CandidateClaim, CandidateScore
from lgo.research.sources import parse_arxiv, parse_hn_item, parse_rss
from lgo.research.text import (
    engagement_bait,
    find_quote,
    first_person_phrases,
    html_to_text,
    overlap,
    unsupported_numbers,
)

SOURCE = (
    "Small language models can match larger ones on structured extraction\n"
    "We show that a 4B parameter model reaches 92% of the accuracy of a 70B model on JSON "
    "extraction benchmarks while running on a laptop GPU."
)


def test_find_quote_tolerates_case_space_and_quote_style() -> None:
    span = find_quote("REACHES 92%  of the accuracy", SOURCE)
    assert span is not None and SOURCE[span[0] : span[1]].lower() == "reaches 92% of the accuracy"
    assert find_quote("most companies replaced cloud AI", SOURCE) is None
    assert find_quote("short", SOURCE) is None  # too short to count as evidence


def test_numbers_must_come_from_source() -> None:
    assert unsupported_numbers("It reaches 92% on JSON tasks", SOURCE) == []
    assert unsupported_numbers("It wins 90% of the time, in 2025", SOURCE) == ["90%", "2025"]


@pytest.mark.parametrize(
    "text",
    [
        "I built a JSON extractor last week.",
        "After shipping my first app, small models surprised me.",
        "We launched this at our startup.",
        "i've been testing this for a month",
    ],
)
def test_first_person_detected(text: str) -> None:
    assert first_person_phrases(text)


@pytest.mark.parametrize(
    "text",
    [
        "Do you need the biggest model?",
        "AI tools in the US are cheaper now.",
        "Iteration beats perfection.",
    ],
)
def test_no_false_first_person(text: str) -> None:
    assert first_person_phrases(text) == []


def test_engagement_bait_and_overlap() -> None:
    assert engagement_bait("Like and repost if you agree!")
    assert engagement_bait("comment below with your answer")
    assert not engagement_bait("People like small models for cost reasons.")
    assert overlap(SOURCE, SOURCE) == 1.0
    assert overlap("Tiny models close the gap with giant ones", SOURCE) == 0.0


def test_html_to_text_drops_scripts() -> None:
    assert html_to_text("<p>Hello <b>world</b></p><script>alert(1)</script>") == "Hello world"


def cand(text: str, claims: list[tuple[str, str]] = ()) -> Candidate:  # type: ignore[assignment]
    return Candidate(
        text=text, format="take", claims=[CandidateClaim(claim=c, quote=q) for c, q in claims]
    )


def score(n: int, factual: str = "supported", hook: int = 4) -> CandidateScore:
    return CandidateScore(number=n, hook=hook, readability=4, relevance=4, factual=factual)  # type: ignore[arg-type]


def test_evaluation_rejects_fabrications_and_keeps_good_posts() -> None:
    good = cand(
        "Small models are catching up on extraction: a new paper reports one at 92% of a far larger model's accuracy.",
        [("reaches 92% of a 70B model", "reaches 92% of the accuracy of a 70B model")],
    )
    personal = cand("I built a JSON extractor with a small model and it beat everything.")
    fake_number = cand("Small models now beat big ones 90% of the time on extraction work.")
    fake_quote = cand(
        "Laptop-sized models are replacing cloud AI across most companies.",
        [("companies replaced cloud AI", "most companies have replaced cloud AI")],
    )
    judged_bad = cand("Small models running on a laptop GPU change who can build with AI.")

    evals = [
        apply_judge(deterministic_checks(1, good, SOURCE, []), score(1)),
        apply_judge(deterministic_checks(2, personal, SOURCE, []), score(2)),
        apply_judge(deterministic_checks(3, fake_number, SOURCE, []), score(3)),
        apply_judge(deterministic_checks(4, fake_quote, SOURCE, []), score(4)),
        apply_judge(
            deterministic_checks(5, judged_bad, SOURCE, []), score(5, factual="unsupported")
        ),
    ]
    assert evals[0].passed and evals[0].claims[0].supported
    assert any("first-person" in f for f in evals[1].hard_fails)
    assert any("number not in the source" in f for f in evals[2].hard_fails)
    assert any("verbatim source quote" in f for f in evals[3].hard_fails)
    assert any("judge: unsupported" in f for f in evals[4].hard_fails)
    assert [e.number for e in select(evals, k=2, min_score=3.0)] == [
        1
    ]  # never padded with failures


def test_select_respects_min_score_and_dedupes() -> None:
    a = apply_judge(
        deterministic_checks(
            1, cand("Small models close the gap with giant ones on extraction."), SOURCE, []
        ),
        score(1, hook=5),
    )
    b = apply_judge(
        deterministic_checks(
            2, cand("Small models close the gap with giant ones on extraction, again."), SOURCE, []
        ),
        score(2),
    )
    weak = apply_judge(
        deterministic_checks(
            3, cand("Models exist and people use them for many things."), SOURCE, []
        ),
        score(3, hook=1),
    )
    weak.total = 2.0
    chosen = select([a, b, weak], k=3, min_score=3.0)
    assert [e.number for e in chosen] == [1]  # b is a near-duplicate of a; weak is below threshold


def test_judge_scores_fall_back_to_order_when_misnumbered() -> None:
    from lgo.content.pipeline import judge_by_number

    ok = [score(n) for n in (3, 1, 2, 5, 4)]
    assert {k: v.number for k, v in judge_by_number(ok).items()} == {1: 1, 2: 2, 3: 3, 4: 4, 5: 5}
    dup = [score(1, hook=h) for h in (1, 2, 3, 4, 5)]
    assert [judge_by_number(dup)[i].hook for i in range(1, 6)] == [1, 2, 3, 4, 5]


ARXIV = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><id>http://arxiv.org/abs/2612.00001v1</id><published>2026-11-30T18:00:00Z</published>
    <title>Small models
      match large ones</title><summary>  We show a result.  </summary></entry>
</feed>"""

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Copilot gets a new feature</title><link>https://github.blog/changelog/x</link>
<guid>https://github.blog/changelog/x</guid><pubDate>Mon, 01 Dec 2026 10:00:00 +0000</pubDate>
<description>&lt;p&gt;Now available &lt;b&gt;today&lt;/b&gt;.&lt;/p&gt;</description></item>
</channel></rss>"""

XXE = b"""<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///c:/windows/win.ini">]>
<rss><channel><item><title>&x;</title></item></channel></rss>"""


def test_parsers() -> None:
    (a,) = parse_arxiv(ARXIV)
    assert a.title == "Small models match large ones" and a.text.endswith("We show a result.")
    assert a.published_at is not None and a.published_at.year == 2026
    (r,) = parse_rss(RSS)
    assert r.title == "Copilot gets a new feature" and r.text.endswith("Now available today.")
    hn = parse_hn_item(
        b'{"id": 1, "type": "story", "title": "Show HN: a thing", "time": 1764600000, "url": "https://example.com"}'
    )
    assert hn is not None and hn.external_id == "hn:1"
    assert parse_hn_item(b'{"id": 2, "type": "comment", "text": "hi"}') is None


def test_xml_entities_are_refused() -> None:
    with pytest.raises(EntitiesForbidden):
        parse_rss(XXE)


def test_model_sizes_and_storage_units_count_as_numbers() -> None:
    from lgo.research.text import unsupported_numbers

    assert unsupported_numbers("A 900B model needs 64GB", "A 4B model needs 6 GB") == [
        "900B",
        "64GB",
    ]
    assert unsupported_numbers("A 4B model", "a 4B model") == []
