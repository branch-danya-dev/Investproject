"""Public-instrument calculator. A signed-in user can apply a saved fee profile."""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.bonds.books import TTL, ask_levels, request_book
from app.bonds.math import MAX_LOTS, EstimateError, Terms, estimate
from app.bonds.payments import MOSCOW, schedule
from app.bonds.returns import maturity_return
from app.integrations.moex.client import MarketError, validate_instrument
from app.market.models import AskSnapshot, Instrument, Snapshot, SyncState
from app.market.sync import aware, fresh, now, state_key
from app.portfolio.auth import authenticated
from app.portfolio.fees import purchase_fee


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["manual", "bcs"]
    lots: int = Field(ge=1, le=MAX_LOTS)
    price_pct: str | None = Field(default=None, pattern=r"^[0-9]{1,9}(\.[0-9]{1,10})?$")
    fee_pct: str | None = Field(default=None, pattern=r"^[0-9]{1,3}(\.[0-9]{1,8})?$")
    budget: str | None = Field(default=None, pattern=r"^[0-9]{1,15}(\.[0-9]{1,2})?$")


@dataclass(frozen=True)
class PricingInputs:
    instrument: Instrument
    snapshot: Snapshot
    terms: Terms
    settlement: date
    book: AskSnapshot | None
    spec_at: datetime
    at: datetime


def prepare_pricing(session, settings, identity, scenario, *, observed_book=None):
    at = now()
    inst = session.get(Instrument, identity, with_for_update=True)
    if inst is None:
        raise EstimateError("instrument_not_found")
    if inst.active is False:
        raise EstimateError("inactive_instrument")
    snap = session.get(Snapshot, identity)
    spec = session.get(SyncState, state_key("spec", *identity))
    if (not snap or not fresh(spec, settings.spec_ttl_seconds, at) or spec.result != "success"
            or aware(spec.last_success) > at):
        raise EstimateError("stale_spec")
    try:
        settlement = date.fromisoformat(snap.settlement_date)
        if settlement < at.astimezone(MOSCOW).date():
            raise EstimateError("stale_settlement")
    except (ValueError, TypeError):
        raise EstimateError("stale_settlement") from None
    if not {snap.face_currency, snap.settlement_currency} <= {"RUB", "SUR"}:
        raise EstimateError("unsupported_currency")
    terms = Terms(snap.nominal_on_settlement, snap.accrued_interest, snap.lot_size, snap.min_price_step)
    if None in (terms.face, terms.accrued, terms.lot_size, terms.tick):
        raise EstimateError("missing_terms")
    if (scenario.source == "manual") != (scenario.price_pct is not None):
        raise EstimateError("invalid_source")
    if scenario.fee_pct is not None and Decimal(scenario.fee_pct) > 100:
        raise EstimateError("invalid_fee")
    book = None
    if scenario.source == "bcs":
        # No assumption about whether BCS quantities are lots or units for larger lots.
        if terms.lot_size != 1:
            raise EstimateError("book_units_unverified")
        quote = session.get(SyncState, state_key("quote", *identity))
        if (inst.active is not True or snap.trading_status != "T" or
                not fresh(quote, settings.quote_ttl_seconds, at) or quote.result == "failed"):
            raise EstimateError("trading_unconfirmed")
        book = observed_book if observed_book is not None else request_book(session, identity, at)
        if book is None:
            return None
    return PricingInputs(inst, snap, terms, settlement, book, aware(spec.last_success), at)


def evaluate(session, settings, identity, scenario, *, use_profile=False):
    inputs = prepare_pricing(session, settings, identity, scenario)
    if inputs is None:
        return None
    inst, snap, terms = inputs.instrument, inputs.snapshot, inputs.terms
    settlement, book, at = inputs.settlement, inputs.book, inputs.at
    fee_pct, fee_source = None, "unknown"
    if scenario.fee_pct is not None:
        fee_pct, fee_source = Decimal(scenario.fee_pct), "manual"
    elif use_profile:
        fee_pct, fee_source = purchase_fee(session, settings, inst.board)
    result = estimate(terms, lots=scenario.lots,
                      price_pct=Decimal(scenario.price_pct) if scenario.price_pct is not None else None,
                      fee_pct=fee_pct,
                      budget=Decimal(scenario.budget) if scenario.budget is not None else None,
                      asks=ask_levels(book) if book else None)
    selected = result["selected"]
    result["payments"] = schedule(session, settings, identity, selected["units"], settlement, at) if selected else None
    result["yield_to_maturity"] = maturity_return(
        selected, result["payments"], settlement, terms.face, snap.maturity_date, snap.next_coupon)
    result.update(secid=inst.secid, board=inst.board, isin=inst.isin, source=scenario.source, fee_source=fee_source,
                  settlement_date=settlement.isoformat(), lot_size=terms.lot_size,
                  face=terms.face, accrued_per_unit=terms.accrued, tick=terms.tick,
                  spec_at=inputs.spec_at.isoformat(),
                  book_at=aware(book.source_time).isoformat() if book else None,
                  valid_seconds=max(0, int((aware(book.source_time) + TTL - at).total_seconds())) if book else None)
    return result


def estimate_router(engine, settings):
    router = APIRouter()

    # Keep the session cookie scoped to /api/portfolio. Both routes can also
    # return an anonymous estimate without access to the saved preference.
    @router.post("/api/portfolio/instruments/{secid}/{board}/estimate")
    @router.post("/api/market/instruments/{secid}/{board}/estimate")
    def calculate(secid: str, board: str, scenario: Scenario, request: Request):
        use_profile = authenticated(engine, request, settings.portfolio_access, write=True)
        identity = secid.upper(), board.upper()
        try:
            validate_instrument(*identity)
            with Session(engine) as session, session.begin():
                data = evaluate(session, settings, identity, scenario, use_profile=use_profile)
        except MarketError:
            return JSONResponse({"error": "invalid_instrument"}, status_code=400)
        except EstimateError as exc:
            code = str(exc)
            return JSONResponse({"error": code}, status_code=404 if code == "instrument_not_found" else 422)
        if data is None:
            return JSONResponse({"pending": True, "execution_ready": False}, status_code=202)
        return JSONResponse(jsonable_encoder(data, custom_encoder={Decimal: lambda v: format(v, "f")}))

    return router
