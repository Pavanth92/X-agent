"""Replaceable image-generation providers. Only manual handoff exists today.

A provider prepares a Handoff (what a person should do with the prompt) and may later be able
to generate. Nothing in this module talks to a network. Adding an API provider needs an
adapter registered in ADAPTERS, an explicit owner approval and a budget above ₹0.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ProviderUnavailableError(RuntimeError):
    """The provider cannot generate. The manual workflow still works."""


@dataclass(frozen=True)
class Handoff:
    provider: str
    prompt: str
    steps: tuple[str, ...]


class ImageProvider(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def label(self) -> str: ...

    @property
    def can_generate(self) -> bool: ...

    def prepare(self, prompt: str) -> Handoff: ...

    def generate(self, prompt: str) -> bytes: ...


@dataclass(frozen=True)
class ManualProvider:
    name: str
    label: str
    can_generate: bool = False

    def prepare(self, prompt: str) -> Handoff:
        return Handoff(
            self.name,
            prompt,
            (
                "Copy the prompt below.",
                f"Paste it into: {self.label}.",
                "Check every word, number and label in the result against the brief.",
                "Download the file and upload it here.",
            ),
        )

    def generate(self, prompt: str) -> bytes:
        raise ProviderUnavailableError(
            f"{self.label} is a manual handoff; no image API is connected"
        )


# kind "api" adapters by name. Empty on purpose: no image API is integrated or approved.
ADAPTERS: dict[str, Callable[[str, str], ImageProvider]] = {}


class Design(BaseModel):
    model_config = ConfigDict(extra="forbid")
    style: str = Field(default="Clean and modern", max_length=300)
    colours: str = Field(default="High contrast", max_length=300)
    typography: str = Field(default="Bold sans-serif headline", max_length=300)
    consistency: str = Field(default="Same look on every slide", max_length=300)
    avoid: str = Field(default="Clutter", max_length=300)


class ProviderEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["manual", "api"]
    label: str = Field(min_length=2, max_length=60)
    enabled: bool = False


class CreativeFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    design: Design = Field(default_factory=Design)
    providers: dict[str, ProviderEntry] = Field(
        default_factory=lambda: {
            "other_tool": ProviderEntry(kind="manual", label="Another tool", enabled=True)
        }
    )

    @model_validator(mode="after")
    def _api_stays_off(self) -> CreativeFile:
        for name, p in self.providers.items():
            if p.kind == "api" and p.enabled:
                raise ValueError(
                    f"creative provider '{name}' is an API provider; none is approved (budget ₹0)"
                )
        return self

    def available(self) -> list[ImageProvider]:
        out: list[ImageProvider] = []
        for name, p in self.providers.items():
            if p.enabled and p.kind == "manual":
                out.append(ManualProvider(name, p.label))
            elif p.enabled and name in ADAPTERS:  # pragma: no cover - no adapter exists
                out.append(ADAPTERS[name](name, p.label))
        return out


def load_creative(path: Path) -> CreativeFile:
    if not path.exists():
        return CreativeFile()
    return CreativeFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
