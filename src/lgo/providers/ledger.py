"""Usage ledger: one llm_calls row for every provider attempt, including rejections."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.redact import fingerprint, redact
from lgo.core.time import IST, utcnow
from lgo.db.models import LLMCall
from lgo.providers.budget import Spend


@dataclass
class CallRecord:
    provider: str
    provider_kind: str
    model: str
    task: str
    status: str
    prompt_text: str
    run_id: str | None = None
    error_kind: str | None = None
    error_detail: str | None = None
    attempts: int = 0
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_minor: int = 0
    schema_ok: bool | None = None
    output_chars: int | None = None
    transmitted: bool = False
    step: str | None = None
    prompt_version: str | None = None


class Ledger:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sf = session_factory

    def record(self, rec: CallRecord) -> str:
        """Persist a call. Stores a fingerprint and size of the prompt, never the prompt itself."""
        error_kind = rec.error_kind
        if rec.error_detail:
            error_kind = f"{rec.error_kind}: {redact(rec.error_detail)}"[:60]
        row = LLMCall(
            run_id=rec.run_id,
            provider=rec.provider,
            provider_kind=rec.provider_kind,
            model=rec.model,
            task=rec.task,
            status=rec.status,
            error_kind=error_kind,
            attempts=rec.attempts,
            latency_ms=rec.latency_ms,
            input_tokens=rec.input_tokens,
            output_tokens=rec.output_tokens,
            cost_minor=rec.cost_minor,
            schema_ok=rec.schema_ok,
            prompt_fingerprint=fingerprint(rec.prompt_text),
            prompt_chars=len(rec.prompt_text),
            output_chars=rec.output_chars,
            transmitted=rec.transmitted,
            step=rec.step,
            prompt_version=rec.prompt_version,
        )
        with self._sf() as s:
            s.add(row)
            s.commit()
            return row.id

    def cloud_spend(self, now: datetime | None = None) -> Spend:
        """Cloud spend for the current IST day and IST month, in minor units."""
        now_ist = (now or utcnow()).astimezone(IST)
        day_start = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = day_start.replace(day=1)

        def total_since(start: datetime) -> int:
            start_utc_naive = start.astimezone(UTC).replace(tzinfo=None)  # DB stores naive UTC
            with self._sf() as s:
                value = s.scalar(
                    select(func.coalesce(func.sum(LLMCall.cost_minor), 0)).where(
                        LLMCall.provider_kind == "cloud",
                        LLMCall.created_at >= start_utc_naive,
                    )
                )
            return int(value or 0)

        return Spend(day_minor=total_since(day_start), month_minor=total_since(month_start))

    def summary(self, since: timedelta = timedelta(days=30)) -> list[tuple[str, str, int, int]]:
        """(provider, status, calls, cost_minor) for the dashboard."""
        cutoff = (utcnow() - since).replace(tzinfo=None)
        with self._sf() as s:
            rows = s.execute(
                select(
                    LLMCall.provider,
                    LLMCall.status,
                    func.count(),
                    func.coalesce(func.sum(LLMCall.cost_minor), 0),
                )
                .where(LLMCall.created_at >= cutoff)
                .group_by(LLMCall.provider, LLMCall.status)
                .order_by(LLMCall.provider, LLMCall.status)
            ).all()
        return [(r[0], r[1], int(r[2]), int(r[3])) for r in rows]
