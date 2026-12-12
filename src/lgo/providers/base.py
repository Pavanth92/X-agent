"""Provider protocol and error types."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from lgo.schemas.llm import JsonSchema, LLMRequest, RawResult


class ProviderError(Exception):
    """Base class. `kind` is stored in llm_calls.error_kind."""

    kind = "provider_error"
    retryable = False

    def __init__(self, message: str = "", *, retry_after_s: float | None = None) -> None:
        super().__init__(message or self.kind)
        self.retry_after_s = retry_after_s
        self.attempts = 0


class ProviderUnavailableError(ProviderError):
    kind = "unavailable"
    retryable = True


class ProviderTimeoutError(ProviderError):
    kind = "timeout"
    retryable = True


class ProviderRateLimitedError(ProviderError):
    kind = "rate_limited"
    retryable = True


class ProviderServerError(ProviderError):
    kind = "server_error"
    retryable = True


class ProviderBadRequestError(ProviderError):
    kind = "bad_request"


class ProviderModelMissingError(ProviderError):
    kind = "model_missing"


class InvalidOutputError(ProviderError):
    kind = "invalid_output"


class BudgetRejectedError(ProviderError):
    kind = "budget"


class ProviderDisabledError(ProviderError):
    kind = "disabled"


class AllProvidersFailedError(Exception):
    """Raised when every candidate in a route was skipped or failed. Never papered over."""

    def __init__(self, task: str, reasons: list[str]) -> None:
        self.task = task
        self.reasons = reasons
        super().__init__(f"no provider produced a valid result for {task!r}: " + "; ".join(reasons))


@runtime_checkable
class ProviderAdapter(Protocol):
    name: str

    def generate(
        self,
        request: LLMRequest,
        *,
        model_id: str,
        json_schema: JsonSchema | None,
        timeout_s: float,
    ) -> RawResult: ...
