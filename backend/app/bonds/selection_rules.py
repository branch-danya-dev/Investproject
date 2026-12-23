"""Private, explicitly saved criteria. Never store positions, quotes, fees from the profile or results."""
from decimal import Decimal
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.corporate import CorporateLimits, MONEY
from app.bonds.payments import MOSCOW, day
from app.market.models import Instrument
from app.market.sync import now
from app.portfolio.auth import require_auth
from app.portfolio.fees import current_profile
from app.portfolio.models import SelectionLibrary

VERSION = r"^[a-f0-9]{32}$"
LABEL = r"^[^\x00-\x1f\x7f]+$"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Conditions(StrictModel):
    budget: str = Field(pattern=MONEY)
    maturity_by: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    min_annual_pct: str = Field(pattern=r"^-?[0-9]{1,3}(\.[0-9]{1,8})?$")
    goal: Literal["yield", "maturity"]
    fee_pct: str | None = Field(default=None, pattern=r"^[0-9]{1,3}(\.[0-9]{1,8})?$")
    corporate: CorporateLimits | None = None

    def valid_on(self, today):
        horizon = day(self.maturity_by)
        return bool(horizon and horizon > today and Decimal(self.budget) > 0 and
                    Decimal(self.min_annual_pct) >= -100 and
                    (self.fee_pct is None or Decimal(self.fee_pct) <= 100))


class NamedRule(StrictModel):
    name: str = Field(min_length=1, max_length=60, pattern=LABEL)
    criteria: Conditions

    @model_validator(mode="after")
    def check_name(self):
        if not self.name or self.name.strip() != self.name:
            raise ValueError("invalid_name")
        return self


class Comparison(StrictModel):
    scenarios: list[NamedRule] = Field(min_length=1, max_length=4)
    page: int = Field(default=0, ge=0, le=3000)
    account_revision: str | None = Field(default=None, pattern=VERSION)

    @model_validator(mode="after")
    def comparable(self):
        if (len({s.name.casefold() for s in self.scenarios}) != len(self.scenarios)
                or len({bool(s.criteria.corporate) for s in self.scenarios}) != 1):
            raise ValueError("incompatible_scenarios")
        return self


class RuleChange(StrictModel):
    account_revision: str = Field(pattern=VERSION)
    revision: str | None = Field(pattern=VERSION)
    action: Literal["save", "delete"]
    name: str = Field(min_length=1, max_length=60, pattern=LABEL)
    criteria: Conditions | None = None

    @model_validator(mode="after")
    def check_action(self):
        if self.name.strip() != self.name or (self.action == "save") != (self.criteria is not None):
            raise ValueError("invalid_change")
        return self


def library(session, settings, change=None):
    # The control and profile locks also serialize the first insert and account changes.
    account = current_profile(session, settings, lock=True)
    if not account or (change and account.revision != change.account_revision):
        return dict(error="account_changed")
    row = session.get(SelectionLibrary, account.account_tag)
    revision = row.revision if row else None
    rules = list(row.rules) if row else []
    if change:
        if change.revision != revision:
            return dict(error="rules_changed")
        previous = next((i for i, rule in enumerate(rules)
                         if rule["name"].casefold() == change.name.casefold()), None)
        if change.action == "delete":
            if previous is None:
                return dict(error="rules_changed")
            rules.pop(previous)
        else:
            if not change.criteria.valid_on(now().astimezone(MOSCOW).date()):
                return dict(error="invalid_limits")
            item = NamedRule(name=change.name, criteria=change.criteria).model_dump(mode="json")
            if previous is not None:
                rules[previous] = item
            elif len(rules) < 20:
                rules.append(item)
            else:
                return dict(error="rules_full")
        if not rules:
            session.delete(row)
            revision = None
        else:
            if row is None:
                row = SelectionLibrary(account_tag=account.account_tag)
                session.add(row)
            row.revision = revision = uuid4().hex
            row.rules = rules
    return dict(account_revision=account.revision, revision=revision, rules=rules)


def rules_router(market):
    router = APIRouter(prefix="/api/portfolio/bond-selection")

    @router.get("/rules")
    def read(request: Request):
        require_auth(market.engine, request, market.settings.portfolio_access)
        with Session(market.engine) as s, s.begin():
            return library(s, market.settings)

    @router.post("/rules")
    def change(request: Request, data: RuleChange):
        require_auth(market.engine, request, market.settings.portfolio_access, write=True)
        with Session(market.engine) as s, s.begin():
            return library(s, market.settings, data)

    @router.get("/issuers")
    def issuers(request: Request):
        require_auth(market.engine, request, market.settings.portfolio_access)
        with Session(market.engine) as s:
            rows = s.execute(select(Instrument.issuer_inn, Instrument.issuer_name).where(
                Instrument.board == "TQCB", Instrument.issuer_inn.is_not(None),
                Instrument.issuer_name.is_not(None)).distinct().order_by(Instrument.issuer_name))
            return [dict(inn=inn, name=name) for inn, name in rows if re.fullmatch(r"[0-9]{10}", inn)]

    return router
