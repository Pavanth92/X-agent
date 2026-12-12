"""Audience and commercial performance from the numbers the owner typed in.

Kept apart from editorial quality (review decisions) on purpose.

- Only posts with at least MIN_EXPOSURE impressions and no inaccurate/misleading flag count.
- Each metric is turned into a rate, then into its rank among comparable posts (0-1). Ranks
  mean one viral post cannot outweigh the rest, and a missing metric is skipped, never 0.
- Audience: replies, reposts, bookmarks, profile visits, follows. Likes and impressions are
  shown elsewhere but never scored. At least MIN_AUDIENCE_METRICS must be entered.
- Commercial: link clicks, conversions per click, revenue per impression; needs link clicks.
- A post "succeeds" when its mean rank is above the median of all scored posts.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from statistics import fmean, median
from typing import Any

from lgo.strategy.feedback import FeedbackRow

MIN_EXPOSURE = 200
MIN_AUDIENCE_METRICS = 3
MIN_WINNER_N = 12  # measured posts each group needs before any comparison is called
WINNER_PROB = 0.95
OUTLIER_Z = 3.5

Rate = Callable[[FeedbackRow], float | None]


def _per_impression(name: str) -> Rate:
    def rate(r: FeedbackRow) -> float | None:
        v = getattr(r, name)
        return None if v is None or not r.impressions else v / r.impressions

    return rate


def _conversion(r: FeedbackRow) -> float | None:
    return None if r.conversions is None or not r.link_clicks else r.conversions / r.link_clicks


AUDIENCE: dict[str, Rate] = {
    k: _per_impression(k) for k in ("replies", "reposts", "bookmarks", "profile_visits", "follows")
}
COMMERCIAL: dict[str, Rate] = {
    "link_clicks": _per_impression("link_clicks"),
    "conversions": _conversion,
    "revenue": _per_impression("revenue_minor"),
}


def eligible(r: FeedbackRow) -> bool:
    return (
        r.published
        and r.quality_flag is None
        and r.impressions is not None
        and r.impressions >= MIN_EXPOSURE
    )


def _ranks(values: dict[str, float]) -> dict[str, float]:
    """Mid-rank of each value, 0-1 (ties share a rank)."""
    n = len(values)
    if n == 1:
        return dict.fromkeys(values, 0.5)
    vs = list(values.values())
    return {
        k: (sum(1 for x in vs if x < v) + 0.5 * (sum(1 for x in vs if x == v) - 1)) / (n - 1)
        for k, v in values.items()
    }


def _scores(
    rows: Iterable[FeedbackRow], metrics: dict[str, Rate], usable: Callable[[FeedbackRow], bool]
) -> dict[str, float]:
    pool = [r for r in rows if eligible(r) and usable(r)]
    per_post: dict[str, list[float]] = defaultdict(list)
    for rate in metrics.values():
        values = {r.draft_id: v for r in pool if (v := rate(r)) is not None}
        if values:
            for k, rank in _ranks(values).items():
                per_post[k].append(rank)
    return {k: fmean(v) for k, v in per_post.items()}


def audience_scores(rows: Iterable[FeedbackRow]) -> dict[str, float]:
    return _scores(
        rows,
        AUDIENCE,
        lambda r: sum(f(r) is not None for f in AUDIENCE.values()) >= MIN_AUDIENCE_METRICS,
    )


def commercial_scores(rows: Iterable[FeedbackRow]) -> dict[str, float]:
    return _scores(rows, COMMERCIAL, lambda r: r.link_clicks is not None)


def successes(scores: dict[str, float]) -> dict[str, bool]:
    if not scores:
        return {}
    cut = median(scores.values())
    return {k: v > cut for k, v in scores.items()}


def outliers(rows: Iterable[FeedbackRow]) -> list[str]:
    """Posts whose reach is far from the rest (robust z on log impressions). Reported only;
    rank scoring already limits their effect."""
    pool = [(r.draft_id, math.log(r.impressions)) for r in rows if eligible(r) and r.impressions]
    if len(pool) < 5:
        return []
    mid = median(v for _, v in pool)
    mad = median(abs(v - mid) for _, v in pool)
    if mad == 0:
        return []
    return [k for k, v in pool if 0.6745 * abs(v - mid) / mad > OUTLIER_Z]


def prob_greater(a1: int, n1: int, a0: int, n0: int) -> float:
    """P(rate 1 > rate 0) for Beta(1 + a, 1 + n - a) posteriors, normal approximation."""

    def mv(a: int, n: int) -> tuple[float, float]:
        al, be = 1 + a, 1 + n - a
        return al / (al + be), al * be / ((al + be) ** 2 * (al + be + 1))

    m1, v1 = mv(a1, n1)
    m0, v0 = mv(a0, n0)
    return 0.5 * (1 + math.erf((m1 - m0) / math.sqrt(2 * (v0 + v1))))


@dataclass(frozen=True)
class Verdict:
    winner: str | None
    text: str


def verdict(
    rows: list[FeedbackRow],
    key: Callable[[FeedbackRow], str | None],
    names: dict[str, str] | None = None,
    scores: dict[str, float] | None = None,
) -> Verdict:
    """Call a winner only with enough measured posts and a clear difference."""
    names = names or {}
    won = successes(audience_scores(rows) if scores is None else scores)
    groups: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        if r.draft_id in won and (k := key(r)) is not None:
            groups[k].append(won[r.draft_id])
    if not groups:
        return Verdict(None, "No measured posts yet, so nothing can be compared.")
    ready = {k: v for k, v in groups.items() if len(v) >= MIN_WINNER_N}
    if len(ready) < 2:
        counts = ", ".join(
            f"{names.get(k, k)} {len(v)}"
            for k, v in sorted(groups.items(), key=lambda x: -len(x[1]))
        )
        return Verdict(
            None,
            f"Too early to compare: at least two groups need {MIN_WINNER_N} measured posts each ({counts}).",
        )
    order = sorted(ready, key=lambda k: -(1 + sum(ready[k])) / (2 + len(ready[k])))
    top = order[0]
    # Stricter when several groups are compared at once.
    need = 1 - (1 - WINNER_PROB) / (len(order) - 1)
    worst = min(
        prob_greater(sum(ready[top]), len(ready[top]), sum(ready[k]), len(ready[k]))
        for k in order[1:]
    )
    if worst >= need:
        return Verdict(
            top,
            f"{names.get(top, top)} is ahead (probability {worst:.0%} against the closest group). "
            "These are observations, not a controlled test.",
        )
    return Verdict(
        None,
        f"No clear winner: {names.get(top, top)} leads, but the probability is only {worst:.0%} (needs {need:.0%}).",
    )


def coverage(rows: Iterable[FeedbackRow]) -> dict[str, Any]:
    """How much real performance data exists."""
    rows = list(rows)
    return {
        "reviews": sum(1 for r in rows if r.decision != "pending"),
        "published": sum(1 for r in rows if r.published),
        "audience_posts": len(audience_scores(rows)),
        "commercial_posts": len(commercial_scores(rows)),
        "outliers": len(outliers(rows)),
    }
