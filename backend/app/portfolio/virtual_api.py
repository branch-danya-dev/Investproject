"""Private, independent strategy comparisons funded only with virtual RUB."""
from decimal import Decimal, localcontext
from typing import Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.corporate import MONEY
from app.bonds.payments import MOSCOW
from app.bonds.selection_rules import Conditions, StrictModel, LABEL, VERSION
from app.market.sync import aware, now
from app.portfolio.auth import require_auth
from app.portfolio.fees import current_profile, purchase_fee
from app.portfolio.models import VirtualPortfolio, SelectionLibrary
from app.portfolio.reinvestment import PERCENT
from app.portfolio.simulation import encode, view
from app.portfolio.sync import digest
from app.portfolio.virtual_engine import history
from app.portfolio.virtual_ledger import ledger, mark, coupon_gaps

IDENTITY = r"^[a-f0-9]{64}$"


class Variant(StrictModel):
    rule: str = Field(min_length=1, max_length=60, pattern=LABEL)
    reinvest_pct: str = Field(pattern=PERCENT)
    target: str = Field(default="0", pattern=MONEY)


class Start(StrictModel):
    action: Literal["start"]
    account_revision: str = Field(pattern=VERSION)
    library_revision: str = Field(pattern=VERSION)
    request_id: str = Field(pattern=VERSION)
    capital: str = Field(pattern=MONEY)
    limit: str = Field(pattern=MONEY)
    variants: list[Variant] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def check(self):
        keys = {(v.rule, Decimal(v.reinvest_pct), Decimal(v.target)) for v in self.variants}
        if (min(Decimal(self.capital), Decimal(self.limit)) <= 0 or len(keys) != len(self.variants)
                or any(Decimal(v.reinvest_pct) > 100 for v in self.variants)):
            raise ValueError("invalid_config")
        return self


class Control(StrictModel):
    action: Literal["pause", "resume", "check"]
    account_revision: str = Field(pattern=VERSION)
    experiment: str = Field(pattern=IDENTITY)


def create(session, market, account, command, experiment, library, at):
    if not library or library.revision != command.library_revision:
        return "rules_changed"
    rules = {r["name"]: r["criteria"] for r in library.rules}
    rows = []
    for index, variant in enumerate(command.variants):
        if variant.rule not in rules:
            return "rules_changed"
        rule = Conditions(**rules[variant.rule])
        if not rule.valid_on(at.astimezone(MOSCOW).date()):
            return "invalid_limits"
        if rule.fee_pct is None:
            rate, _ = purchase_fee(session, market.settings, "TQCB" if rule.corporate else "TQOB")
            if rate is None:
                return "unknown_fee"
            rule = rule.model_copy(update={"fee_pct": format(rate, "f")})
        config = dict(**variant.model_dump(), criteria=rule.model_dump(mode="json"),
                      capital=command.capital, limit=command.limit)
        rows.append(VirtualPortfolio(id=digest(experiment, index), account_tag=account.account_tag,
                    experiment=experiment, ordinal=index, config=config, started_at=at, next_check=at,
                    enabled=True, status=dict(reason="queued")))
    session.add_all(rows)
    return None


def summary(session, market, row, at, quotes):
    runs = history(session, row)
    state = ledger(row.config, runs, at)
    mark(session, market.settings, state, at, quotes)
    for position in state["positions"]:
        if position["value"] is None and market.settings.market_auto_sync:
            market.request_card(position["secid"], position["board"])
    cycles = []
    for run in reversed(runs[-20:]):
        item = view(run, at)
        reasons = sorted({i["result"]["reason"] for i in item["items"] if i["result"].get("reason")})
        cycles.append(dict(started_at=item["started_at"], status=item["status"], spent=item["spent"],
                           planned=item["planned"], filled=item["filled"], reasons=reasons))
    target = Decimal(row.config["target"])
    gaps = coupon_gaps(state, target, at)
    return dict(**state, ordinal=row.ordinal, config=row.config, next_check=aware(row.next_check),
                status=row.status, cycles=cycles, cycle_count=len(runs),
                covered=12 - len(gaps) if target else None, gap=sum(gaps.values(), Decimal(0)) if target else None)


def process(session, market, command=None, selected=None):
    account = current_profile(session, market.settings, lock=True)
    if not account or (command and command.account_revision != account.revision):
        return dict(error="account_changed")
    at = now()
    library = session.get(SelectionLibrary, account.account_tag)
    rows = session.scalars(select(VirtualPortfolio).where(VirtualPortfolio.account_tag == account.account_tag)
                           .order_by(VirtualPortfolio.started_at.desc(), VirtualPortfolio.ordinal)).all()
    groups = {}
    for row in rows:
        groups.setdefault(row.experiment, []).append(row)
    active = next((key for key, group in groups.items() if group[0].enabled), None)

    if isinstance(command, Start):
        selected = digest("virtual-account-v1", account.account_tag, command.request_id)
        if selected not in groups:
            if active:
                return dict(error="already_active")
            error = create(session, market, account, command, selected, library, at)
            if error:
                return dict(error=error)
            session.flush()
            return process(session, market, selected=selected)
    elif command:
        selected = command.experiment
        if selected not in groups:
            return dict(error="unknown_experiment")
        if command.action == "resume" and active and active != selected:
            return dict(error="already_active")
        for row in groups[selected]:
            if command.action == "check" and not row.enabled:
                return dict(error="paused")
            if command.action == "check" and row.status["reason"] == "searching":
                continue
            row.enabled = command.action != "pause"
            row.next_check = at
            row.status = dict(reason="queued" if row.enabled else "paused")

    selected = selected or active or next(iter(groups), None)
    if selected and selected not in groups:
        return dict(error="unknown_experiment")
    index = [dict(id=key, started_at=aware(group[0].started_at), enabled=group[0].enabled,
                  rules=[r.config["rule"] for r in group]) for key, group in groups.items()]
    quotes = {}
    variants = [summary(session, market, row, at, quotes) for row in groups.get(selected, [])]
    complete = bool(variants) and all(v["value"] is not None and v["status"]["reason"] not in ("queued", "searching")
                                      for v in variants)
    for variant in variants:
        variant["delta"] = variant["value"] - variants[0]["value"] if complete else None
    return dict(account_revision=account.revision, library_revision=library.revision if library else None,
                rules=[r["name"] for r in library.rules] if library else [], experiments=index, selected=selected,
                as_of=at, automatic=market.settings.market_auto_sync, variants=variants, complete=complete)


def virtual_router(market):
    router = APIRouter(prefix="/api/portfolio")

    def handle(request, command=None, selected=None):
        require_auth(market.engine, request, market.settings.portfolio_access, write=command is not None)
        with Session(market.engine) as session, session.begin(), localcontext() as ctx:
            ctx.prec = 100
            result = process(session, market, command, selected)
        return JSONResponse(encode(dict(**result, execution_ready=False)))

    @router.get("/virtual")
    def get_virtual(request: Request, experiment: str | None = Query(None, pattern=IDENTITY)):
        return handle(request, selected=experiment)

    @router.post("/virtual")
    def change_virtual(request: Request, command: Start | Control):
        return handle(request, command=command)

    return router
