"""Niche profiles and experiments: validation and CRUD. Edited only from the dashboard
(CSRF-protected) or tests; pipeline steps and model output can never write here."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.core.time import IST, utcnow
from lgo.db.models import AuditLog, Experiment, ExperimentNiche, Niche

FORMATS = ("question", "take", "explainer", "observation", "humour", "list")


def split_list(
    value: str | list[str] | None, *, max_items: int = 30, max_len: int = 120
) -> list[str]:
    """Accept a newline/comma-separated textarea value or a list; trim, dedupe, cap."""
    if value is None:
        return []
    parts = (
        value
        if isinstance(value, list)
        else value.replace("\r", "\n").replace(",", "\n").split("\n")
    )
    out: list[str] = []
    for p in parts:
        item = " ".join(str(p).split())[:max_len]
        if item and item.lower() not in {o.lower() for o in out}:
            out.append(item)
    return out[:max_items]


class NicheInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=1000)
    audience: str = Field(default="", max_length=500)
    core_topics: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    tone: str = Field(default="", max_length=400)
    formats: list[str] = Field(default_factory=list)
    excluded_topics: list[str] = Field(default_factory=list)
    source_keys: list[str] = Field(default_factory=list)
    instructions: str = Field(default="", max_length=1500)

    @field_validator("core_topics", "keywords", "excluded_topics", "source_keys", mode="before")
    @classmethod
    def _lists(cls, v: object) -> list[str]:
        return split_list(v)  # type: ignore[arg-type]

    @field_validator("formats", mode="before")
    @classmethod
    def _formats(cls, v: object) -> list[str]:
        items = [f.lower() for f in split_list(v)]  # type: ignore[arg-type]
        bad = [f for f in items if f not in FORMATS]
        if bad:
            raise ValueError(f"unknown formats: {', '.join(bad)} (allowed: {', '.join(FORMATS)})")
        return items


def validate_sources(niche: NicheInput, known_keys: set[str]) -> None:
    unknown = [k for k in niche.source_keys if k not in known_keys]
    if unknown:
        raise ValueError(
            f"unknown sources: {', '.join(unknown)} (approved: {', '.join(sorted(known_keys))})"
        )


def create_niche(sf: sessionmaker[Session], data: NicheInput, *, known_sources: set[str]) -> str:
    validate_sources(data, known_sources)
    with sf() as s:
        if s.scalar(select(Niche).where(Niche.name == data.name)):
            raise ValueError("a niche with this name already exists")
        row = Niche(**data.model_dump(), status="active")
        s.add(row)
        s.flush()
        s.add(
            AuditLog(
                actor="human", action="niche.create", target=row.id, detail={"name": data.name}
            )
        )
        s.commit()
        return row.id


def update_niche(
    sf: sessionmaker[Session], niche_id: str, data: NicheInput, *, known_sources: set[str]
) -> None:
    validate_sources(data, known_sources)
    with sf() as s:
        row = s.get(Niche, niche_id)
        if row is None:
            raise LookupError("niche not found")
        if row.status == "archived":
            raise ValueError("archived niches cannot be edited")
        clash = s.scalar(select(Niche).where(Niche.name == data.name, Niche.id != niche_id))
        if clash:
            raise ValueError("a niche with this name already exists")
        for k, v in data.model_dump().items():
            setattr(row, k, v)
        row.updated_at = utcnow().replace(tzinfo=None)
        s.add(
            AuditLog(
                actor="human", action="niche.update", target=niche_id, detail={"name": data.name}
            )
        )
        s.commit()


NICHE_TRANSITIONS = {
    "pause": ({"active"}, "paused"),
    "resume": ({"paused"}, "active"),
    "archive": ({"active", "paused"}, "archived"),
}


def set_niche_status(sf: sessionmaker[Session], niche_id: str, action: str) -> str:
    if action not in NICHE_TRANSITIONS:
        raise ValueError("unknown action")
    allowed, new = NICHE_TRANSITIONS[action]
    with sf() as s:
        row = s.get(Niche, niche_id)
        if row is None:
            raise LookupError("niche not found")
        if row.status not in allowed:
            raise ValueError(f"cannot {action} a niche that is {row.status}")
        row.status = new
        s.add(AuditLog(actor="human", action=f"niche.{action}", target=niche_id, detail={}))
        s.commit()
        return new


def list_niches(sf: sessionmaker[Session], *, include_archived: bool = True) -> list[Niche]:
    with sf() as s:
        q = select(Niche).order_by(Niche.created_at, Niche.name)
        if not include_archived:
            q = q.where(Niche.status != "archived")
        return list(s.scalars(q))


# --- experiments ----------------------------------------------------------------


class ExperimentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=100)
    niche_ids: list[str] = Field(min_length=2, max_length=8)
    drafts_per_niche: int = Field(ge=1, le=100)
    start_date: date
    end_date: date
    notes: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _check(self) -> ExperimentInput:
        if self.end_date < self.start_date:
            raise ValueError("end date is before start date")
        if len(set(self.niche_ids)) != len(self.niche_ids):
            raise ValueError("a niche is selected twice")
        return self


def create_experiment(sf: sessionmaker[Session], data: ExperimentInput) -> str:
    with sf() as s:
        niches = list(s.scalars(select(Niche).where(Niche.id.in_(data.niche_ids))))
        if len(niches) != len(data.niche_ids):
            raise ValueError("unknown niche selected")
        if any(n.status != "active" for n in niches):
            raise ValueError("only active niches can be added to an experiment")
        if s.scalar(select(Experiment).where(Experiment.name == data.name)):
            raise ValueError("an experiment with this name already exists")
        exp = Experiment(
            name=data.name,
            drafts_per_niche=data.drafts_per_niche,
            start_date=data.start_date.isoformat(),
            end_date=data.end_date.isoformat(),
            notes=data.notes or None,
            status="active",
        )
        s.add(exp)
        s.flush()
        for nid in data.niche_ids:
            s.add(ExperimentNiche(experiment_id=exp.id, niche_id=nid))
        s.add(
            AuditLog(
                actor="human",
                action="experiment.create",
                target=exp.id,
                detail={"name": data.name, "niches": data.niche_ids},
            )
        )
        s.commit()
        return exp.id


EXPERIMENT_TRANSITIONS = {
    "pause": ({"active"}, "paused"),
    "resume": ({"paused"}, "active"),
    "complete": ({"active", "paused"}, "completed"),
}


def set_experiment_status(sf: sessionmaker[Session], exp_id: str, action: str) -> str:
    if action not in EXPERIMENT_TRANSITIONS:
        raise ValueError("unknown action")
    allowed, new = EXPERIMENT_TRANSITIONS[action]
    with sf() as s:
        exp = s.get(Experiment, exp_id)
        if exp is None:
            raise LookupError("experiment not found")
        if exp.status not in allowed:
            raise ValueError(f"cannot {action} an experiment that is {exp.status}")
        exp.status = new
        s.add(AuditLog(actor="human", action=f"experiment.{action}", target=exp_id, detail={}))
        s.commit()
        return new


def today_ist() -> str:
    return utcnow().astimezone(IST).date().isoformat()


def experiment_is_running(exp: Experiment) -> bool:
    return exp.status == "active" and exp.start_date <= today_ist() <= exp.end_date


def experiment_niche_ids(sf: sessionmaker[Session], exp_id: str) -> list[str]:
    with sf() as s:
        return list(
            s.scalars(
                select(ExperimentNiche.niche_id)
                .where(ExperimentNiche.experiment_id == exp_id)
                .order_by(ExperimentNiche.niche_id)
            )
        )
