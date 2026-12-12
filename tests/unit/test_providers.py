from __future__ import annotations

import json
import random

import pytest
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.config import ProvidersFile
from lgo.db.models import LLMCall
from lgo.providers.adapters.fake import FAKE_MARK, FakeAdapter
from lgo.providers.base import (
    AllProvidersFailedError,
    ProviderBadRequestError,
    ProviderRateLimitedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from lgo.providers.ledger import Ledger
from lgo.providers.retry import RetryPolicy, call_with_retry
from lgo.providers.router import ProviderRouter
from lgo.schemas.llm import JsonSchema, LLMRequest, Message, RawResult


class Brief(BaseModel):
    title: str = Field(min_length=3, max_length=80)
    points: list[str] = Field(min_length=1, max_length=3)


REQ = LLMRequest(
    task="demo", system="You write briefs.", messages=(Message(role="user", content="idea"),)
)


def cfg(**overrides: object) -> ProvidersFile:
    data: dict = {
        "providers": {
            "fake": {"kind": "fake", "enabled": True, "models": {"echo": {"id": "fake-echo"}}},
            "local": {
                "kind": "local",
                "enabled": True,
                "base_url": "http://127.0.0.1:11434",
                "max_retries": 2,
                "models": {"m": {"id": "local-m"}},
            },
            "cloudy": {
                "kind": "cloud",
                "enabled": True,
                "models": {
                    "c": {
                        "id": "cloud-c",
                        "price_in_per_mtok_minor": 100,
                        "price_out_per_mtok_minor": 100,
                    }
                },
            },
        },
        "budget": {"cloud_month_limit_minor": 0, "cloud_day_limit_minor": 0},
        "routes": {
            "fake_only": ["fake:echo"],
            "cloud_then_local": ["cloudy:c", "local:m"],
            "cloud_only": ["cloudy:c"],
            "local_only": ["local:m"],
        },
    }
    data.update(overrides)
    return ProvidersFile.model_validate(data)


class SpyAdapter:
    """Records whether anything would have been transmitted."""

    def __init__(self, name: str, outcomes: list[object]) -> None:
        self.name = name
        self.outcomes = outcomes
        self.calls = 0

    def generate(
        self,
        request: LLMRequest,
        *,
        model_id: str,
        json_schema: JsonSchema | None,
        timeout_s: float,
    ) -> RawResult:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return RawResult(text=str(outcome), model=model_id, input_tokens=5, output_tokens=7)


def calls(sf: sessionmaker[Session]) -> list[LLMCall]:
    with sf() as s:
        return list(s.scalars(select(LLMCall).order_by(LLMCall.created_at, LLMCall.id)))


GOOD = json.dumps({"title": "A real title", "points": ["one"]})


def test_fake_adapter_produces_schema_valid_labelled_output(
    session_factory: sessionmaker[Session],
) -> None:
    router = ProviderRouter(cfg(), {"fake": FakeAdapter()}, Ledger(session_factory))
    result = router.generate("fake_only", REQ, Brief)
    assert result.provider == "fake"
    assert result.parsed.title.startswith(FAKE_MARK[:10])
    rows = calls(session_factory)
    assert len(rows) == 1 and rows[0].status == "ok" and rows[0].schema_ok


def test_zero_cloud_budget_rejects_before_transmission(
    session_factory: sessionmaker[Session],
) -> None:
    cloud = SpyAdapter("cloudy", [GOOD])
    router = ProviderRouter(cfg(), {"cloudy": cloud}, Ledger(session_factory))
    with pytest.raises(AllProvidersFailedError):
        router.generate("cloud_only", REQ, Brief)
    assert cloud.calls == 0
    (row,) = calls(session_factory)
    assert row.status == "rejected_budget" and row.transmitted is False and row.cost_minor == 0


def test_cloud_rejected_then_local_used(session_factory: sessionmaker[Session]) -> None:
    cloud, local = SpyAdapter("cloudy", [GOOD]), SpyAdapter("local", [GOOD])
    router = ProviderRouter(cfg(), {"cloudy": cloud, "local": local}, Ledger(session_factory))
    result = router.generate("cloud_then_local", REQ, Brief)
    assert result.provider == "local" and cloud.calls == 0
    assert [r.status for r in calls(session_factory)] == ["rejected_budget", "ok"]


def test_unknown_price_cloud_is_refused_even_with_budget(
    session_factory: sessionmaker[Session],
) -> None:
    c = cfg(budget={"cloud_month_limit_minor": 10_000, "cloud_day_limit_minor": 1_000})
    c.providers["cloudy"].models["c"].price_in_per_mtok_minor = None
    cloud = SpyAdapter("cloudy", [GOOD])
    router = ProviderRouter(c, {"cloudy": cloud}, Ledger(session_factory))
    with pytest.raises(AllProvidersFailedError, match="price unknown"):
        router.generate("cloud_only", REQ, Brief)
    assert cloud.calls == 0


def test_cloud_allowed_when_budget_positive_and_cost_recorded(
    session_factory: sessionmaker[Session],
) -> None:
    c = cfg(budget={"cloud_month_limit_minor": 10_000, "cloud_day_limit_minor": 1_000})
    cloud = SpyAdapter("cloudy", [GOOD])
    router = ProviderRouter(c, {"cloudy": cloud}, Ledger(session_factory))
    result = router.generate("cloud_only", REQ, Brief)
    assert result.provider == "cloudy"
    (row,) = calls(session_factory)
    assert row.cost_minor >= 1 and row.provider_kind == "cloud"


def test_disabled_provider_is_never_called(session_factory: sessionmaker[Session]) -> None:
    c = cfg()
    c.providers["local"].enabled = False
    local = SpyAdapter("local", [GOOD])
    router = ProviderRouter(c, {"local": local}, Ledger(session_factory))
    with pytest.raises(AllProvidersFailedError, match="disabled"):
        router.generate("local_only", REQ, Brief)
    assert local.calls == 0
    assert calls(session_factory)[0].status == "rejected_disabled"


@pytest.mark.parametrize(
    "bad",
    [
        "not json at all",
        json.dumps({"title": "x"}),
        json.dumps({"title": "ok title", "points": []}),
    ],
)
def test_invalid_structured_output_is_rejected(
    session_factory: sessionmaker[Session], bad: str
) -> None:
    router = ProviderRouter(cfg(), {"local": SpyAdapter("local", [bad])}, Ledger(session_factory))
    with pytest.raises(AllProvidersFailedError, match="invalid structured output"):
        router.generate("local_only", REQ, Brief)
    (row,) = calls(session_factory)
    assert row.status == "invalid_output" and row.schema_ok is False


def test_retries_are_bounded_and_recorded(session_factory: sessionmaker[Session]) -> None:
    local = SpyAdapter(
        "local", [ProviderTimeoutError(), ProviderTimeoutError(), ProviderTimeoutError(), GOOD]
    )
    router = ProviderRouter(cfg(), {"local": local}, Ledger(session_factory), sleep=lambda _s: None)
    with pytest.raises(AllProvidersFailedError, match="timeout"):
        router.generate("local_only", REQ, Brief)
    assert local.calls == 3  # 1 + max_retries(2)
    (row,) = calls(session_factory)
    assert (
        row.status == "error"
        and row.attempts == 3
        and row.error_kind
        and "timeout" in row.error_kind
    )


def test_transient_error_then_success(session_factory: sessionmaker[Session]) -> None:
    local = SpyAdapter("local", [ProviderUnavailableError(), GOOD])
    router = ProviderRouter(cfg(), {"local": local}, Ledger(session_factory), sleep=lambda _s: None)
    result = router.generate("local_only", REQ, Brief)
    assert result.attempts == 2


def test_non_retryable_error_not_retried(session_factory: sessionmaker[Session]) -> None:
    local = SpyAdapter("local", [ProviderBadRequestError("nope"), GOOD])
    router = ProviderRouter(cfg(), {"local": local}, Ledger(session_factory), sleep=lambda _s: None)
    with pytest.raises(AllProvidersFailedError):
        router.generate("local_only", REQ, Brief)
    assert local.calls == 1


def test_missing_adapter_fails_visibly(session_factory: sessionmaker[Session]) -> None:
    router = ProviderRouter(cfg(), {}, Ledger(session_factory))
    with pytest.raises(AllProvidersFailedError, match="no adapter"):
        router.generate("local_only", REQ, Brief)


def test_ledger_never_stores_prompt_text(session_factory: sessionmaker[Session]) -> None:
    secret_prompt = LLMRequest(
        task="demo", system="sys", messages=(Message(role="user", content="PRIVATE-NOTE-123"),)
    )
    router = ProviderRouter(cfg(), {"fake": FakeAdapter()}, Ledger(session_factory))
    router.generate("fake_only", secret_prompt, Brief)
    (row,) = calls(session_factory)
    dumped = " ".join(str(getattr(row, c.key)) for c in LLMCall.__table__.columns)
    assert "PRIVATE-NOTE-123" not in dumped
    assert row.prompt_chars > 0 and len(row.prompt_fingerprint) == 16


def test_fake_cannot_be_mixed_into_real_routes() -> None:
    with pytest.raises(ValueError, match="mixes the fake provider"):
        cfg(routes={"r": ["local:m", "fake:echo"]})


def test_retry_after_is_honoured() -> None:
    delays: list[float] = []
    attempts = iter([ProviderRateLimitedError(retry_after_s=7), "ok"])

    def fn() -> str:
        item = next(attempts)
        if isinstance(item, Exception):
            raise item
        return item

    result, n = call_with_retry(
        fn, RetryPolicy(max_retries=2), sleep=delays.append, rng=random.Random(0)
    )
    assert (result, n) == ("ok", 2)
    assert delays == [7]
