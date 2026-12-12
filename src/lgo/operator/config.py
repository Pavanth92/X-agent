"""Operator settings from config/operator.yaml. Unreadable or missing means everything off."""

from __future__ import annotations

import os
import re
from datetime import date, time
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from lgo.experiments.metrics import is_post_url

LOCAL = "operator.local.yaml"  # this computer only, not in Git; wins over operator.yaml


class OperatorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operator_enabled: bool = False
    keep_awake: bool = True
    daily_items: int = Field(default=13, ge=1, le=30)
    produce_every_min: int = Field(default=45, ge=10, le=720)
    max_produce_runs: int = Field(default=16, ge=1, le=48)
    max_model_minutes: int = Field(default=180, ge=5, le=720)
    job_deadline_min: int = Field(default=40, ge=5, le=120)
    editorial_mode: Literal["shadow", "auto"] = "shadow"
    min_total: float = Field(default=3.8, ge=1, le=5)
    min_hook: float = Field(default=3.0, ge=1, le=5)
    publishing_mode: Literal["off", "test", "handoff"] = "off"
    publishing_provider: Literal["", "buffer", "typefully", "metricool"] = ""
    owner_consent: str = Field(default="", max_length=120)
    publishing_verified: str = Field(default="", max_length=200)
    publish_cap: int = Field(default=13, ge=0, le=20)
    min_gap_min: int = Field(default=45, ge=30, le=600)
    first_slot_ist: time = time(8, 0)
    last_slot_ist: time = time(22, 0)
    goal_impressions: int = Field(default=500_000, ge=1)
    goal_days: int = Field(default=30, ge=1, le=365)
    goal_start: date | None = None

    @model_validator(mode="before")
    @classmethod
    def _blank_date(cls, v: object) -> object:
        if isinstance(v, dict) and v.get("goal_start") == "":
            v = {**v, "goal_start": None}
        return v

    @model_validator(mode="after")
    def _publishing_needs(self) -> OperatorConfig:
        if self.publishing_mode != "off":
            if not self.owner_consent.strip():
                raise ValueError("publishing needs owner_consent")
            if not self.publishing_provider:
                raise ValueError("publishing needs publishing_provider")
        if self.publishing_mode == "handoff" and not is_post_url(self.publishing_verified):
            raise ValueError("handoff needs publishing_verified: the link of a real test post")
        if self.first_slot_ist >= self.last_slot_ist:
            raise ValueError("first_slot_ist must be before last_slot_ist")
        return self


def load_operator(path: Path) -> OperatorConfig:
    return OperatorConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def operator_config(path: Path) -> tuple[OperatorConfig, str | None]:
    """(config, problem). With a problem the config is the safe default: everything off."""
    try:
        base = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        local = path.with_name(LOCAL)
        if local.exists():
            base = {**base, **(yaml.safe_load(local.read_text(encoding="utf-8")) or {})}
        return OperatorConfig.model_validate(base), None
    except FileNotFoundError:
        return OperatorConfig(), "config/operator.yaml is missing"
    except (OSError, ValueError, yaml.YAMLError, ValidationError) as exc:
        return OperatorConfig(), f"config/operator.yaml is not valid: {str(exc)[:200]}"


def set_operator_enabled(path: Path, enabled: bool) -> None:
    """The only key the dashboard may change. Keeps comments; replaces the file in one step."""
    if path.with_name(LOCAL).exists():
        path = path.with_name(LOCAL)
    text = path.read_text(encoding="utf-8")
    new, n = re.subn(
        r"^operator_enabled:\s*(?:true|false)\b",
        f"operator_enabled: {'true' if enabled else 'false'}",
        text,
        count=1,
        flags=re.M,
    )
    if n != 1:
        raise ValueError("operator_enabled line not found")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, path)
