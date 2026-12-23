"""Private, read-only comparison of independent one-lot bond scenarios."""
from datetime import timedelta
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.api import Scenario, prepare_pricing
from app.bonds import corporate
from app.bonds.selection_rules import Comparison, Conditions, rules_router
from app.bonds.books import TTL, ask_levels, recent
from app.bonds.math import EstimateError, estimate
from app.bonds.payments import MOSCOW, RUB, day, schedule
from app.bonds.returns import maturity_return
from app.market.models import AskSnapshot, Instrument, ScheduleEvent, Snapshot, SyncState
from app.market.sync import aware, fresh, now, state_key
from app.portfolio.auth import require_auth
from app.portfolio.fees import current_profile, purchase_fee
from app.portfolio.models import Control, Dataset, Position

# Keep the independent M8 scenario comparison compact. M9 ranks a larger window.
GROUP = 3
BOARD = "TQOB"
FIXED = "Облигация с фиксированным (известным) купоном"


class Criteria(Conditions):
    page: int = Field(default=0, ge=0, le=3000)


def active_positions(session, settings, at):
    control = session.get(Control, 1, with_for_update={"read": True})
    stamp = session.get(Dataset, "positions")
    if (not control or control.state != "idle" or not stamp or not stamp.complete
            or stamp.result != "success" or not stamp.last_success or not timedelta(0) <=
            at - aware(stamp.last_success) <= timedelta(seconds=max(60, settings.portfolio_sync_seconds) + 60)):
        return None
    symbols = set()
    for pos in session.scalars(select(Position)):
        # No summing of T0 and T1. Any open, blocked or uncertain position excludes this issue.
        if pos.quantity == pos.locked_buy == pos.locked_sell == 0:
            continue
        symbols.add(pos.ticker)
        instrument = session.get(Instrument, (pos.ticker, pos.board))
        if instrument:
            symbols.add(instrument.isin)
    return symbols


def screen(session, today, horizon, held):
    rows = session.scalars(select(Instrument).where(Instrument.board == BOARD).order_by(
        Instrument.registry_maturity, Instrument.secid))
    eligible, excluded = [], []
    for issue in rows:
        if (issue.bond_type != FIXED or issue.registry_currency not in RUB or
                not issue.name.startswith("ОФЗ-ПД ")):
            continue
        due = day(issue.registry_maturity)
        if due and not today < due <= horizon:
            continue
        reason = None
        if not due:
            reason = "missing_maturity"
        elif issue.active is not True:
            reason = "inactive_instrument"
        elif issue.secid in held or issue.isin in held:
            reason = "held"
        if reason:
            excluded.append(dict(secid=issue.secid, name=issue.name, reason=reason))
        else:
            eligible.append(issue)
    return eligible, excluded


def load_quote(session, settings, issue, at, *, observed_book=None):
    key = issue.secid, issue.board
    snap = session.get(Snapshot, key)
    if not snap or snap.maturity_date != issue.registry_maturity:
        raise EstimateError("maturity_conflict")
    today = at.astimezone(MOSCOW).date()
    if snap.offer_date and (not day(snap.offer_date) or day(snap.offer_date) >= today):
        raise EstimateError("offer")
    # A blank OFFERDATE alone does not exclude a future event in bondization.
    for event in session.scalars(select(ScheduleEvent).where(
            ScheduleEvent.secid == issue.secid, ScheduleEvent.board == issue.board)):
        if event.raw.get("ISIN") not in (issue.isin, "", None):
            raise EstimateError("identity")
        if event.kind == "offer" and (not day(event.event_date) or day(event.event_date) >= today):
            raise EstimateError("offer")
    # Keep one failed symbol from restarting the entire queue while waiting on other books.
    book = session.get(AskSnapshot, key)
    if observed_book is None and book and book.error and recent(book.finished_at, at):
        raise EstimateError(book.error)
    inputs = prepare_pricing(session, settings, key, Scenario(source="bcs", lots=1), observed_book=observed_book)
    if inputs is None:
        return None
    payments = schedule(session, settings, key, inputs.terms.lot_size, inputs.settlement, inputs.at)
    return inputs, payments


