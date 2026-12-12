"""Typed request/response contracts for the provider layer."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=50_000)


class LLMRequest(BaseModel):
    """What a pipeline step asks for. It names a route, never a provider or model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    system: str = Field(min_length=1, max_length=20_000)
    messages: tuple[Message, ...] = Field(min_length=1, max_length=20)
    max_output_tokens: int = Field(default=800, ge=1, le=8_000)
    temperature: float = Field(default=0.4, ge=0.0, le=2.0)

    def prompt_text(self) -> str:
        return self.system + "\n" + "\n".join(m.content for m in self.messages)


class RawResult(BaseModel):
    """What an adapter returns. Text is untrusted data until validated."""

    model_config = ConfigDict(extra="forbid")

    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class LLMResult[T: BaseModel](BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    provider: str
    provider_kind: str
    model: str
    parsed: T
    text: str
    latency_ms: int
    attempts: int
    llm_call_id: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    skipped: list[str] = Field(default_factory=list)


JsonSchema = dict[str, Any]
