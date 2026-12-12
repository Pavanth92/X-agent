"""Budget gate. Runs before any adapter is called, so a rejection never transmits anything."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from lgo.core.config import BudgetConfig, ModelSpec, ProviderConfig
from lgo.providers.base import BudgetRejectedError
from lgo.schemas.llm import LLMRequest

# Rough upper bound used only for estimating; real usage is recorded after the call.
CHARS_PER_TOKEN = 3


@dataclass(frozen=True)
class Spend:
    day_minor: int
    month_minor: int


def estimate_cost_minor(request: LLMRequest, model: ModelSpec) -> int | None:
    if model.price_in_per_mtok_minor is None or model.price_out_per_mtok_minor is None:
        return None
    in_tokens = len(request.prompt_text()) // CHARS_PER_TOKEN + 1
    out_tokens = request.max_output_tokens
    cost = (
        in_tokens * model.price_in_per_mtok_minor + out_tokens * model.price_out_per_mtok_minor
    ) / 1_000_000
    return max(1, int(cost + 0.999))


class BudgetGate:
    def __init__(self, budget: BudgetConfig, cloud_spend: Callable[[], Spend]) -> None:
        self._budget = budget
        self._cloud_spend = cloud_spend

    def check(self, provider: ProviderConfig, model: ModelSpec, request: LLMRequest) -> int:
        """Return the estimated cost in minor units, or raise BudgetRejectedError."""
        if provider.kind in ("fake", "local"):
            return 0

        month_limit = self._budget.cloud_month_limit_minor
        day_limit = self._budget.cloud_day_limit_minor
        if month_limit == 0 or day_limit == 0:
            raise BudgetRejectedError("cloud budget is zero")

        estimate = estimate_cost_minor(request, model)
        if estimate is None:
            raise BudgetRejectedError("model price unknown; cloud call refused")

        spend = self._cloud_spend()
        if spend.month_minor + estimate > month_limit:
            raise BudgetRejectedError("monthly cloud budget would be exceeded")
        if spend.day_minor + estimate > day_limit:
            raise BudgetRejectedError("daily cloud budget would be exceeded")
        return estimate
