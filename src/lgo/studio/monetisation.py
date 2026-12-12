"""Monetisation tracking. Records only; nothing is promoted or sent anywhere automatically."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lgo.db.models import MONETISATION_KINDS, AuditLog, ContentPackage, MonetisationOpportunity

DISCLOSURE_REQUIRED = {"affiliate", "sponsorship"}


class OpportunityInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: str
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=2000)
    niche_id: str | None = None
    partner: str = Field(default="", max_length=120)
    disclosure: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def _check(self) -> OpportunityInput:
        if self.kind not in MONETISATION_KINDS:
            raise ValueError(f"kind must be one of {', '.join(MONETISATION_KINDS)}")
        if self.kind in DISCLOSURE_REQUIRED and not self.disclosure:
            raise ValueError(
                "affiliate and sponsorship opportunities need a disclosure text "
                "(for example '#ad' or 'Affiliate link')"
            )
        if self.niche_id == "":
            self.niche_id = None
        return self


def create_opportunity(sf: sessionmaker[Session], data: OpportunityInput) -> str:
    with sf() as s:
        row = MonetisationOpportunity(
            kind=data.kind,
            title=data.title,
            description=data.description or None,
            niche_id=data.niche_id,
            partner=data.partner or None,
            disclosure=data.disclosure or None,
            status="idea",
        )
        s.add(row)
        s.flush()
        s.add(
            AuditLog(
                actor="human",
                action="monetisation.create",
                target=row.id,
                detail={"kind": data.kind},
            )
        )
        s.commit()
        return row.id


def set_status(sf: sessionmaker[Session], opp_id: str, status: str) -> None:
    if status not in ("idea", "evaluating", "active", "closed"):
        raise ValueError("unknown status")
    with sf() as s:
        row = s.get(MonetisationOpportunity, opp_id)
        if row is None:
            raise LookupError("not found")
        row.status = status
        s.commit()


def link_package(sf: sessionmaker[Session], package_id: str, opp_id: str | None) -> None:
    with sf() as s:
        pkg = s.get(ContentPackage, package_id)
        if pkg is None:
            raise LookupError("package not found")
        if opp_id:
            opp = s.get(MonetisationOpportunity, opp_id)
            if opp is None:
                raise LookupError("opportunity not found")
            if opp.status == "closed":
                raise ValueError("opportunity is closed")
        pkg.monetisation_id = opp_id or None
        s.commit()


def disclosure_for(s: Session, pkg: ContentPackage) -> str | None:
    if not pkg.monetisation_id:
        return None
    opp = s.get(MonetisationOpportunity, pkg.monetisation_id)
    return opp.disclosure if opp else None


def list_opportunities(sf: sessionmaker[Session]) -> list[MonetisationOpportunity]:
    with sf() as s:
        return list(
            s.scalars(
                select(MonetisationOpportunity).order_by(MonetisationOpportunity.created_at.desc())
            )
        )
