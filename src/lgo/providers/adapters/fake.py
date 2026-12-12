"""Fake provider for tests and offline demos.

It never touches the network. Every string it produces starts with FAKE_MARK so
fake output can never be mistaken for real content.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from lgo.schemas.llm import JsonSchema, LLMRequest, RawResult

FAKE_MARK = "[fake provider output]"

Responder = Callable[[LLMRequest, JsonSchema | None], str]


def _value_for(schema: dict[str, Any], defs: dict[str, Any], field: str) -> Any:
    if "$ref" in schema:
        return _value_for(defs[schema["$ref"].split("/")[-1]], defs, field)
    if "anyOf" in schema:
        non_null = [s for s in schema["anyOf"] if s.get("type") != "null"]
        return _value_for(non_null[0], defs, field) if non_null else None
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties", {})
        return {k: _value_for(v, defs, k) for k, v in props.items()}
    if kind == "array":
        n = max(1, schema.get("minItems", 1))
        return [_value_for(schema.get("items", {"type": "string"}), defs, field) for _ in range(n)]
    if kind == "integer":
        return max(0, schema.get("minimum", 0))
    if kind == "number":
        return float(max(0, schema.get("minimum", 0)))
    if kind == "boolean":
        return False
    text = f"{FAKE_MARK} {field}"
    max_len = schema.get("maxLength")
    return text[:max_len] if max_len else text


def schema_responder(_request: LLMRequest, schema: JsonSchema | None) -> str:
    if schema is None:
        return FAKE_MARK
    return json.dumps(_value_for(schema, schema.get("$defs", {}), "value"))


class FakeAdapter:
    name = "fake"

    def __init__(self, responder: Responder = schema_responder) -> None:
        self._responder = responder
        self.calls: list[LLMRequest] = []

    def generate(
        self,
        request: LLMRequest,
        *,
        model_id: str,
        json_schema: JsonSchema | None,
        timeout_s: float,
    ) -> RawResult:
        self.calls.append(request)
        text = self._responder(request, json_schema)
        return RawResult(
            text=text,
            model=model_id,
            input_tokens=len(request.prompt_text()) // 4,
            output_tokens=len(text) // 4,
        )
