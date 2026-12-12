"""Adaptive strategy engine: conservative, explainable, versioned, reversible.

How a decision is made (no black box):
- Editorial signal per arm (niche or format): Beta(1 + approved, 1 + rejected) posterior mean
  of "approved in review". Counts only human decisions.
- Audience and commercial signals per arm come from real, hand-entered numbers (see
  performance.py): ranks, median split, missing metrics skipped. Beta posterior means.
- Arm score = editorial mean, with the audience mean blended in from MIN_PERF measured posts
  (its share grows to 50% at FULL_PERF posts) and the commercial mean from MIN_COMM posts (up
  to 20%). The three estimates are always reported separately. Arms with neither MIN_REVIEWS
  reviews nor MIN_PERF measured posts keep their current weight.
- Weights: proportional to score, every active arm keeps an exploration floor, and no weight
  moves more than MAX_STEP per optimisation run.
- Guidance: a fixed guidance line is switched on when one rejection reason accounts for at
  least 30% of at least MIN_REASON_COUNT rejections.
- Every change creates a new strategy version with its rationale; versions are evaluated
  against the previous approval rate and rolled back automatically when the evidence says
  approvals dropped.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import ensure_utc, utcnow
from lgo.db.models import (
    Approval,
    AuditLog,
    Niche,
    PostMetric,
    StrategyRecommendation,
    StrategyVersion,
)
from lgo.strategy.evaluation import record, refresh
from lgo.strategy.feedback import FeedbackRow, collect
from lgo.strategy.performance import (
    MIN_EXPOSURE,
    audience_scores,
    commercial_scores,
    coverage,
    successes,
)
from lgo.strategy.policy import GUIDANCE_LIBRARY, validate_params

MIN_REVIEWS = 5
MIN_NEW_REVIEWS = 5  # human decisions required since the active version before any new change
MIN_PERF = 5
MIN_COMM = 8
FULL_PERF = 15
MIN_NEW_PERF = 5  # or this many newly measured posts
EXPLORATION_FLOOR = 0.15
MAX_STEP = 0.10
MIN_REASON_COUNT = 3
REASON_SHARE = 0.30
ROLLBACK_MIN_N = 10
ROLLBACK_PROB = 0.90
ROLLBACK_MIN_DROP = 0.15
ARCHIVE_SUGGEST_N = 10
ARCHIVE_SUGGEST_RATE = 0.20
WRITER_FORMATS = ("question", "take", "explainer", "observation", "humour", "list")


@dataclass
class ArmStat:
    arm: str
    approved: int = 0
    rejected: int = 0
    perf_success: int = 0
    perf_fail: int = 0
    comm_success: int = 0
    comm_fail: int = 0

    @property
    def n_reviews(self) -> int:
        return self.approved + self.rejected

    @property
    def n_perf(self) -> int:
        return self.perf_success + self.perf_fail

    @property
    def editorial(self) -> float:
        return (1 + self.approved) / (2 + self.n_reviews)

    @property
    def audience(self) -> float:
        return (1 + self.perf_success) / (2 + self.n_perf)

    @property
    def n_comm(self) -> int:
        return self.comm_success + self.comm_fail

    @property
    def commercial(self) -> float:
        return (1 + self.comm_success) / (2 + self.n_comm)

    @property
    def informed(self) -> bool:
        return self.n_reviews >= MIN_REVIEWS or self.n_perf >= MIN_PERF

    @property
    def score(self) -> float:
        a = 0.5 * min(1.0, self.n_perf / FULL_PERF) if self.n_perf >= MIN_PERF else 0.0
        c = 0.2 * min(1.0, self.n_comm / FULL_PERF) if self.n_comm >= MIN_COMM else 0.0
        return (1 - a - c) * self.editorial + a * self.audience + c * self.commercial

    def evidence(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "rejected": self.rejected,
            "approval_estimate": round(self.editorial, 3),
            "published_with_metrics": self.n_perf,
            "audience_estimate": round(self.audience, 3) if self.n_perf else None,
            "posts_with_commercial_numbers": self.n_comm,
            "commercial_estimate": round(self.commercial, 3) if self.n_comm else None,
            "score": round(self.score, 3),
        }


def arm_stats(
    rows: Iterable[FeedbackRow], key: Callable[[FeedbackRow], str | None]
) -> dict[str, ArmStat]:
    rows = list(rows)
    won = successes(audience_scores(rows))
    sold = successes(commercial_scores(rows))
    stats: dict[str, ArmStat] = {}
    for r in rows:
        k = key(r)
        if k is None:
            continue
        st = stats.setdefault(k, ArmStat(k))
        if r.decision == "approved":
            st.approved += 1
        elif r.decision == "rejected":
            st.rejected += 1
        if r.draft_id in won:
            if won[r.draft_id]:
                st.perf_success += 1
            else:
                st.perf_fail += 1
        if r.draft_id in sold:
            if sold[r.draft_id]:
                st.comm_success += 1
            else:
                st.comm_fail += 1
        # A published post flagged inaccurate/misleading is a failure, however much reach it had.
        if r.published and r.quality_flag:
            st.perf_fail += 1
    return stats


def rebalance(
    current: dict[str, float], stats: dict[str, ArmStat], arms: list[str]
) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """New weights over `arms`. Only arms with enough reviews move; moves are capped."""
    if not arms:
        return {}, []
    equal = 1.0 / len(arms)
    base = {a: float(current.get(a, equal)) for a in arms}
    total = sum(base.values()) or 1.0
    base = {a: v / total for a, v in base.items()}

    informed = [a for a in arms if a in stats and stats[a].informed]
    if not informed:
        return base, []
    floor = min(EXPLORATION_FLOOR, 1.0 / len(arms))
    pool = 1.0 - floor * len(arms)
    # Arms without enough evidence are scored at the neutral prior (0.5).
    scores = {a: (stats[a].score if a in informed else 0.5) for a in arms}
    score_sum = sum(scores.values()) or 1.0
    target = {a: floor + pool * scores[a] / score_sum for a in arms}
    new = {}
    for a in arms:
        if a in informed:
            step = max(-MAX_STEP, min(MAX_STEP, target[a] - base[a]))
            new[a] = max(floor, base[a] + step)
        else:
            new[a] = base[a]
    total = sum(new.values())
    new = {a: round(v / total, 4) for a, v in new.items()}
    changes = []
    for a in arms:
        if abs(new[a] - base[a]) >= 0.01:
            changes.append(
                {
                    "arm": a,
                    "from": round(base[a], 3),
                    "to": new[a],
                    "evidence": stats[a].evidence() if a in stats else {},
                }
            )
    return new, changes


def guidance_from(
    rows: list[FeedbackRow], niche_names: dict[str, str]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rejected = [r for r in rows if r.decision == "rejected"]
    out: dict[str, Any] = {"global": [], "niches": {}}
    why: list[dict[str, Any]] = []

    def pick(group: list[FeedbackRow]) -> list[tuple[str, int]]:
        counts = Counter(c for r in group for c in r.reasons)
        return [
            (cat, n)
            for cat, n in counts.most_common()
            if cat in GUIDANCE_LIBRARY
            and n >= MIN_REASON_COUNT
            and n / max(len(group), 1) >= REASON_SHARE
        ]

    for cat, n in pick(rejected):
        out["global"].append(cat)
        why.append(
            {
                "guidance": cat,
                "scope": "all niches",
                "rejections_with_reason": n,
                "rejections": len(rejected),
            }
        )
    by_niche: dict[str, list[FeedbackRow]] = defaultdict(list)
    for r in rejected:
        if r.niche_id:
            by_niche[r.niche_id].append(r)
    for nid, group in by_niche.items():
        cats = [c for c, _ in pick(group) if c not in out["global"]]
        if cats:
            out["niches"][nid] = cats
            for c in cats:
                why.append(
                    {"guidance": c, "scope": niche_names.get(nid, nid), "rejections": len(group)}
                )
    return out, why


def active_version(s: Session) -> StrategyVersion:
    v = s.scalar(select(StrategyVersion).where(StrategyVersion.status == "active"))
    if v is None:  # pragma: no cover - migration seeds version 1
        raise RuntimeError("no active strategy version")
    return v


def approval_rate(rows: list[FeedbackRow]) -> tuple[int, int]:
    a = sum(1 for r in rows if r.decision == "approved")
    rj = sum(1 for r in rows if r.decision == "rejected")
    return a, rj


def prob_worse(a1: int, r1: int, a0: int, r0: int) -> float:
    """P(rate_after < rate_before) for Beta(1+a,1+r) posteriors, normal approximation."""

    def mv(a: int, r: int) -> tuple[float, float]:
        al, be = 1 + a, 1 + r
        m = al / (al + be)
        v = al * be / ((al + be) ** 2 * (al + be + 1))
        return m, v

    m1, v1 = mv(a1, r1)
    m0, v0 = mv(a0, r0)
    z = (m0 - m1) / math.sqrt(v0 + v1)
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


@dataclass
class OptimiseResult:
    changed: bool
    version: int
    summary: list[dict[str, Any]]
    rolled_back: bool = False
    recommendations: int = 0


def _new_version(
    s: Session,
    parent: StrategyVersion,
    params: dict[str, Any],
    rationale: list[dict[str, Any]],
    origin: str,
    evaluation: dict[str, Any],
    evidence: dict[str, Any] | None = None,
) -> StrategyVersion:
    validate_params(params)
    now = utcnow().replace(tzinfo=None)
    parent.status = "superseded" if origin != "rollback" else "rolled_back"
    parent.ended_at = now
    s.flush()
    top = (
        s.scalar(select(StrategyVersion.version).order_by(StrategyVersion.version.desc()).limit(1))
        or 0
    )
    v = StrategyVersion(
        version=top + 1,
        parent_id=parent.id,
        status="active",
        origin=origin,
        params=params,
        rationale=rationale,
        evaluation=evaluation,
        activated_at=now,
    )
    s.add(v)
    s.flush()
    s.add(
        AuditLog(
            actor="optimiser" if origin in ("optimiser", "rollback") else "human",
            action=f"strategy.{origin}",
            target=v.id,
            detail={"version": v.version, "rationale": rationale},
        )
    )
    record(s, v, evidence or {"rationale": [r.get("why") for r in rationale]})
    return v


def evaluate_and_maybe_rollback(sf: sessionmaker[Session]) -> dict[str, Any]:
    """Compare approvals since the active version started with the window before it."""
    with sf() as s:
        v = active_version(s)
        if v.origin == "seed" or v.parent_id is None or v.activated_at is None:
            return {"status": "nothing to evaluate"}
        parent = s.get(StrategyVersion, v.parent_id)
        start = v.activated_at
    after = collect(sf, since=start)
    before_all = collect(sf, window_days=90)
    before = [r for r in before_all if r.draft_id not in {a.draft_id for a in after}]
    a1, r1 = approval_rate(after)
    a0, r0 = approval_rate(before)
    result: dict[str, Any] = {
        "after": {"approved": a1, "rejected": r1},
        "before": {"approved": a0, "rejected": r0},
    }
    if a1 + r1 < ROLLBACK_MIN_N or a0 + r0 < ROLLBACK_MIN_N:
        result["status"] = (
            f"collecting evidence (need {ROLLBACK_MIN_N} reviewed drafts before and after)"
        )
    else:
        p = prob_worse(a1, r1, a0, r0)
        drop = a0 / (a0 + r0) - a1 / (a1 + r1)
        result["prob_worse"] = round(p, 3)
        result["drop"] = round(drop, 3)
        if p >= ROLLBACK_PROB and drop >= ROLLBACK_MIN_DROP and parent is not None:
            with sf() as s:
                cur = active_version(s)
                par = s.get(StrategyVersion, cur.parent_id)
                assert par is not None
                _new_version(
                    s,
                    cur,
                    dict(par.params),
                    [
                        {
                            "change": f"automatic rollback of v{cur.version} to the settings of v{par.version}",
                            "why": f"approval rate fell by {drop:.0%} (probability {p:.0%} that it is really lower)",
                        }
                    ],
                    "rollback",
                    {"rolled_back_from": cur.version, **result},
                )
                s.commit()
            result["status"] = "rolled back"
            return result
        result["status"] = "kept" if p < 0.5 else "watching"
    with sf() as s:
        cur = active_version(s)
        cur.evaluation = result
        s.commit()
    return result


def optimise(sf: sessionmaker[Session]) -> OptimiseResult:
    """One optimisation pass. Writes a new version only if something actually changes."""
    evaluation = evaluate_and_maybe_rollback(sf)
    refresh(sf)  # strategy evaluation records
    rows = collect(sf, window_days=90)
    with sf() as s:
        # Safeguard: running the pipeline (or this optimiser) more often must not move the
        # strategy. A new version needs fresh human evidence since the active one started.
        cur = active_version(s)
        since = cur.activated_at or cur.created_at
        new_reviews = (
            s.scalar(select(func.count()).select_from(Approval).where(Approval.created_at >= since))
            or 0
        )
        new_perf = (
            s.scalar(
                select(func.count(func.distinct(PostMetric.publication_id))).where(
                    PostMetric.captured_at >= since, PostMetric.impressions >= MIN_EXPOSURE
                )
            )
            or 0
        )
        if new_reviews < MIN_NEW_REVIEWS and new_perf < MIN_NEW_PERF:
            s.add(
                AuditLog(
                    actor="optimiser",
                    action="strategy.no_change",
                    target=cur.id,
                    detail={
                        "reason": f"only {new_reviews} new human reviews and {new_perf} newly measured posts since v{cur.version} (need {MIN_NEW_REVIEWS} or {MIN_NEW_PERF})",
                        "evaluation": evaluation,
                    },
                )
            )
            s.commit()
            return OptimiseResult(
                False, cur.version, [], evaluation.get("status") == "rolled back", 0
            )
    with sf() as s:
        niches = {n.id: n for n in s.scalars(select(Niche))}
        active = [nid for nid, n in niches.items() if n.status == "active"]
        cur = active_version(s)
        params = dict(cur.params or {})

        niche_stats = arm_stats(rows, lambda r: r.niche_id)
        new_niche, niche_changes = rebalance(params.get("niche_weights", {}), niche_stats, active)
        fmt_stats = arm_stats(rows, lambda r: r.format if r.format in WRITER_FORMATS else None)
        new_fmt, fmt_changes = rebalance(
            params.get("format_weights", {}), fmt_stats, list(WRITER_FORMATS)
        )
        guidance, guidance_why = guidance_from(rows, {k: n.name for k, n in niches.items()})

        rationale: list[dict[str, Any]] = []
        for c in niche_changes:
            name = niches[c["arm"]].name if c["arm"] in niches else c["arm"]
            rationale.append(
                {
                    "change": f"niche '{name}' share {c['from']:.0%} → {c['to']:.0%}",
                    "why": c["evidence"],
                }
            )
        for c in fmt_changes:
            rationale.append(
                {
                    "change": f"format '{c['arm']}' priority {c['from']:.0%} → {c['to']:.0%}",
                    "why": c["evidence"],
                }
            )
        old_g = params.get("guidance", {"global": [], "niches": {}})
        if guidance != old_g:
            for g in guidance_why:
                rationale.append(
                    {"change": f"add guidance '{g['guidance']}' ({g['scope']})", "why": g}
                )
            removed = set(old_g.get("global", [])) - set(guidance["global"])
            for g in removed:
                rationale.append(
                    {
                        "change": f"drop guidance '{g}'",
                        "why": "the rejection reason is no longer frequent",
                    }
                )

        # Recommendations that need the owner (never applied automatically).
        recs = 0
        for nid in active:
            st = niche_stats.get(nid)
            if st and st.n_reviews >= ARCHIVE_SUGGEST_N and st.editorial <= ARCHIVE_SUGGEST_RATE:
                exists = s.scalar(
                    select(StrategyRecommendation).where(
                        StrategyRecommendation.kind == "archive_niche",
                        StrategyRecommendation.target_id == nid,
                        StrategyRecommendation.status == "pending",
                    )
                )
                if not exists:
                    s.add(
                        StrategyRecommendation(
                            kind="archive_niche",
                            target_id=nid,
                            title=f"Consider archiving '{niches[nid].name}'",
                            rationale={
                                "evidence": st.evidence(),
                                "note": "Low approval rate over enough reviews. Archiving needs your approval.",
                            },
                        )
                    )
                    recs += 1

        if not rationale:
            s.add(
                AuditLog(
                    actor="optimiser",
                    action="strategy.no_change",
                    target=cur.id,
                    detail={
                        "reviewed": sum(1 for r in rows if r.decision != "pending"),
                        "evaluation": evaluation,
                    },
                )
            )
            s.commit()
            return OptimiseResult(
                False, cur.version, [], evaluation.get("status") == "rolled back", recs
            )

        new_params = {"niche_weights": new_niche, "format_weights": new_fmt, "guidance": guidance}
        a, rj = approval_rate(rows)
        v = _new_version(
            s,
            cur,
            new_params,
            rationale,
            "optimiser",
            {"baseline": {"approved": a, "rejected": rj}, "status": "collecting evidence"},
            coverage(rows),
        )
        s.commit()
        return OptimiseResult(
            True, v.version, rationale, evaluation.get("status") == "rolled back", recs
        )


def rollback_to(sf: sessionmaker[Session], version_id: str) -> int:
    """Human-initiated rollback: a new active version with the chosen version's settings."""
    with sf() as s:
        target = s.get(StrategyVersion, version_id)
        if target is None:
            raise LookupError("version not found")
        cur = active_version(s)
        if cur.id == target.id:
            raise ValueError("that version is already active")
        v = _new_version(
            s,
            cur,
            dict(target.params),
            [
                {
                    "change": f"manual rollback to the settings of v{target.version}",
                    "why": "requested in the dashboard",
                }
            ],
            "human",
            {"rolled_back_from": cur.version},
        )
        s.commit()
        return v.version


