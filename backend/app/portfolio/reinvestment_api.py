"""Private, account-bound planning. Every proposal replaces the previous preview."""
from datetime import timezone
from decimal import Decimal, DecimalException, localcontext
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator
from sqlalchemy.orm import Session

from app.bonds.payments import MOSCOW
from app.bonds.reinvestment import propose
from app.bonds.selection_rules import Conditions, StrictModel, VERSION
from app.market.sync import now
from app.portfolio.auth import require_auth
from app.portfolio.fees import current_profile
from app.portfolio.models import ReinvestmentPolicy, SelectionLibrary
from app.portfolio.performance import Incomplete
from app.portfolio.reinvestment import Strategy, budget, ledger_snapshot
from app.portfolio.simulation import remember_plan
from app.portfolio.order_reviews import offer_reviews
from app.portfolio.sync import digest


class PlanningRequest(StrictModel):
    action: Literal["preview", "save", "pause", "plan"]
    account_revision: str = Field(pattern=VERSION)
    revision: str | None = Field(pattern=VERSION)
    library_revision: str | None = Field(default=None, pattern=VERSION)
    strategy: Strategy | None = None
    page: int = Field(default=0, ge=0, le=3000)
    restart: bool = False

    @model_validator(mode="after")
    def check_request(self):
        if (self.action in ("preview", "save")) != (self.strategy is not None):
            raise ValueError("invalid_strategy")
        if (self.page or self.restart) and self.action not in ("preview", "plan"):
            raise ValueError("invalid_page")
        return self


def process(session, market, request=None):
    account = current_profile(session, market.settings, lock=True)
    if not account or (request and request.account_revision != account.revision):
        return dict(error="account_changed")
    tag = account.account_tag
    stored = session.get(ReinvestmentPolicy, tag)
    library = session.get(SelectionLibrary, tag)
    rules = {r["name"]: r["criteria"] for r in library.rules} if library else {}
    revision = stored.revision if stored else None
    library_revision = library.revision if library else None
    if request and request.revision != revision:
        return dict(error="strategy_changed")
    action = request.action if request else "read"
    if action == "pause":
        if not stored or not stored.enabled:
            return dict(error="strategy_changed")
        stored.enabled, stored.revision = False, uuid4().hex
        return dict(paused=True)

    result = dict(account_revision=account.revision, revision=revision, enabled=bool(stored and stored.enabled),
                  library_revision=library_revision, rules=list(rules), settings=stored.settings if stored else None)
    if action == "plan" and not result["enabled"]:
        return dict(error="strategy_changed")
    if action == "read" and not result["enabled"]:
        return result

    at = now()
    try:
        strategy = request.strategy if action in ("preview", "save") else Strategy(**stored.settings)
        rule = None
        signature = None
        if strategy.rule:
            raw = rules.get(strategy.rule)
            if raw is None:
                raise Incomplete("rules_changed")
            signature = digest(strategy.rule, raw)
            if action in ("preview", "save"):
                if request.library_revision != library_revision:
                    raise Incomplete("rules_changed")
            elif stored.rule_digest != signature:
                raise Incomplete("rules_changed")
            rule = Conditions(**raw)
            if not rule.valid_on(at.astimezone(MOSCOW).date()):
                raise Incomplete("invalid_limits")

        with localcontext() as ctx:
            ctx.prec = 64
            snapshot = ledger_snapshot(session, market.settings, tag, at)
            summary = budget(snapshot, strategy, at, stored)
        if action == "save":
            if stored is None:
                stored = ReinvestmentPolicy(account_tag=tag)
                session.add(stored)
            if not stored.enabled:
                stored.started_at = snapshot.end.astimezone(timezone.utc)
                stored.baseline = snapshot.fingerprint(snapshot.end)
            stored.settings = strategy.model_dump(mode="json")
            stored.rule_digest = signature
            stored.enabled, stored.revision = True, uuid4().hex
            return dict(saved=True, revision=stored.revision)
        result["summary"] = summary
        if action in ("preview", "plan"):
            result["plan"] = (propose(session, market, rule, strategy, summary, account.revision,
                                      request.page, request.restart)
                              if rule else dict(reason="no_rule"))
            if result["plan"].get("items"):
                ticket = remember_plan(session, market, account, result, strategy)
                if action == "plan":
                    offer_reviews(session, market, ticket, result["plan"])
        return result
    except Incomplete as exc:
        return dict(**result, reason=str(exc))
    except (DecimalException, ValueError, OverflowError):
        return dict(**result, reason="invalid_data")


def reinvestment_router(market):
    router = APIRouter(prefix="/api/portfolio")

    def handle(request, command=None):
        require_auth(market.engine, request, market.settings.portfolio_access, write=command is not None)
        with Session(market.engine) as session, session.begin():
            result = process(session, market, command)
        result["execution_ready"] = False
        return JSONResponse(jsonable_encoder(result, custom_encoder={Decimal: lambda v: format(v, "f")}),
                            status_code=202 if result.get("plan", {}).get("pending") else 200)

    @router.get("/reinvestment")
    def status(request: Request):
        return handle(request)

    @router.post("/reinvestment")
    def change(request: Request, command: PlanningRequest):
        return handle(request, command)

    return router
