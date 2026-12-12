from __future__ import annotations

import json

import httpx
import pytest

from lgo.providers.adapters.ollama import OllamaAdapter
from lgo.providers.base import (
    ProviderBadRequestError,
    ProviderModelMissingError,
    ProviderServerError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from lgo.schemas.llm import LLMRequest, Message

REQ = LLMRequest(task="demo", system="sys", messages=(Message(role="user", content="hi"),))
SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}


def adapter(handler) -> OllamaAdapter:
    return OllamaAdapter("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))


def test_sends_schema_and_parses_usage() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        seen["path"] = request.url.path
        return httpx.Response(
            200,
            json={
                "model": "m:1",
                "message": {"role": "assistant", "content": '{"a": "x"}'},
                "prompt_eval_count": 11,
                "eval_count": 5,
            },
        )

    raw = adapter(handler).generate(REQ, model_id="m:1", json_schema=SCHEMA, timeout_s=5)
    assert seen["path"] == "/api/chat"
    assert seen["format"] == SCHEMA and seen["stream"] is False
    assert seen["messages"][0] == {"role": "system", "content": "sys"}
    assert (raw.text, raw.input_tokens, raw.output_tokens) == ('{"a": "x"}', 11, 5)


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (httpx.ConnectError("refused"), ProviderUnavailableError),
        (httpx.ReadTimeout("slow"), ProviderTimeoutError),
    ],
)
def test_transport_errors_map_to_retryable_errors(exc: Exception, expected: type) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    with pytest.raises(expected):
        adapter(handler).generate(REQ, model_id="m", json_schema=None, timeout_s=1)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(404, ProviderModelMissingError), (500, ProviderServerError), (400, ProviderBadRequestError)],
)
def test_http_errors_are_visible(status: int, expected: type) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="error")

    with pytest.raises(expected):
        adapter(handler).generate(REQ, model_id="m", json_schema=None, timeout_s=1)


def test_unexpected_shape_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"nope": True})

    with pytest.raises(ProviderBadRequestError):
        adapter(handler).generate(REQ, model_id="m", json_schema=None, timeout_s=1)


def test_think_flag_sent_only_when_configured() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "{}"}})

    a = OllamaAdapter(
        "http://127.0.0.1:11434",
        think_by_model={"qwen3:4b": False},
        transport=httpx.MockTransport(handler),
    )
    a.generate(REQ, model_id="qwen3:4b", json_schema=None, timeout_s=1)
    a.generate(REQ, model_id="other:1b", json_schema=None, timeout_s=1)
    assert bodies[0]["think"] is False
    assert "think" not in bodies[1]


def test_status_reports_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    st = adapter(handler).status()
    assert not st.reachable and st.error


def test_status_lists_models() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.19"})
        return httpx.Response(200, json={"models": [{"name": "b:1"}, {"name": "a:1"}]})

    st = adapter(handler).status()
    assert st.reachable and st.version == "0.40.19" and st.models == ["a:1", "b:1"]