def decide_recommendation(sf: sessionmaker[Session], rec_id: str, approve: bool) -> str:
    from lgo.experiments.niches import set_niche_status

    with sf() as s:
        rec = s.get(StrategyRecommendation, rec_id)
        if rec is None or rec.status != "pending":
            raise LookupError("no pending recommendation")
        rec.status = "approved" if approve else "dismissed"
        rec.decided_at = utcnow().replace(tzinfo=None)
        s.add(
            AuditLog(
                actor="human",
                action=f"recommendation.{rec.status}",
                target=rec.id,
                detail={"kind": rec.kind},
            )
        )
        s.commit()
        kind, target = rec.kind, rec.target_id
    if approve and kind == "archive_niche" and target:
        set_niche_status(sf, target, "archive")
    return "approved" if approve else "dismissed"


def current_params(sf: sessionmaker[Session]) -> tuple[str | None, dict[str, Any]]:
    with sf() as s:
        v = s.scalar(select(StrategyVersion).where(StrategyVersion.status == "active"))
        return (v.id, dict(v.params or {})) if v else (None, {})


def allocation_order(weights: dict[str, float], lanes: list[str], slots: int) -> list[str]:
    """Largest-remainder allocation of `slots` topics across lanes by weight (deterministic)."""
    if not lanes:
        return []
    w = {lane: weights.get(lane, 1.0 / len(lanes)) for lane in lanes}
    total = sum(w.values()) or 1.0
    order: list[str] = []
    given = dict.fromkeys(lanes, 0)
    for i in range(1, slots + 1):
        lane = max(lanes, key=lambda x: (w[x] / total * i - given[x], w[x]))
        given[lane] += 1
        order.append(lane)
    return order


def recent_change_summary(sf: sessionmaker[Session], limit: int = 3) -> list[dict[str, Any]]:
    with sf() as s:
        out = []
        for v in s.scalars(
            select(StrategyVersion).order_by(StrategyVersion.version.desc()).limit(limit)
        ):
            out.append(
                {
                    "version": v.version,
                    "status": v.status,
                    "origin": v.origin,
                    "when": ensure_utc(v.created_at),
                    "rationale": v.rationale,
                }
            )
        return out
