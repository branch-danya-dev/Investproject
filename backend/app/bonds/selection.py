"""Private, read-only comparison of independent one-lot bond scenarios."""
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.api import Scenario, evaluate
from app.bonds import corporate
from app.bonds.corporate import CorporateLimits
from app.bonds.books import TTL, recent
from app.bonds.math import EstimateError
from app.bonds.payments import MOSCOW, RUB, day
from app.market.models import AskSnapshot, Instrument, ScheduleEvent, Snapshot, SyncState
from app.market.sync import aware, fresh, now, state_key
from app.portfolio.auth import require_auth
from app.portfolio.fees import purchase_fee
from app.portfolio.models import Control, Dataset, Position

# One request every five seconds in the broker worker, 30 seconds of book validity.
GROUP = 3
BOARD = "TQOB"
FIXED = "Облигация с фиксированным (известным) купоном"


class Criteria(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    budget: str = Field(pattern=r"^[0-9]{1,15}(\.[0-9]{1,2})?$")
    maturity_by: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    min_annual_pct: str = Field(pattern=r"^-?[0-9]{1,3}(\.[0-9]{1,8})?$")
    goal: Literal["yield", "maturity"]
    fee_pct: str | None = Field(default=None, pattern=r"^[0-9]{1,3}(\.[0-9]{1,8})?$")
    page: int = Field(default=0, ge=0, le=3000)
    corporate: CorporateLimits | None = None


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


def price_one(session, settings, issue, criteria, at, detail=None):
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
    if book and book.error and recent(book.finished_at, at):
        raise EstimateError(book.error)
    budget = Decimal(criteria.budget)
    effective = min(budget, detail["cap"] - detail["exposure"]) if detail else budget
    cost = evaluate(session, settings, key, Scenario(source="bcs", lots=1,
                    budget=format(effective, "f"), fee_pct=criteria.fee_pct), use_profile=True)
    if cost is None:
        return None
    lot = cost["selected"]
    if not lot:
        raise EstimateError("insufficient_depth")
    if lot["total"] is None:
        raise EstimateError("unknown_fee")
    limit, maximum = cost["limited_by"], cost["maximum"]["lots"]
    if detail:
        detail["after_lot"] = detail["exposure"] + lot["total"]
        if detail["after_lot"] > detail["cap"]:
            return dict(reason="issuer_limit", book_at=cost["book_at"])
        if not book or aware(book.source_time).isoformat() != cost["book_at"]:
            raise EstimateError("stale_book")
        reason = corporate.liquidity(book, cost, criteria.corporate, detail)
        if reason:
            return dict(reason=reason, book_at=cost["book_at"])
        if maximum >= detail["ask_size"]:
            limit, maximum = "best_ask", detail["ask_size"]
        elif effective < budget and limit == "budget":
            limit = "issuer"
    if lot["remaining"] < 0:
        return dict(reason="over_budget", book_at=cost["book_at"])
    result = cost["yield_to_maturity"]
    if result["annual_pct"] is None:
        raise EstimateError(result["reason"] or "incomplete_schedule")
    if result["annual_pct"] < Decimal(criteria.min_annual_pct):
        return dict(reason="below_minimum", book_at=cost["book_at"])
    return dict(name=issue.name, secid=issue.secid, isin=issue.isin, board=issue.board,
                maturity=issue.registry_maturity, settlement=cost["settlement_date"],
                ask_pct=lot["levels"][0]["price_pct"], total=lot["total"], accrued=lot["accrued"],
                fee=lot["fee"], remaining=budget - lot["total"], annual_pct=result["annual_pct"],
                profit=result["profit"], book_at=cost["book_at"], max_lots=maximum,
                limited_by=limit, corporate=detail)


def rank(rows, goal):
    def priority(item):
        rate, maturity = -item["annual_pct"], item["maturity"]
        return ((rate, maturity) if goal == "yield" else (maturity, rate)) + (item["secid"],)
    return sorted(rows, key=priority)


def compare(session, market, criteria):
    settings, at = market.settings, now()
    today = at.astimezone(MOSCOW).date()
    horizon = day(criteria.maturity_by)
    if (not horizon or horizon <= today or Decimal(criteria.budget) <= 0 or
            Decimal(criteria.min_annual_pct) < -100 or
            (criteria.fee_pct is not None and Decimal(criteria.fee_pct) > 100)):
        return dict(error="invalid_limits")
    limits = criteria.corporate
    board = corporate.BOARD if limits else BOARD
    registry = session.get(SyncState, state_key("registry", board=board))
    if (not fresh(registry, settings.registry_ttl_seconds, at) or registry.result != "success"
            or registry.incomplete or aware(registry.last_success) > at):
        if settings.market_auto_sync and market.registry_pending():
            return dict(pending="registry", waiting=1, count=1)
        return dict(error="registry")
    held = active_positions(session, settings, at)
    if held is None:
        return dict(error="positions")
    fee, source = (purchase_fee(session, settings, board) if criteria.fee_pct is None else
                   (Decimal(criteria.fee_pct), "manual"))
    if fee is None:
        return dict(error="unknown_fee")

    rejected, skipped, details = [], {}, {}
    if limits:
        totals = corporate.exposures(session, settings)
        if totals is None:
            return dict(error="issuer_unknown")
        turnover, response = market.corporate.turnover(market, at)
        if response:
            return response
        eligible, skipped = corporate.universe(session, today, horizon, held, FIXED, limits, turnover)
    else:
        eligible, rejected = screen(session, today, horizon, held)
    start = criteria.page * GROUP
    if start and start >= len(eligible):
        return dict(error="page_changed")
    group = eligible[start:start + GROUP]
    count = len(group)
    if limits:
        entries, response = market.corporate.group_ratings(market, group, at)
        if response:
            return response
        for issue in group:
            detail, reason = corporate.qualify(issue, limits, entries[issue.isin, issue.issuer_inn],
                                               turnover, totals)
            if reason:
                rejected.append(dict(secid=issue.secid, name=issue.name, reason=reason, corporate=detail))
            else:
                details[issue.secid] = detail
        group = [issue for issue in group if issue.secid in details]
    # Finish slower ISS requests before asking for any short-lived BCS price.
    waiting = 0
    if settings.market_auto_sync:
        for issue in group:
            key = issue.secid, board
            if market.request_card(*key) or market.is_pending(*key):
                waiting += 1
    if waiting:
        return dict(pending="market", waiting=waiting, count=len(group))

    valid, deadlines = [], []
    for issue in group:
        detail = details.get(issue.secid)
        try:
            row = price_one(session, settings, issue, criteria, at, detail)
        except EstimateError as exc:
            rejected.append(dict(secid=issue.secid, name=issue.name, reason=str(exc), corporate=detail))
            if detail and "ask" in detail:
                deadlines.append(aware(session.get(AskSnapshot, (issue.secid, board)).source_time) + TTL)
            continue
        if row is None:
            waiting += 1
            continue
        deadlines.append(datetime.fromisoformat(row["book_at"]) + TTL)
        if "reason" in row:
            rejected.append(dict(secid=issue.secid, name=issue.name, reason=row["reason"], corporate=detail))
        else:
            valid.append(row)
    if waiting:
        return dict(pending="books", waiting=waiting, count=len(group))
    finished = now()
    expires = min(deadlines, default=None)
    if expires and expires <= finished:
        return dict(error="expired")
    return dict(as_of=finished.isoformat(), expires_at=expires.isoformat() if expires else None,
                matches=rank(valid, criteria.goal), rejected=rejected, available=len(eligible),
                skipped=skipped, offset=start, count=count, reserve=Decimal(criteria.budget),
                fee_pct=fee, fee_source=source)


def selection_router(market):
    router = APIRouter()

    @router.post("/api/portfolio/bond-selection")
    def select_bonds(request: Request, criteria: Criteria):
        require_auth(market.engine, request, market.settings.portfolio_access, write=True)
        with Session(market.engine) as session, session.begin():
            result = compare(session, market, criteria)
        result["execution_ready"] = False
        return JSONResponse(jsonable_encoder(result, custom_encoder={Decimal: lambda v: format(v, "f")}),
                            status_code=202 if result.get("pending") else 200)

    return router
