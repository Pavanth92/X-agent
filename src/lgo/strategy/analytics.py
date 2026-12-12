"""Descriptive analysis by dimension. Three separate lenses: editorial, audience, business.

Exposure guard: rate averages only use posts with at least MIN_EXPOSURE impressions, so a
post seen by 30 people is not compared with one seen by 30,000. Excluded posts are counted.
Posts flagged inaccurate/misleading are left out of audience and business averages.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from statistics import fmean, median

from lgo.strategy.feedback import FeedbackRow
from lgo.strategy.performance import MIN_EXPOSURE

PRELIMINARY_N = 10


def _rate(num: int | None, den: int | None, scale: float = 1.0) -> float | None:
    if num is None or den is None or den <= 0:
        return None
    return num / den * scale


@dataclass
class Metric:
    n: int = 0
    mean: float | None = None

    @classmethod
    def of(cls, values: list[float | None]) -> Metric:
        vals = [v for v in values if v is not None]
        return cls(len(vals), fmean(vals) if vals else None)


@dataclass
class GroupStat:
    group: str
    reviewed: int = 0
    approved: int = 0
    edited: int = 0
    published: int = 0
    with_metrics: int = 0
    low_exposure_excluded: int = 0
    flagged: int = 0
    median_impressions: float | None = None
    rates: dict[str, Metric] = field(default_factory=dict)
    business: dict[str, Metric] = field(default_factory=dict)

    @property
    def approval_rate(self) -> float | None:
        return self.approved / self.reviewed if self.reviewed else None

    @property
    def coverage(self) -> float | None:
        return self.with_metrics / self.published if self.published else None

    @property
    def preliminary(self) -> bool:
        return self.with_metrics - self.low_exposure_excluded < PRELIMINARY_N


DIMENSIONS: dict[str, tuple[str, Callable[[FeedbackRow], str | None]]] = {
    "niche": ("Niche", lambda r: r.niche_id or "general"),
    "pillar": ("Content pillar", lambda r: r.pillar),
    "package_format": ("Package format", lambda r: r.package_format),
    "writer_format": ("Post style", lambda r: r.format),
    "hook": ("Hook type", lambda r: r.hook_type),
    "visual": ("Visual vs text-only", lambda r: "with visual" if r.has_visual else "text only"),
    "thread": ("Thread vs single", lambda r: "thread" if r.is_thread else "single post"),
    "timing": ("Publication time", lambda r: r.publish_bucket),
    "source": ("Source category", lambda r: r.source_category),
    "topic": ("Topic", lambda r: (r.topic or "")[:60] or None),
}


def analyse(
    rows: list[FeedbackRow], dimension: str, names: dict[str, str] | None = None
) -> list[GroupStat]:
    if dimension not in DIMENSIONS:
        raise ValueError("unknown dimension")
    _, key = DIMENSIONS[dimension]
    groups: dict[str, list[FeedbackRow]] = defaultdict(list)
    for r in rows:
        k = key(r)
        if k is not None:
            groups[k].append(r)
    out = []
    for k, rs in groups.items():
        g = GroupStat(group=(names or {}).get(k, k))
        g.reviewed = sum(1 for r in rs if r.decision != "pending")
        g.approved = sum(1 for r in rs if r.decision == "approved")
        g.edited = sum(1 for r in rs if r.edited)
        pubs = [r for r in rs if r.published]
        g.published = len(pubs)
        g.flagged = sum(1 for r in pubs if r.quality_flag)
        measured = [r for r in pubs if r.impressions is not None and not r.quality_flag]
        g.with_metrics = len(measured)
        eligible = [r for r in measured if (r.impressions or 0) >= MIN_EXPOSURE]
        g.low_exposure_excluded = len(measured) - len(eligible)
        imps = [r.impressions for r in measured if r.impressions is not None]
        g.median_impressions = median(imps) if imps else None

        def eng(r: FeedbackRow) -> float | None:
            parts = (r.likes, r.replies, r.reposts, r.bookmarks)
            if any(p is None for p in parts):
                return None
            return _rate(sum(p for p in parts if p is not None), r.impressions)

        g.rates = {
            "engagement": Metric.of([eng(r) for r in eligible]),
            "reply": Metric.of([_rate(r.replies, r.impressions) for r in eligible]),
            "repost": Metric.of([_rate(r.reposts, r.impressions) for r in eligible]),
            "bookmark": Metric.of([_rate(r.bookmarks, r.impressions) for r in eligible]),
            "profile_visit": Metric.of([_rate(r.profile_visits, r.impressions) for r in eligible]),
            "follows_per_1k": Metric.of([_rate(r.follows, r.impressions, 1000) for r in eligible]),
        }
        g.business = {
            "link_click_rate": Metric.of([_rate(r.link_clicks, r.impressions) for r in eligible]),
            "conversion_rate": Metric.of([_rate(r.conversions, r.link_clicks) for r in eligible]),
            "revenue_per_1k_impressions": Metric.of(
                [_rate(r.revenue_minor, r.impressions, 1000 / 100) for r in eligible]
            ),
        }
        out.append(g)
    return sorted(out, key=lambda g: (-g.reviewed, g.group))
