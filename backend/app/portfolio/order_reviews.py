"""Local review tickets for a single line of an enabled, saved M9 plan only."""
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.math import EstimateError
from app.bonds.payments import MOSCOW
from app.bonds.selection_rules import Conditions, StrictModel, VERSION
from app.market.models import Instrument
from app.market.sync import aware, now
from app.portfolio.auth import require_auth
from app.portfolio.fees import current_profile, purchase_fee
from app.portfolio.models import BrokerOrder, OrderConfirmation, OrderReview, ReinvestmentPolicy, SelectionLibrary
from app.portfolio.performance import Incomplete
from app.portfolio.reinvestment import Strategy, budget, ledger_snapshot
from app.portfolio.simulation import encode
from app.portfolio.sync import digest


class ReviewCommand(StrictModel):
    action: Literal["prepare", "dismiss"]
    account_revision: str = Field(pattern=VERSION)
    review_id: str = Field(pattern=r"^[a-f0-9]{64}$")


def offer_reviews(session, market, ticket, plan):
    # This cache is separate from preview and simulation IDs. No unrequested drafts in the DB.
    cache = market.review_lines
    at = now()
    for key in [key for key, entry in cache.items() if entry["expiry"] <= at]:
        del cache[key]
    tag, account, policy, library = ticket["owner"]
    for row, item in zip(plan["items"], ticket["plan"]["items"], strict=True):
        issue = session.get(Instrument, (item["secid"], item["board"]))
        key = digest("order-review-v1", plan["simulation_id"], ticket["summary"], item)
        if key not in cache and len(cache) >= 768:
            del cache[next(iter(cache))]
        snapshot = dict(account=account, policy=policy, library=library, summary=ticket["summary"],
                        rule=ticket["plan"]["rule"], fee_pct=ticket["plan"]["fee_pct"],
                        item=item, issuer=issue.issuer_inn, maturity=row["maturity"],
                        amount=encode(dict(fee=row["fee"], accrued=row["accrued"], budget=plan["budget"])))
        cache[key] = dict(tag=tag, expiry=ticket["expiry"], snapshot=snapshot)
        row["review_id"] = key


def verify_plan(session, settings, profile, snapshot, at):
    tag = profile.account_tag
    policy = session.get(ReinvestmentPolicy, tag)
    library = session.get(SelectionLibrary, tag)
    if (profile.revision != snapshot["account"] or not policy or not policy.enabled or
            policy.revision != snapshot["policy"] or not library or library.revision != snapshot["library"]):
        raise EstimateError("plan_changed")
    strategy = Strategy(**policy.settings)
    raw = next((r["criteria"] for r in library.rules if r["name"] == strategy.rule), None)
    if (not raw or strategy.rule != snapshot["rule"] or policy.rule_digest != digest(strategy.rule, raw)):
        raise EstimateError("rules_changed")
    rule = Conditions(**raw)
    item = snapshot["item"]
    today = at.astimezone(MOSCOW).date()
    if not rule.valid_on(today) or datetime.fromisoformat(item["book_at"]).astimezone(MOSCOW).date() != today:
        raise EstimateError("plan_expired")
    rate = (Decimal(rule.fee_pct) if rule.fee_pct is not None
            else purchase_fee(session, settings, item["board"])[0])
    if rate is None or rate != Decimal(snapshot["fee_pct"]):
        raise EstimateError("unknown_fee")
    with localcontext() as ctx:
        ctx.prec = 64
        ledger = ledger_snapshot(session, settings, tag, at)
        summary = budget(ledger, strategy, at, policy)
        ceiling = min(Decimal(strategy.purchase_limit), Decimal(rule.budget), summary["available"])
        if digest(summary) != snapshot["summary"] or not 0 < Decimal(item["total"]) <= ceiling:
            raise EstimateError("plan_changed")
    return rule


