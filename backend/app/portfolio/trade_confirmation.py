"""An explicit click records one time-limited, local request. There is no broker write path."""
from decimal import Decimal, localcontext

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.math import EstimateError
from app.bonds.selection_rules import StrictModel, VERSION
from app.market.sync import aware, now
from app.portfolio.auth import require_auth
from app.portfolio.fees import current_profile
from app.portfolio.models import BrokerOrder, OrderConfirmation, OrderReview, TradeAccess
from app.portfolio.order_reviews import terms_of, verify_plan
from app.portfolio.performance import Incomplete
from app.portfolio.trade_auth import PATH, authorized

KEY = r"^[a-f0-9]{64}$"


class Confirm(StrictModel):
    account_revision: str = Field(pattern=VERSION)
    generation: str = Field(pattern=VERSION)
    review_id: str = Field(pattern=KEY)
    terms: str = Field(pattern=KEY)
    confirm: bool


def other_commitments(session, row, at, *, include_pending):
    # Local, conservative ceiling until each original quote expires. No ledger mutation.
    pairs = session.execute(select(OrderReview, OrderConfirmation).join(OrderConfirmation).where(
        OrderReview.account_tag == row.account_tag, OrderReview.id != row.id, OrderReview.expires_at > at))
    amount = Decimal(0)
    for other, decision in pairs:
        if decision.result.get("confirmed") or (include_pending and not decision.finished_at):
            amount += Decimal(other.snapshot["item"]["total"])
    return amount


def validate_confirmation(session, settings, request, command):
    account = current_profile(session, settings, lock=True)
    if not account or account.revision != command.account_revision:
        return "account_changed"
    access = session.get(TradeAccess, account.account_tag, with_for_update=True)
    if not authorized(session, settings, access, account.revision, now(), request) or (
            access.generation != command.generation):
        raise HTTPException(403, "approval_required")
    if not command.confirm:
        return "explicit_confirmation"
    row = session.get(OrderReview, command.review_id, with_for_update=True)
    if not row or row.account_tag != account.account_tag:
        return "plan_expired"
    if (row.dismissed_at or not row.checked_at or row.result.get("reason") or
            not row.result.get("levels") or terms_of(row) != command.terms):
        return "review_changed"
    if session.get(OrderConfirmation, row.id) or session.get(BrokerOrder, row.id):
        return "decision_recorded"
    at = now()
    if aware(row.expires_at) <= at:
        return "plan_expired"
    try:
        verify_plan(session, settings, account, row.snapshot, at)
        committed = other_commitments(session, row, at, include_pending=True)
        if Decimal(row.snapshot["item"]["total"]) + committed > Decimal(row.snapshot["amount"]["budget"]):
            return "shared_budget"
    except EstimateError as exc:
        return str(exc)
    except (ValueError, Incomplete, ArithmeticError):
        return "plan_changed"
    at = now()
    if at >= min(aware(row.expires_at), aware(access.expires_at)):
        return "approval_expired"
    return None


def request_confirmation(session, settings, request, command):
    error = validate_confirmation(session, settings, request, command)
    if error:
        return error
    session.add(OrderConfirmation(review_id=command.review_id, generation=command.generation,
                                  terms=command.terms, requested_at=now(), result={}))
    return None


def confirmation_router(engine, settings):
    router = APIRouter(prefix=PATH)

    @router.post("/confirm")
    def confirm(request: Request, command: Confirm):
        require_auth(engine, request, settings.portfolio_access, write=True)
        with Session(engine) as session, session.begin(), localcontext() as ctx:
            ctx.prec = 100
            error = request_confirmation(session, settings, request, command)
        if error:
            return dict(error=error, execution_ready=False)
        return dict(pending=True, execution_ready=False)

    return router
