"""Controlled content tests.

Options are fixed, human-written instructions: a model never writes or changes them. One
writing test runs at a time (so two instructions never mix) plus one publishing-window test.
Each topic or post is assigned to an option in shuffled pairs, so the two groups stay equal.
Results count every assigned post (intention to treat) and need enough measured posts.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import utcnow
from lgo.db.models import AuditLog, ContentTest, DraftVersion, TestAssignment
from lgo.strategy.feedback import FeedbackRow, collect
from lgo.strategy.performance import audience_scores, verdict

# Added to every unattended draft: the gate rejects what these rules avoid.
OPERATOR_RULES = (
    "Report only what the source states: who did what, when, with which result. Reuse its key terms.",
    "Do not add a benefit, reason, comparison, advice, prediction, audience or general rule of your own.",
    "Prefer one exact fact (a number, date, name or limit) to a broad statement. No questions unless told to ask one.",
    "Give a claim with an exact source quote for every sentence.",
)

# dimension -> option -> instruction
WRITING: dict[str, dict[str, str]] = {
    "hook": {
        "number": "Open every candidate with a number or date from the source.",
        "actor": "Open every candidate with who did it: the company, product or paper.",
    },
    "length": {
        "short": "Keep every candidate between 100 and 150 characters.",
        "long": "Use 190 to 240 characters in every candidate.",
    },
    "cta": {
        "none": "End on the fact; no invitation.",
        "details": "End with: Details in the source.",
    },
    "opening": {
        "result_first": "Put the result or number first, then the context.",
        "context_first": "Put the subject and context first, then the result or number.",
    },
    "style": {
        "plain": "Use a plain, neutral news tone.",
        "brief": "Write in the clipped style of a changelog entry.",
    },
}
WINDOW = "window"
WINDOW_ARMS = ("morning", "evening")
STOP_AT = 60  # posts per option without a clear difference ends a test


def _active(s: Session, window: bool) -> ContentTest | None:
    q = select(ContentTest).where(ContentTest.status == "active")
    q = q.where(ContentTest.dimension == WINDOW if window else ContentTest.dimension != WINDOW)
    return s.scalar(q.order_by(ContentTest.created_at))


def ensure_tests(sf: sessionmaker[Session]) -> None:
    """Start the next writing test and the window test when none is running."""
    with sf() as s:
        # A test whose options were changed in the code cannot go on: the groups would mix.
        for t in s.scalars(select(ContentTest).where(ContentTest.status == "active")):
            known = WINDOW_ARMS if t.dimension == WINDOW else tuple(WRITING.get(t.dimension, {}))
            if sorted(t.arms) != sorted(known):
                t.status, t.ended_at = "stopped", utcnow().replace(tzinfo=None)
                t.result = {**(t.result or {}), "statement": "Stopped: its options changed."}
        s.flush()
        if _active(s, True) is None and not s.scalar(
            select(ContentTest.id).where(ContentTest.dimension == WINDOW)
        ):
            s.add(ContentTest(dimension=WINDOW, arms=list(WINDOW_ARMS)))
        if _active(s, False) is None:
            done = set(
                s.scalars(select(ContentTest.dimension).where(ContentTest.status != "stopped"))
            )
            nxt = next((d for d in WRITING if d not in done), None)
            if nxt:
                s.add(ContentTest(dimension=nxt, arms=list(WRITING[nxt])))
                s.add(
                    AuditLog(
                        actor="autopilot",
                        action="test.start",
                        target=None,
                        detail={"dimension": nxt},
                    )
                )
        s.commit()


def _assign(s: Session, test: ContentTest, unit_id: str) -> str:
    old = s.scalar(
        select(TestAssignment.arm).where(
            TestAssignment.test_id == test.id, TestAssignment.unit_id == unit_id
        )
    )
    if old:
        return old
    n = (
        s.scalar(
            select(func.count())
            .select_from(TestAssignment)
            .where(TestAssignment.test_id == test.id)
        )
        or 0
    )
    # Shuffled pairs: the first of each pair is a hash coin flip, the second is the other one.
    pair = hashlib.sha256(f"{test.id}:{n // 2}".encode()).digest()[0] % 2
    arm = test.arms[(pair + n) % 2]
    s.add(TestAssignment(test_id=test.id, unit_id=unit_id, arm=arm))
    s.flush()
    return arm


def writing_instructions(sf: sessionmaker[Session], topic_id: str) -> tuple[str, ...]:
    """Instructions for one topic: earlier winners plus the option this topic was assigned."""
    ensure_tests(sf)
    with sf() as s:
        out = [
            WRITING[t.dimension][t.winner]
            for t in s.scalars(
                select(ContentTest)
                .where(ContentTest.status == "concluded", ContentTest.winner.is_not(None))
                .order_by(ContentTest.created_at)
            )
            if t.dimension in WRITING and t.winner in WRITING[t.dimension]
        ]
        test = _active(s, False)
        if test is not None:
            out.append(WRITING[test.dimension][_assign(s, test, topic_id)])
        s.commit()
    return tuple(out)


def window_arm(s: Session, draft_id: str) -> str | None:
    test = _active(s, True)
    if test is not None:
        return _assign(s, test, draft_id)
    won = s.scalar(
        select(ContentTest.winner).where(
            ContentTest.dimension == WINDOW, ContentTest.status == "concluded"
        )
    )
    # A winner gets two thirds of the slots; the rest stay open so it can be proven wrong.
    if won and hashlib.sha256(draft_id.encode()).digest()[0] % 3:
        return won
    return None


def _unit(s: Session, test: ContentTest, r: FeedbackRow) -> str | None:
    if test.dimension == WINDOW:
        return r.draft_id
    payload = s.scalar(
        select(DraftVersion.payload).where(
            DraftVersion.draft_id == r.draft_id, DraftVersion.seq == 1
        )
    )
    return (payload or {}).get("topic_id")


def evaluate(sf: sessionmaker[Session]) -> list[dict[str, Any]]:
    """Update every active test; conclude only on enough measured posts and a clear result."""
    rows = collect(sf, window_days=120)
    scores = audience_scores(rows)
    out = []
    with sf() as s:
        for t in s.scalars(select(ContentTest).where(ContentTest.status == "active")):
            arms: dict[str, str] = {
                u: a
                for u, a in s.execute(
                    select(TestAssignment.unit_id, TestAssignment.arm).where(
                        TestAssignment.test_id == t.id
                    )
                ).all()
            }
            by_draft = {
                r.draft_id: arms[u] for r in rows if (u := _unit(s, t, r)) is not None and u in arms
            }
            v = verdict(
                rows,
                lambda r, b=by_draft: b.get(r.draft_id),
                scores={k: x for k, x in scores.items() if k in by_draft},
            )
            counts = {
                a: {
                    "assigned": sum(1 for x in arms.values() if x == a),
                    "measured": sum(1 for k, x in by_draft.items() if x == a and k in scores),
                }
                for a in t.arms
            }
            t.result = {"counts": counts, "statement": v.text}
            full = all(c["measured"] >= STOP_AT for c in counts.values())
            if v.winner or full:
                t.status, t.winner = "concluded", v.winner
                t.ended_at = utcnow().replace(tzinfo=None)
                s.add(
                    AuditLog(
                        actor="autopilot",
                        action="test.concluded",
                        target=t.id,
                        detail={"dimension": t.dimension, "winner": v.winner, **t.result},
                    )
                )
            out.append({"dimension": t.dimension, "status": t.status, **t.result})
        s.commit()
    ensure_tests(sf)
    return out
