"""Demo pipeline contracts: a manually supplied idea in, a structured idea brief out."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DemoRoute = Literal["demo", "demo_fake"]


class IdeaInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=10, max_length=1000)
    pillar_key: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,39}$")
    route: DemoRoute = "demo"

    @field_validator("text")
    @classmethod
    def _no_control_chars(cls, value: str) -> str:
        if any(ord(c) < 32 and c not in "\n\t" for c in value):
            raise ValueError("idea text contains control characters")
        return value


class IdeaBrief(BaseModel):
    """What the model must return. Stored and displayed as data only."""

    model_config = ConfigDict(extra="forbid")

    angle: str = Field(min_length=5, max_length=280, description="One-sentence angle for a post")
    hook: str = Field(min_length=5, max_length=200, description="A possible opening line")
    outline: list[str] = Field(min_length=1, max_length=5, description="Key points, in order")
    evidence_needed: list[str] = Field(
        max_length=5, description="Facts or numbers that need a source before posting"
    )
    needs_lokesh_input: list[str] = Field(
        max_length=5,
        description="Personal details only Lokesh can supply; never invented by the model",
    )

    @field_validator("outline", "evidence_needed", "needs_lokesh_input")
    @classmethod
    def _items_bounded(cls, items: list[str]) -> list[str]:
        cleaned = [i.strip() for i in items]
        if any(not i or len(i) > 200 for i in cleaned):
            raise ValueError("each item must be 1-200 characters")
        return cleaned

    def as_text(self) -> str:
        lines = [f"Angle: {self.angle}", f"Hook: {self.hook}", "Outline:"]
        lines += [f"- {p}" for p in self.outline]
        if self.evidence_needed:
            lines += ["Evidence needed:", *[f"- {e}" for e in self.evidence_needed]]
        if self.needs_lokesh_input:
            lines += ["Needs Lokesh's input:", *[f"- {q}" for q in self.needs_lokesh_input]]
        return "\n".join(lines)
