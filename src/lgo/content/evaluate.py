"""Candidate evaluation: deterministic gates + the independent model judge, combined.

Hard gates (any one rejects a candidate):
- longer than 280 characters
- first-person wording (no verified profile facts exist, so any "I/my/we" is treated as an
  invented personal claim)
- a number that does not appear in the source
- a claim whose quote is not found verbatim in the source
- the judge marks the facts "unsupported"
- engagement bait
- copies the source (5-gram overlap > 0.35) or near-duplicates another post (> 0.5)
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lgo.content.schemas import Candidate, CandidateScore
from lgo.research.evidence import LABELS, overclaims
from lgo.research.text import (
    engagement_bait,
    find_quote,
    first_person_phrases,
    hashtags,
    overlap,
    readability_score,
    unsupported_numbers,
)

MAX_CHARS = 280
SOURCE_COPY_LIMIT = 0.35
NEAR_DUPLICATE_LIMIT = 0.5

WEIGHTS = {"hook": 0.35, "relevance": 0.25, "readability": 0.2, "originality": 0.2}


@dataclass
class ClaimResult:
    claim: str
    quote: str
    supported: bool
    span: tuple[int, int] | None


@dataclass
class Evaluation:
    number: int
    text: str
    hard_fails: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    claims: list[ClaimResult] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    total: float = 0.0

    @property
    def passed(self) -> bool:
        return not self.hard_fails

    def verdict(self) -> str:
        if self.hard_fails:
            return "fail"
        return "warn" if self.warnings else "pass"


def deterministic_checks(
    number: int,
    cand: Candidate,
    source: str,
    others: list[str],
    evidence: str | None = None,
) -> Evaluation:
    ev = Evaluation(number=number, text=cand.text)
    text = cand.text.strip()
    if len(text) > MAX_CHARS:
        ev.hard_fails.append(f"too long ({len(text)} > {MAX_CHARS} characters)")
    fp = first_person_phrases(text)
    if fp:
        ev.hard_fails.append(
            "first-person wording without a verified profile fact: " + ", ".join(fp)
        )
    nums = unsupported_numbers(text, source)
    if nums:
        ev.hard_fails.append("number not in the source: " + ", ".join(nums))
    for c in cand.claims:
        span = find_quote(c.quote, source)
        ev.claims.append(ClaimResult(c.claim, c.quote, span is not None, span))
        if span is None:
            ev.hard_fails.append(f"claim not supported by a verbatim source quote: {c.claim[:80]}")
    claimed = overclaims(text, evidence)
    if claimed:
        ev.hard_fails.append(
            f"claims more than the source allows ({LABELS[evidence or 'headline']}): "
            + "; ".join(claimed)
        )
    bait = engagement_bait(text)
    if bait:
        ev.hard_fails.append("engagement bait: " + "; ".join(bait))
    if hashtags(text):
        ev.warnings.append("contains hashtags")
    copy = overlap(text, source)
    if copy > SOURCE_COPY_LIMIT:
        ev.hard_fails.append(f"copies the source wording ({copy:.0%} of 5-word phrases)")
    dup = max((overlap(text, o) for o in others), default=0.0)
    if dup > NEAR_DUPLICATE_LIMIT:
        ev.hard_fails.append(f"near-duplicate of another post ({dup:.0%})")
    ev.scores["originality"] = round(5.0 - 4.0 * max(copy, dup), 2)
    ev.scores["readability_rule"] = readability_score(text)
    return ev


def apply_judge(ev: Evaluation, score: CandidateScore | None) -> Evaluation:
    if score is None:
        ev.hard_fails.append("no score from the judge")
        return ev
    ev.scores["hook"] = float(score.hook)
    ev.scores["relevance"] = float(score.relevance)
    ev.scores["readability_judge"] = float(score.readability)
    ev.scores["readability"] = round((score.readability + ev.scores["readability_rule"]) / 2, 2)
    ev.scores["factual_judge"] = {"supported": 1.0, "unclear": 0.5, "unsupported": 0.0}[
        score.factual
    ]
    if score.factual == "unsupported":
        ev.hard_fails.append(
            "judge: unsupported facts" + (f" ({score.problem})" if score.problem else "")
        )
    elif score.factual == "unclear":
        ev.warnings.append(
            "judge could not confirm the facts" + (f" ({score.problem})" if score.problem else "")
        )
    ev.total = round(sum(ev.scores[k] * w for k, w in WEIGHTS.items()), 2)
    return ev


def select(evals: list[Evaluation], *, k: int, min_score: float) -> list[Evaluation]:
    """Best k candidates that pass every gate and reach min_score; never pads with weak ones."""
    ok = [e for e in evals if e.passed and e.total >= min_score]
    ok.sort(key=lambda e: (-e.total, e.number))
    chosen: list[Evaluation] = []
    for e in ok:
        if all(overlap(e.text, c.text) <= NEAR_DUPLICATE_LIMIT for c in chosen):
            chosen.append(e)
        if len(chosen) == k:
            break
    return chosen