def change(session, market, account, command, at):
    key = command.review_id
    row = session.get(OrderReview, key, with_for_update=True)
    if row:
        if row.account_tag != account.account_tag:
            return "plan_expired"
        if command.action == "dismiss" and row.dismissed_at is None:
            if session.get(OrderConfirmation, key) or session.get(BrokerOrder, key):
                return "decision_recorded"
            row.dismissed_at = at
        return None  # A retry cannot reopen a closed check or extend its lifetime.
    entry = market.review_lines.get(key)
    if (command.action != "prepare" or not entry or entry["tag"] != account.account_tag or
            entry["expiry"] <= at):
        return "plan_expired"
    try:
        verify_plan(session, market.settings, account, entry["snapshot"], at)
    except EstimateError as exc:
        return str(exc)
    except (Incomplete, ValueError, ArithmeticError):
        return "plan_changed"
    if entry["expiry"] <= now():
        return "plan_expired"
    session.add(OrderReview(id=key, account_tag=account.account_tag, created_at=at,
                            expires_at=entry["expiry"], snapshot=entry["snapshot"], result={}))
    return None


def terms_of(row):
    # Bind the click to one immutable account, purchase, limit, observed quote and deadline.
    return digest("approval-v1", row.account_tag, row.id, row.snapshot, row.result,
                  aware(row.checked_at).isoformat(), aware(row.expires_at).isoformat())


def decision_record(decision, deadline, at):
    if not decision:
        return None
    if decision.finished_at:
        status = "confirmed" if decision.result.get("confirmed") else "blocked"
    else:
        status = "expired" if deadline <= at else "pending"
    return dict(status=status, requested_at=aware(decision.requested_at),
                finished_at=aware(decision.finished_at), result=decision.result)


def view(row, at, decision=None, real=False):
    snap = row.snapshot
    if row.dismissed_at:
        status = "dismissed"
    elif row.result.get("reason"):
        status = "blocked"
    elif aware(row.expires_at) <= at:
        status = "expired"
    else:
        status = "checked" if row.checked_at else "pending"
    return dict(id=row.id, status=status, created_at=aware(row.created_at), expires_at=aware(row.expires_at),
                checked_at=aware(row.checked_at) if row.checked_at else None,
                dismissed_at=aware(row.dismissed_at) if row.dismissed_at else None,
                rule=snap["rule"], fee_pct=snap["fee_pct"], item=snap["item"], amount=snap["amount"],
                result=row.result, confirmation=decision_record(decision, aware(row.expires_at), at),
                real_order=real,
                terms=terms_of(row) if status == "checked" and not real and not decision and row.result.get("levels") else None)


def review_router(market):
    router = APIRouter(prefix="/api/portfolio")

    def handle(request, command=None):
        require_auth(market.engine, request, market.settings.portfolio_access, write=command is not None)
        with Session(market.engine) as session, session.begin():
            account = current_profile(session, market.settings, lock=command is not None)
            if not account or (command and command.account_revision != account.revision):
                return {"error": "account_changed", "execution_ready": False}
            error = change(session, market, account, command, now()) if command else None
            if error:
                return {"error": error, "execution_ready": False}
            rows = session.execute(select(OrderReview, OrderConfirmation, BrokerOrder.review_id)
                                   .outerjoin(OrderConfirmation).outerjoin(BrokerOrder, BrokerOrder.review_id == OrderReview.id)
                                   .where(OrderReview.account_tag == account.account_tag)
                                   .order_by(OrderReview.created_at.desc(), OrderReview.id.desc()).limit(20)).all()
            at = now()
            result = dict(account_revision=account.revision, execution_ready=False,
                          reviews=[view(row, at, decision, real is not None) for row, decision, real in rows])
        return JSONResponse(encode(result))

    @router.get("/order-reviews")
    def journal(request: Request):
        return handle(request)

    @router.post("/order-reviews")
    def update(request: Request, command: ReviewCommand):
        return handle(request, command)

    return router
