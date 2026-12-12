"""Strategy evaluation records: what each version changed, expected and actually showed.

Versions follow each other in time, so a difference is an observation, not proof of cause.
"improved" or "worse" is stated only when both versions have enough measured posts.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import utcnow
from lgo.db.models import StrategyEvaluation, StrategyVersion
from lgo.strategy.feedback import FeedbackRow, collect
from lgo.strategy.performance import (
    MIN_WINNER_N,
    WINNER_PROB,
    audience_scores,
    commercial_scores,
    prob_greater,
    successes,
)

MIN_REVIEWS_TO_JUDGE = 20
ALL_TIME_DAYS = 3650


def expected_outcome(rationale: list[dict[str, Any]], origin: str) -> str:
    if origin == "seed":
        return "Baseline: no change, used for comparison."
    if origin in ("rollback", "human"):
        return "Results return to the level of the restored version."
    out = []
    changes = [str(r.get("change", "")) for r in rationale]
    if any(c.startswith("niche") for c in changes):
        out.append("a higher share of approved drafts from the niches given more capacity")
    if any(c.startswith("format") for c in changes):
        out.append("a higher approval rate for the post styles given priority")
    if any(c.startswith("add guidance") for c in changes):
        out.append("fewer rejections for the reasons the guidance addresses")
    return "Expected (a hypothesis to test): " + ("; ".join(out) or "no measurable change") + "."


def record(s: Session, v: StrategyVersion, evidence: dict[str, Any]) -> StrategyEvaluation:
    row = s.scalar(select(StrategyEvaluation).where(StrategyEvaluation.strategy_version_id == v.id))
    if row is None:
        row = StrategyEvaluation(
            strategy_version_id=v.id,
            changes=[r.get("change") for r in v.rationale or []],
            reasons=[r.get("why") for r in v.rationale or []],
            evidence=evidence,
            expected=expected_outcome(v.rationale or [], v.origin),
        )
        s.add(row)
        s.flush()
    return row


def _belongs(r: FeedbackRow, v: StrategyVersion) -> bool:
    if r.strategy_version_id is not None:
        return r.strategy_version_id == v.id
    start: datetime | None = v.activated_at or v.created_at
    if r.created_at is None or r.created_at < start:
        return False
    return v.ended_at is None or r.created_at < v.ended_at


def _summary(
    rows: list[FeedbackRow], won: dict[str, bool], sold: dict[str, bool]
) -> dict[str, dict[str, int]]:
    ids = {r.draft_id for r in rows}
    return {
        "editorial": {
            "reviews": sum(1 for r in rows if r.decision != "pending"),
            "approved": sum(1 for r in rows if r.decision == "approved"),
        },
        "audience": {
            "posts": sum(1 for k in won if k in ids),
            "above_median": sum(1 for k, x in won.items() if k in ids and x),
        },
        "commercial": {
            "posts": sum(1 for k in sold if k in ids),
            "above_median": sum(1 for k, x in sold.items() if k in ids and x),
        },
    }


def judge(
    now: dict[str, dict[str, int]], before: dict[str, dict[str, int]] | None
) -> tuple[str, str, dict]:
    """(conclusion, plain statement, probabilities)."""
    if before is None:
        return "insufficient_data", "First version: there is nothing to compare it with.", {}
    ne, be = now["editorial"], before["editorial"]
    na, ba = now["audience"], before["audience"]
    probs: dict[str, float] = {}
    enough_reviews = min(ne["reviews"], be["reviews"]) >= MIN_REVIEWS_TO_JUDGE
    if enough_reviews:
        probs["editorial_better"] = round(
            prob_greater(ne["approved"], ne["reviews"], be["approved"], be["reviews"]), 3
        )
    if min(na["posts"], ba["posts"]) >= MIN_WINNER_N:
        p = prob_greater(na["above_median"], na["posts"], ba["above_median"], ba["posts"])
        probs["audience_better"] = round(p, 3)
        editorial_worse = probs.get("editorial_better", 0.5) <= 1 - WINNER_PROB
        if p >= WINNER_PROB and not editorial_worse:
            return (
                "improved",
                f"Audience results are higher than under the previous version (probability {p:.0%}). Observed over time, not a controlled test.",
                probs,
            )
        if p <= 1 - WINNER_PROB or editorial_worse:
            return "worse", "Results are lower than under the previous version.", probs
        return "no_clear_change", "No clear difference from the previous version.", probs
    short = (
        f"Not enough performance data ({na['posts']} measured posts now, {ba['posts']} before; "
        f"{MIN_WINNER_N} each needed). Learning is limited to editorial feedback."
    )
    if enough_reviews:
        return (
            "editorial_only",
            f"{short} Probability that the approval rate is higher: {probs['editorial_better']:.0%}. This says nothing about audience performance.",
            probs,
        )
    return (
        "insufficient_data",
        f"{short} Reviews are also too few to judge ({ne['reviews']} now, {be['reviews']} before; {MIN_REVIEWS_TO_JUDGE} each needed).",
        probs,
    )


def refresh(sf: sessionmaker[Session]) -> None:
    """Recount every version's evidence and update its conclusion (idempotent)."""
    rows = collect(sf, window_days=ALL_TIME_DAYS)
    with sf() as s:
        versions = list(s.scalars(select(StrategyVersion).order_by(StrategyVersion.version)))
        prev_rows: list[FeedbackRow] | None = None
        for v in versions:
            mine = [r for r in rows if _belongs(r, v)]
            # One shared yardstick for both versions being compared.
            pool = mine + (prev_rows or [])
            won = successes(audience_scores(pool))
            sold = successes(commercial_scores(pool))
            now = _summary(mine, won, sold)
            before = _summary(prev_rows, won, sold) if prev_rows is not None else None
            conclusion, text, probs = judge(now, before)
            ev = record(s, v, {"note": "recorded after the fact"})
            ev.reviews_n = now["editorial"]["reviews"]
            ev.published_n = sum(1 for r in mine if r.published)
            ev.performance_n = now["audience"]["posts"]
            ev.commercial_n = now["commercial"]["posts"]
            ev.observed = {"now": now, "before": before, "probabilities": probs, "statement": text}
            ev.conclusion = conclusion
            ev.updated_at = utcnow().replace(tzinfo=None)
            prev_rows = mine
        s.commit()
