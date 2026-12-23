"""Independent read-only broker checks after the owner's explicit local decision."""
from datetime import datetime
from decimal import Decimal, localcontext

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.books import read_book, recent
from app.bonds.math import EstimateError
from app.integrations.bcs.client import BrokerError
from app.market.models import AskSnapshot
from app.market.sync import aware, now
from app.portfolio.fees import account_tag, current_profile
from app.portfolio.models import Cash, OrderConfirmation, OrderReview, Position, TradeAccess
from app.portfolio.order_reviews import terms_of, verify_plan
from app.portfolio.performance import Incomplete
from app.portfolio.review_worker import check_purchase
from app.portfolio.simulation import encode
from app.portfolio.sync import cash, positions
from app.portfolio.trade_auth import live
from app.portfolio.trade_confirmation import other_commitments
from app.portfolio.view import empty_limit


def check_limits(session, limits, row, at, result):
    if limits.get("futureHolding") or limits.get("futuresLimits"):
        raise EstimateError("limits_changed")
    balances = [b for b in cash(limits["moneyLimits"]) if not empty_limit(b)]
    stored = [b for b in session.scalars(select(Cash)) if not empty_limit(b)]
    if not balances:
        raise EstimateError("insufficient_funds")
    if len(balances) != 1 or len(stored) != 1:
        raise EstimateError("limits_changed")
    balance, current = balances[0], stored[0]
    if (balance.currency not in ("SUR", "RUB") or balance.amount is None or balance.locked is None
            or not 0 <= balance.locked <= balance.amount or
            (balance.currency, balance.exchange, balance.settlement) !=
            (current.currency, current.exchange, current.settlement)):
        raise EstimateError("limits_changed")
    committed = other_commitments(session, row, at, include_pending=False)
    maximum = Decimal(row.snapshot["item"]["total"])
    budget = Decimal(row.snapshot["amount"]["budget"])
    free = balance.amount - balance.locked
    if free < maximum + committed:
        raise EstimateError("insufficient_funds")
    if (balance.amount, balance.locked) != (current.amount, current.locked):
        raise EstimateError("limits_changed")
    if budget < maximum + committed:
        raise EstimateError("shared_budget")

    def holdings(rows):
        return {(p.ticker, p.board, p.exchange, p.settlement, p.instrument_type): (
            p.quantity, p.locked_buy, p.locked_sell, p.locked_buy_value, p.locked_sell_value)
            for p in rows if not empty_limit(p)}

    if holdings(positions(limits["depoLimit"])) != holdings(session.scalars(select(Position))):
        raise EstimateError("limits_changed")
    result.update(available=min(budget, free) - committed, committed=committed)


def compare_book(previous, observed):
    def levels(data):
        return [(Decimal(level["price_pct"]), level["lots"]) for level in data["levels"]]

    if datetime.fromisoformat(observed["book_at"]) < datetime.fromisoformat(previous["book_at"]):
        raise EstimateError("stale_book")
    if (levels(previous) != levels(observed) or any(
            Decimal(previous[key]) != observed[key] for key in ("ask_pct", "total", "fee", "annual_pct"))):
        raise EstimateError("price_changed")


def valid_request(session, settings, profile, access, row, decision, at):
    if not profile or profile.account_tag != row.account_tag or profile.revision != row.snapshot["account"]:
        return "account_changed"
    if aware(row.expires_at) <= at:
        return "expired"
    if (not live(session, settings, access, profile.revision, at) or
            access.generation != decision.generation):
        return "approval_expired"
    if (row.dismissed_at or not row.checked_at or row.result.get("reason") or
            terms_of(row) != decision.terms):
        return "review_changed"
    return None


def observe(broker, tag, item):
    if account_tag(broker.portfolio()) != tag:
        raise EstimateError("account_changed")
    limits = broker.limits()
    book = AskSnapshot(secid=item["secid"], board=item["board"])
    read_book(broker, book)
    return limits, book


def verify_observation(session, settings, profile, row, limits, book, data, at):
    rule = verify_plan(session, settings, profile, row.snapshot, at)
    check_limits(session, limits, row, at, data)
    check_purchase(session, settings, row.snapshot, rule, book, data, at)
    compare_book(row.result, data)


def process_confirmation(engine, settings, broker):
    # A worker may restart or lose its session mid-read. Never carry a lock over a network call.
    with Session(engine) as session:
        pair = session.execute(select(OrderReview, OrderConfirmation).join(OrderConfirmation)
                               .where(OrderConfirmation.finished_at.is_(None))
                               .order_by(OrderConfirmation.requested_at).limit(1)).first()
        if not pair:
            return None
        row, decision = pair
        key, tag, item = row.id, row.account_tag, row.snapshot["item"]
        error = valid_request(session, settings, current_profile(session, settings),
                              session.get(TradeAccess, tag), row, decision, now())
    started = now()
    data = {}
    if not error:
        try:
            limits, book = observe(broker, tag, item)
        except BrokerError:
            error = "confirmation_unavailable"
        except EstimateError as exc:
            error = str(exc)
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
            error = "invalid_book"

    with Session(engine) as session, session.begin(), localcontext() as ctx:
        ctx.prec = 100
        profile = current_profile(session, settings, lock=True)
        access = session.get(TradeAccess, tag, with_for_update=True)
        row = session.get(OrderReview, key, with_for_update=True)
        decision = session.get(OrderConfirmation, key, with_for_update=True)
        if not row or not decision or decision.finished_at:
            return True
        at = now()
        error = valid_request(session, settings, profile, access, row, decision, at) or error
        if not error:
            try:
                verify_observation(session, settings, profile, row, limits, book, data, at)
            except EstimateError as exc:
                error = str(exc)
            except (BrokerError, Incomplete, ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
                error = "limits_changed"
        end = now()
        error = valid_request(session, settings, profile, access, row, decision, end) or error
        if not error and (not recent(book.source_time, end) or end < started or not recent(started, end)):
            error = "stale_book"
        decision.finished_at = end
        decision.result = encode(dict(**data, confirmed=not error, reason=error))
    return error != "confirmation_unavailable"
