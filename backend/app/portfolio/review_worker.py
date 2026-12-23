"""One paced, read-only BCS observation per requested purchase review."""
from datetime import datetime
from decimal import Decimal, localcontext

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds import corporate
from app.bonds.books import ask_levels, read_book, recent
from app.bonds.math import EstimateError, Terms, estimate
from app.bonds.payments import schedule
from app.bonds.returns import maturity_return
from app.bonds.selection import FIXED, active_positions, load_quote
from app.integrations.bcs.client import BrokerError
from app.market.models import AskSnapshot, Instrument
from app.market.sync import aware, now
from app.portfolio.fees import current_profile
from app.portfolio.models import OrderReview
from app.portfolio.order_reviews import verify_plan
from app.portfolio.performance import Incomplete
from app.portfolio.simulation import encode


def check_exposure(session, settings, issuer, limits, total):
    exposure = corporate.exposures(session, settings)
    if not exposure or not issuer or issuer in limits.excluded_inns:
        raise EstimateError("issuer_unknown")
    held = exposure[0].get(issuer, Decimal(0))
    if held is None or held + total > Decimal(limits.issuer_cap):
        raise EstimateError("issuer_limit")
    for group in corporate.group_exposures(issuer, limits.groups, *exposure):
        if group["exposure"] is None or group["exposure"] + total > group["cap"]:
            raise EstimateError("group_limit")


def check_purchase(session, settings, snapshot, rule, book, result, at):
    item = snapshot["item"]
    key = item["secid"], item["board"]
    result["book_at"] = book.source_time.isoformat()
    if book.source_time < datetime.fromisoformat(item["book_at"]) or not recent(book.source_time, at):
        raise EstimateError("stale_book")
    held = active_positions(session, settings, at)
    if held is None or item["isin"] in held or item["secid"] in held:
        raise EstimateError("positions" if held is None else "held")
    issue = session.get(Instrument, key, with_for_update=True)
    if (not issue or issue.isin != item["isin"] or issue.issuer_inn != snapshot["issuer"]
            or issue.registry_maturity != snapshot["maturity"] or issue.bond_type != FIXED):
        raise EstimateError("terms_changed")
    inputs, _ = load_quote(session, settings, issue, at, observed_book=book)
    terms = inputs.terms
    if (terms != Terms(Decimal(item["face"]), Decimal(item["accrued"]), 1, Decimal(item["tick"]))
            or inputs.settlement.isoformat() != item["settlement"]):
        raise EstimateError("terms_changed")

    fee, limit, cap = Decimal(snapshot["fee_pct"]), Decimal(item["ask_pct"]), Decimal(item["total"])
    maximum = estimate(terms, lots=item["lots"], price_pct=limit, fee_pct=fee, budget=None)["selected"]
    if maximum["total"] != cap or maximum["fee"] != Decimal(snapshot["amount"]["fee"]):
        raise EstimateError("terms_changed")
    asks = ask_levels(book)
    # Validate all levels including those outside the limit. Never silently resize the draft.
    quote = estimate(terms, lots=item["lots"], asks=asks, fee_pct=fee, budget=None)["selected"]
    result.update(ask_pct=min(a.percent for a in asks), visible=sum(a.lots for a in asks if a.percent <= limit))
    if result["ask_pct"] > limit:
        raise EstimateError("above_limit")
    if result["visible"] < item["lots"] or not quote:
        raise EstimateError("insufficient_depth")
    if quote["total"] > cap:
        raise EstimateError("line_budget")
    if rule.corporate:
        check_exposure(session, settings, issue.issuer_inn, rule.corporate, cap)
        reason = corporate.liquidity(book, quote, terms.tick, rule.corporate, {})
        if reason:
            raise EstimateError(reason)
    flows = schedule(session, settings, key, maximum["units"], inputs.settlement, inputs.at)
    rate = maturity_return(maximum, flows, inputs.settlement, terms.face,
                           inputs.snapshot.maturity_date, inputs.snapshot.next_coupon)
    if rate["annual_pct"] is None or rate["annual_pct"] < Decimal(rule.min_annual_pct):
        raise EstimateError(rate["reason"] or "below_minimum")
    result.update(total=quote["total"], fee=quote["fee"], annual_pct=rate["annual_pct"], levels=quote["levels"])


def process_review(engine, settings, broker):
    # No account locks during network I/O. A concurrent dismissal wins over a late observation.
    with Session(engine) as session:
        row = session.scalar(select(OrderReview).where(OrderReview.checked_at.is_(None),
                             OrderReview.dismissed_at.is_(None), OrderReview.expires_at > now())
                             .order_by(OrderReview.created_at).limit(1))
        if not row:
            return None
        identity = row.id
        account = current_profile(session, settings)
        same = bool(account and account.account_tag == row.account_tag and
                    account.revision == row.snapshot["account"])
        item = row.snapshot["item"]
    result = {}
    if same:
        book = AskSnapshot(secid=item["secid"], board=item["board"])
        try:
            read_book(broker, book)
        except BrokerError:
            result["reason"] = "book_unavailable"
        except EstimateError as exc:
            result["reason"] = str(exc)
        except (ValueError, KeyError, TypeError, ArithmeticError, OverflowError):
            result["reason"] = "invalid_book"
    else:
        result["reason"] = "account_changed"

    with Session(engine) as session, session.begin(), localcontext() as ctx:
        ctx.prec = 100
        account = current_profile(session, settings, lock=True)
        row = session.get(OrderReview, identity, with_for_update=True)
        if not row or row.checked_at or row.dismissed_at:
            return True
        at = now()
        if not account or account.account_tag != row.account_tag or account.revision != row.snapshot["account"]:
            result = dict(reason="account_changed")
        elif not result and at < aware(row.expires_at):
            try:
                rule = verify_plan(session, settings, account, row.snapshot, at)
                check_purchase(session, settings, row.snapshot, rule, book, result, at)
            except EstimateError as exc:
                result["reason"] = str(exc)
            except Incomplete:
                result["reason"] = "plan_changed"
            except (ValueError, KeyError, TypeError, ArithmeticError, OverflowError):
                result["reason"] = "invalid_book"
        row.checked_at = now()
        if row.checked_at >= aware(row.expires_at):
            result = dict(reason="expired")
        row.result = encode(result)
    return result.get("reason") != "book_unavailable"
