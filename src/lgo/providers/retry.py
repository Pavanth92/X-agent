"""Bounded retry with full-jitter exponential backoff and a wall-clock cap."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from lgo.providers.base import ProviderError


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 2
    base_delay_s: float = 1.0
    max_delay_s: float = 30.0
    wall_clock_s: float = 300.0

    def delay_for(self, attempt: int, error: ProviderError, rng: random.Random) -> float:
        if error.retry_after_s is not None:
            return min(error.retry_after_s, self.max_delay_s)
        cap = min(self.max_delay_s, self.base_delay_s * (2 ** (attempt - 1)))
        return rng.uniform(0, cap)


def call_with_retry[T](
    fn: Callable[[], T],
    policy: RetryPolicy,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    rng: random.Random | None = None,
) -> tuple[T, int]:
    """Run fn, retrying retryable ProviderErrors. Returns (result, attempts).

    Non-retryable errors and the final retryable error propagate with
    `attempts` attached so the ledger can record it.
    """
    rng = rng or random.Random()  # noqa: S311 - jitter, not security
    start = clock()
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn(), attempt
        except ProviderError as exc:
            exc.attempts = attempt
            if not exc.retryable or attempt > policy.max_retries:
                raise
            delay = policy.delay_for(attempt, exc, rng)
            if clock() - start + delay > policy.wall_clock_s:
                raise
            sleep(delay)
