"""Ollama adapter over its local HTTP API (/api/chat with a JSON-schema `format`).

Only loopback base URLs are accepted (enforced in config validation).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from lgo.providers.base import (
    ProviderBadRequestError,
    ProviderError,
    ProviderModelMissingError,
    ProviderRateLimitedError,
    ProviderServerError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from lgo.schemas.llm import JsonSchema, LLMRequest, RawResult

CONNECT_TIMEOUT_S = 5.0


@dataclass
class OllamaStatus:
    reachable: bool
    version: str | None = None
    models: list[str] = field(default_factory=list)
    error: str | None = None


class OllamaAdapter:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        *,
        think_by_model: dict[str, bool] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._think = dict(think_by_model or {})
        self._transport = transport

    def _client(self, timeout_s: float) -> httpx.Client:
        return httpx.Client(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_s, connect=CONNECT_TIMEOUT_S),
            transport=self._transport,
            trust_env=False,  # never route local traffic through a proxy
        )

    def generate(
        self,
        request: LLMRequest,
        *,
        model_id: str,
        json_schema: JsonSchema | None,
        timeout_s: float,
    ) -> RawResult:
        messages = [{"role": "system", "content": request.system}]
        messages += [{"role": m.role, "content": m.content} for m in request.messages]
        body: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_output_tokens,
            },
        }
        if json_schema is not None:
            body["format"] = json_schema
        if model_id in self._think:
            body["think"] = self._think[model_id]

        try:
            with self._client(timeout_s) as client:
                resp = client.post("/api/chat", json=body)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(f"ollama timed out after {timeout_s}s") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailableError("ollama is not reachable") from exc

        _raise_for_status(resp, model_id)

        try:
            data = resp.json()
            text = data["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderBadRequestError("unexpected response shape from ollama") from exc
        if not isinstance(text, str):
            raise ProviderBadRequestError("ollama returned non-text content")

        return RawResult(
            text=text,
            model=str(data.get("model") or model_id),
            input_tokens=_int_or_none(data.get("prompt_eval_count")),
            output_tokens=_int_or_none(data.get("eval_count")),
        )

    def unload(self, model_id: str, timeout_s: float = 10.0) -> bool:
        """Ask Ollama to free the model from GPU memory now (keep_alive=0)."""
        try:
            with self._client(timeout_s) as client:
                resp = client.post("/api/generate", json={"model": model_id, "keep_alive": 0})
            return resp.status_code < 400
        except httpx.HTTPError:
            return False

    def status(self, timeout_s: float = 3.0) -> OllamaStatus:
        try:
            with self._client(timeout_s) as client:
                version = client.get("/api/version").json().get("version")
                tags = client.get("/api/tags").json().get("models", [])
        except (httpx.HTTPError, ValueError) as exc:
            return OllamaStatus(reachable=False, error=type(exc).__name__)
        names = sorted(str(m.get("name")) for m in tags if isinstance(m, dict))
        return OllamaStatus(reachable=True, version=str(version), models=names)


def loaded_models(adapter: OllamaAdapter, timeout_s: float = 3.0) -> list[dict[str, Any]]:
    """Ollama /api/ps: loaded models with total size and the part held in VRAM (bytes)."""
    try:
        with adapter._client(timeout_s) as client:
            data = client.get("/api/ps").json()
    except (httpx.HTTPError, ValueError):
        return []
    return [m for m in data.get("models", []) if isinstance(m, dict)]


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _raise_for_status(resp: httpx.Response, model_id: str) -> None:
    if resp.status_code < 400:
        return
    detail = resp.text[:200]
    err: ProviderError
    if resp.status_code == 404:
        err = ProviderModelMissingError(f"model {model_id!r} is not pulled in ollama")
    elif resp.status_code == 429:
        retry_after = resp.headers.get("retry-after")
        err = ProviderRateLimitedError(
            "ollama busy", retry_after_s=float(retry_after) if retry_after else None
        )
    elif resp.status_code >= 500:
        err = ProviderServerError(f"ollama server error {resp.status_code}: {detail}")
    else:
        err = ProviderBadRequestError(f"ollama rejected request {resp.status_code}: {detail}")
    raise err