def price_one(quote, criteria, fee, detail):
    inputs, payments = quote
    book, issue, snap = inputs.book, inputs.instrument, inputs.snapshot
    stamp = aware(book.source_time).isoformat()
    budget = Decimal(criteria.budget)
    ceilings = [(budget, "budget")]
    if detail:
        ceilings.append((detail["cap"] - detail["exposure"], "issuer"))
        ceilings.extend((g["cap"] - g["exposure"], "group") for g in detail["groups"])
    effective, binding = min(ceilings, key=lambda cap: cap[0])
    cost = estimate(inputs.terms, lots=1, fee_pct=fee, budget=effective, asks=ask_levels(book))
    lot = cost["selected"]
    if not lot:
        raise EstimateError("insufficient_depth")
    limit, maximum = cost["limited_by"], cost["maximum"]["lots"]
    if detail:
        detail["after_lot"] = detail["exposure"] + lot["total"]
        for group in detail["groups"]:
            group["after_lot"] = group["exposure"] + lot["total"]
        if detail["after_lot"] > detail["cap"]:
            raise EstimateError("issuer_limit")
        if any(group["after_lot"] > group["cap"] for group in detail["groups"]):
            raise EstimateError("group_limit")
        reason = corporate.liquidity(book, lot, inputs.terms.tick, criteria.corporate, detail)
        if reason:
            raise EstimateError(reason)
        if maximum >= detail["ask_size"]:
            limit, maximum = "best_ask", detail["ask_size"]
        elif limit == "budget":
            limit = binding
    if lot["remaining"] < 0:
        raise EstimateError("over_budget")
    result = maturity_return(lot, payments, inputs.settlement, inputs.terms.face, snap.maturity_date, snap.next_coupon)
    if result["annual_pct"] is None:
        raise EstimateError(result["reason"] or "incomplete_schedule")
    if result["annual_pct"] < Decimal(criteria.min_annual_pct):
        raise EstimateError("below_minimum")
    return dict(name=issue.name, secid=issue.secid, isin=issue.isin, board=issue.board,
                maturity=issue.registry_maturity, settlement=inputs.settlement.isoformat(),
                ask_pct=lot["levels"][0]["price_pct"], total=lot["total"], accrued=lot["accrued"],
                fee=lot["fee"], remaining=budget - lot["total"], annual_pct=result["annual_pct"],
                profit=result["profit"], book_at=stamp, max_lots=maximum,
                limited_by=limit, corporate=detail)


def rank(rows, goal):
    def priority(item):
        rate, maturity = -item["annual_pct"], item["maturity"]
        return ((rate, maturity) if goal == "yield" else (maturity, rate)) + (item["secid"],)
    return sorted(rows, key=priority)


