"""Failure alerts: one row per problem, counted, resolved when it goes away."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.redact import redact
from lgo.core.time import utcnow
from lgo.db.models import Alert


def raise_alert(sf: sessionmaker[Session], key: str, severity: str, message: str) -> None:
    now = utcnow().replace(tzinfo=None)
    with sf() as s:
        a = s.scalar(select(Alert).where(Alert.key == key[:60]))
        if a is None:
            s.add(Alert(key=key[:60], severity=severity, message=redact(message)[:500]))
        else:
            a.count = a.count + 1 if a.resolved_at is None else 1
            a.severity, a.message = severity, redact(message)[:500]
            a.last_seen, a.resolved_at = now, None
        s.commit()


def resolve_alert(sf: sessionmaker[Session], key: str) -> None:
    with sf() as s:
        a = s.scalar(select(Alert).where(Alert.key == key[:60], Alert.resolved_at.is_(None)))
        if a is not None:
            a.resolved_at = utcnow().replace(tzinfo=None)
            s.commit()


def open_alerts(sf: sessionmaker[Session]) -> list[Alert]:
    with sf() as s:
        return list(
            s.scalars(
                select(Alert).where(Alert.resolved_at.is_(None)).order_by(Alert.last_seen.desc())
            )
        )
