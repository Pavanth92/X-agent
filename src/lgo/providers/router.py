"""Provider router: route -> candidates -> checks -> retry -> validate -> ledger.

Order of checks for each candidate, all *before* any network call:
1. provider enabled, 2. adapter registered, 3. budget gate.
Every candidate outcome, including rejections, is written to llm_calls.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from lgo.core.config import ProvidersFile
from lgo.providers.base import (
    AllProvidersFailedError,
    BudgetRejectedError,
    InvalidOutputError,
    ProviderAdapter,
    ProviderError,
)
from lgo.providers.budget import BudgetGate
from lgo.providers.ledger import CallRecord, Ledger
from lgo.providers.retry import RetryPolicy, call_with_retry
from lgo.schemas.llm import LLMRequest, LLMResult


def _parse_json_object(text: str) -> Any:
    """Parse a JSON value. Tolerates a ```json fence; never evaluates anything."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.lower().startswith("json"):
            stripped = stripped[4:]
    return json.loads(stripped)


class ProviderRouter:
    def __init__(
        self,
        config: ProvidersFile,
        adapters: Mapping[str, ProviderAdapter],
        ledger: Ledger,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._adapters = dict(adapters)
        self._ledger = ledger
        self._gate = BudgetGate(config.budget, ledger.cloud_spend)
        self._sleep = sleep

    def candidates(self, route: str) -> list[tuple[str, str]]:
        if route not in self._config.routes:
            raise KeyError(f"unknown route {route!r}")
        return [tuple(e.split(":", 1)) for e in self._config.routes[route]]  # type: ignore[misc]

    def generate[T: BaseModel](
        self,
        route: str,
        request: LLMRequest,
        output_model: type[T],
        *,
        run_id: str | None = None,
        step: str | None = None,
        prompt_version: str | None = None,
    ) -> LLMResult[T]:
        schema = output_model.model_json_schema()
        reasons: list[str] = []
        prompt = request.prompt_text()

        for provider_name, model_key in self.candidates(route):
            pcfg = self._config.providers[provider_name]
            mspec = pcfg.models[model_key]
            base = {
                "provider": provider_name,
                "provider_kind": pcfg.kind,
                "model": mspec.id,
                "task": request.task,
                "prompt_text": prompt,
                "run_id": run_id,
                "step": step,
                "prompt_version": prompt_version,
            }

            if not pcfg.enabled:
                self._ledger.record(
                    CallRecord(**base, status="rejected_disabled", error_kind="disabled")
                )
                reasons.append(f"{provider_name}: disabled")
                continue

            adapter = self._adapters.get(provider_name)
            if adapter is None:
                self._ledger.record(CallRecord(**base, status="error", error_kind="no_adapter"))
                reasons.append(f"{provider_name}: no adapter installed")
                continue

            try:
                cost_estimate = self._gate.check(pcfg, mspec, request)
            except BudgetRejectedError as exc:
                self._ledger.record(
                    CallRecord(
                        **base, status="rejected_budget", error_kind="budget", error_detail=str(exc)
                    )
                )
                reasons.append(f"{provider_name}: {exc}")
                continue

            policy = RetryPolicy(
                max_retries=pcfg.max_retries,
                wall_clock_s=pcfg.timeout_s * (pcfg.max_retries + 1),
            )
            started = time.perf_counter()

            def _call(
                adapter: ProviderAdapter = adapter,
                model_id: str = mspec.id,
                timeout: float = pcfg.timeout_s,
            ):
                return adapter.generate(
                    request, model_id=model_id, json_schema=schema, timeout_s=timeout
                )

            try:
                raw, attempts = call_with_retry(_call, policy, sleep=self._sleep)
            except ProviderError as exc:
                self._ledger.record(
                    CallRecord(
                        **base,
                        status="error",
                        error_kind=exc.kind,
                        error_detail=str(exc),
                        attempts=exc.attempts,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        transmitted=True,
                    )
                )
                reasons.append(f"{provider_name}: {exc.kind}")
                continue

            latency_ms = int((time.perf_counter() - started) * 1000)
            cost_minor = 0 if pcfg.kind != "cloud" else cost_estimate
            common = {
                **base,
                "model": raw.model or mspec.id,
                "attempts": attempts,
                "latency_ms": latency_ms,
                "input_tokens": raw.input_tokens,
                "output_tokens": raw.output_tokens,
                "cost_minor": cost_minor,
                "output_chars": len(raw.text),
                "transmitted": True,
            }
            try:
                parsed = output_model.model_validate(_parse_json_object(raw.text))
            except (json.JSONDecodeError, ValidationError) as exc:
                err = InvalidOutputError(type(exc).__name__)
                self._ledger.record(
                    CallRecord(
                        **common, status="invalid_output", error_kind=err.kind, schema_ok=False
                    )
                )
                reasons.append(f"{provider_name}: invalid structured output")
                continue

            call_id = self._ledger.record(CallRecord(**common, status="ok", schema_ok=True))
            return LLMResult[output_model](  # type: ignore[valid-type]
                provider=provider_name,
                provider_kind=pcfg.kind,
                model=common["model"],
                parsed=parsed,
                text=raw.text,
                latency_ms=latency_ms,
                attempts=attempts,
                llm_call_id=call_id,
                input_tokens=raw.input_tokens,
                output_tokens=raw.output_tokens,
                skipped=reasons.copy(),
            )

        raise AllProvidersFailedError(request.task, reasons)