def run_comparison(session, market, scenarios, page, account_revision=None, *, pricing=None, size=GROUP,
                   window=None, virtual_exposures=None):
    """Build a union before pagination, then read each book and payment schedule only once."""
    settings, at = market.settings, now()
    today = at.astimezone(MOSCOW).date()
    if not all(rule.valid_on(today) for rule in scenarios):
        return dict(error="invalid_limits")
    horizon = max(day(rule.maturity_by) for rule in scenarios)
    is_corporate = scenarios[0].corporate is not None
    board = corporate.BOARD if is_corporate else BOARD
    registry = session.get(SyncState, state_key("registry", board=board))
    if (not fresh(registry, settings.registry_ttl_seconds, at) or registry.result != "success"
            or registry.incomplete or aware(registry.last_success) > at):
        if settings.market_auto_sync and market.registry_pending():
            return dict(pending="registry", waiting=1, count=1)
        return dict(error="registry")
    # A virtual strategy can add to its own holdings. Actual BCS positions are unrelated.
    held = active_positions(session, settings, at) if virtual_exposures is None else set()
    if held is None:
        return dict(error="positions")
    if account_revision:
        account = current_profile(session, settings)
        if not account or account.revision != account_revision:
            return dict(error="account_changed")
    tariff = purchase_fee(session, settings, board) if any(s.fee_pct is None for s in scenarios) else None
    results = []
    for rule in scenarios:
        fee, source = tariff if rule.fee_pct is None else (Decimal(rule.fee_pct), "manual")
        if fee is None:
            return dict(error="unknown_fee")
        results.append(dict(matches=[], rejected=[], reserve=Decimal(rule.budget), fee_pct=fee, fee_source=source))

    skipped, turnover, outside = {}, {}, []
    if is_corporate:
        portfolio = corporate.exposures(session, settings) if virtual_exposures is None else virtual_exposures
        if portfolio is None:
            return dict(error="issuer_unknown")
        turnover, response = market.corporate.turnover(market, at)
        if response:
            return response
        eligible, skipped = corporate.universe(session, today, horizon, held, FIXED, scenarios, turnover)
    else:
        eligible, outside = screen(session, today, horizon, held)
    start = page * size
    if start and start >= len(eligible):
        return dict(error="page_changed")
    group = (window(eligible, results[0]["rejected"]) if window is not None
             else eligible[start:start + size])
    if is_corporate:
        entries, response = market.corporate.group_ratings(market, group, at)
        if response:
            return response

    candidates = {}
    for issue in group:
        checks = []
        for rule, result in zip(scenarios, results):
            reason = corporate.prefilter(issue, rule, turnover.get((issue.secid, issue.isin)))
            detail = None
            if is_corporate and not reason:
                detail, reason = corporate.qualify(issue, rule.corporate, entries[issue.isin, issue.issuer_inn],
                                                   turnover, portfolio)
            if reason:
                result["rejected"].append(dict(secid=issue.secid, name=issue.name, reason=reason, corporate=detail))
            else:
                checks.append((rule, result, detail))
        if checks:
            candidates[issue] = checks

    # Complete the slower MOEX refresh before starting the short-lived BCS snapshots.
    waiting = 0
    if settings.market_auto_sync:
        for issue in candidates:
            if market.request_card(issue.secid, board) or market.is_pending(issue.secid, board):
                waiting += 1
    if waiting:
        return dict(pending="market", waiting=waiting, count=len(candidates))

    quotes, deadlines = [], []
    for issue in group:
        checks = candidates.get(issue)
        item = dict(secid=issue.secid, name=issue.name, isin=issue.isin, board=board, book_at=None, ask_pct=None)
        quotes.append(item)
        if not checks:
            continue
        try:
            quote = load_quote(session, settings, issue, at)
        except EstimateError as exc:
            for _, result, detail in checks:
                result["rejected"].append(dict(secid=issue.secid, name=issue.name, reason=str(exc), corporate=detail))
            continue
        if quote is None:
            waiting += 1
            continue
        book = quote[0].book
        if pricing is not None:
            # Only for a caller in this transaction. ORM rows never enter the API response.
            pricing[issue.secid] = quote
        stamp = aware(book.source_time)
        deadlines.append(stamp + TTL)
        item["book_at"] = stamp.isoformat()
        for rule, result, detail in checks:
            try:
                row = price_one(quote, rule, result["fee_pct"], detail)
            except EstimateError as exc:
                result["rejected"].append(dict(secid=issue.secid, name=issue.name, reason=str(exc),
                                               book_at=item["book_at"], corporate=detail))
            else:
                result["matches"].append(row)
                item["ask_pct"] = row["ask_pct"]
    if waiting:
        return dict(pending="books", waiting=waiting, count=len(candidates))
    finished = now()
    expires = min(deadlines, default=None)
    if expires and expires <= finished:
        return dict(error="expired")
    for rule, result in zip(scenarios, results):
        result["matches"] = rank(result["matches"], rule.goal)
    return dict(as_of=finished.isoformat(), expires_at=expires.isoformat() if expires else None,
                scenarios=results, quotes=quotes, available=len(eligible), outside=outside,
                skipped=skipped, offset=start, count=len(group))


def compare(session, market, criteria):
    # Keep the original single-scenario API for existing clients.
    data = run_comparison(session, market, [criteria], criteria.page)
    if "scenarios" in data:
        data.update(data.pop("scenarios")[0])
        data["rejected"] = data.pop("outside") + data["rejected"]
    return data


def comparison_response(result):
    result["execution_ready"] = False
    return JSONResponse(jsonable_encoder(result, custom_encoder={Decimal: lambda v: format(v, "f")}),
                        status_code=202 if result.get("pending") else 200)


def selection_router(market):
    router = APIRouter()
    router.include_router(rules_router(market))

    @router.post("/api/portfolio/bond-selection")
    def select_bonds(request: Request, criteria: Criteria):
        require_auth(market.engine, request, market.settings.portfolio_access, write=True)
        with Session(market.engine) as session, session.begin():
            result = compare(session, market, criteria)
        return comparison_response(result)

    @router.post("/api/portfolio/bond-selection/compare")
    def compare_bonds(request: Request, data: Comparison):
        require_auth(market.engine, request, market.settings.portfolio_access, write=True)
        with Session(market.engine) as session, session.begin():
            result = run_comparison(session, market, [s.criteria for s in data.scenarios], data.page,
                                    data.account_revision)
        for scenario, row in zip(data.scenarios, result.get("scenarios", [])):
            row["name"] = scenario.name
        return comparison_response(result)

    return router
