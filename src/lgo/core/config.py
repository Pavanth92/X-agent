"""Application settings and typed loading of config/*.yaml.

Config is read with yaml.safe_load and validated by Pydantic. Nothing in the
database or in model output can change it: it is only read from disk.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]

ProviderKind = Literal["fake", "local", "cloud"]


class Settings(BaseSettings):
    """Runtime settings. Override with LGO_* environment variables (no .env file is read)."""

    model_config = SettingsConfigDict(env_prefix="LGO_", extra="ignore")

    data_dir: Path = REPO_ROOT / "data"
    config_dir: Path = REPO_ROOT / "config"
    backup_dir: Path = REPO_ROOT.parent / "lgo-backups"  # outside the Git repository
    db_filename: str = "lgo.db"
    host: Literal["127.0.0.1"] = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)

    @property
    def db_path(self) -> Path:
        return self.data_dir / self.db_filename

    @property
    def db_url(self) -> str:
        return f"sqlite:///{self.db_path.as_posix()}"


class ModelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    # Prices in minor units (paise) per million tokens; None = unknown, treated as unaffordable for
    # cloud providers by the budget gate.
    price_in_per_mtok_minor: int | None = None
    price_out_per_mtok_minor: int | None = None
    context_tokens: int | None = None
    # Ollama only: reasoning ("thinking") models such as qwen3 spend the output budget on hidden
    # reasoning unless this is false. None = leave the model's default.
    think: bool | None = None


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ProviderKind
    enabled: bool = False
    base_url: HttpUrl | None = None
    timeout_s: float = Field(default=60.0, gt=0, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)
    api_key_ref: str | None = None
    models: dict[str, ModelSpec] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _local_must_be_loopback(self) -> ProviderConfig:
        if self.kind == "local" and self.base_url is not None:
            host = self.base_url.host or ""
            if host not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("local providers must use a loopback base_url")
        return self


class BudgetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: Literal["INR"] = "INR"
    cloud_month_limit_minor: int = Field(default=0, ge=0)
    cloud_day_limit_minor: int = Field(default=0, ge=0)


class ProvidersFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: dict[str, ProviderConfig]
    budget: BudgetConfig = BudgetConfig()
    routes: dict[str, list[str]] = Field(default_factory=dict)

    @field_validator("routes")
    @classmethod
    def _route_entries_are_provider_model(
        cls, routes: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        for task, entries in routes.items():
            for entry in entries:
                if entry.count(":") != 1:
                    raise ValueError(f"route {task!r} entry {entry!r} must be 'provider:model'")
        return routes

    @model_validator(mode="after")
    def _routes_reference_known_models(self) -> ProvidersFile:
        for task, entries in self.routes.items():
            for entry in entries:
                provider, model = entry.split(":")
                if provider not in self.providers:
                    raise ValueError(f"route {task!r} uses unknown provider {provider!r}")
                if model not in self.providers[provider].models:
                    raise ValueError(f"route {task!r} uses unknown model {entry!r}")
            kinds = {self.providers[e.split(":")[0]].kind for e in entries}
            if "fake" in kinds and len(entries) > 1:
                # The fake provider must never be a silent fallback for real work.
                raise ValueError(f"route {task!r} mixes the fake provider with real providers")
        return self


def load_yaml(path: Path) -> object:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_providers(path: Path | None = None) -> ProvidersFile:
    path = path or get_settings().config_dir / "providers.yaml"
    return ProvidersFile.model_validate(load_yaml(path))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
