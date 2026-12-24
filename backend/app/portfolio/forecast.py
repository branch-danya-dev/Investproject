"""Read-only run-off of existing bonds and a separate, owner-defined cash scenario."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.bonds.math import ZERO
from app.bonds.payments import MOSCOW
from app.market.models import Instrument
from app.market.sync import now
from app.portfolio.projection import KINDS, held_events, payments_by_month
from app.portfolio.view import portfolio_view

PERCENT = r"^(?:100(?:\.0{1,2})?|[0-9]{1,2}(?:\.[0-9]{1,2})?)$"
CENT = Decimal("0.01")


class Holding(NamedTuple):
    ticker: str
    board: str
    quantity: Decimal


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    years: int = Field(ge=1, le=5)
    monthly: str = Field(pattern=r"^[0-9]{1,12}(?:\.[0-9]{1,2})?$")
    reinvest: str = Field(pattern=PERCENT)
    annual: str = Field(pattern=PERCENT)
    fee: str | None = Field(default=None, pattern=PERCENT)


def money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def simulate(months, capital, holdings, choice, fee):
    """Keep the original clean mark per unit of face until principal is returned.

    Remove accrued interest once, at the first coupon. The hypothetical sleeve earns
    from the following month. The input allocation includes the hypothetical buy fee.
    """
    base = capital
    monthly = Decimal(choice.monthly)
    invested = earnings = charges = contributions = ZERO
    remaining = {key: dict(row) for key, row in holdings.items()}
    for month in months:
        for event in month["events"]:
            lot = remaining[event["secid"]]
            value = event["amount"]
            if event["kind"] == "coupon":
                base += value - lot["accrued"]
                lot["accrued"] = ZERO
            else:
                released = lot["clean"] * value / lot["face"]
                lot["clean"] -= released
                lot["face"] -= value
                base += value - released
        interest = money(invested * Decimal(choice.annual) / 1200)
        allocated = money((monthly + month["before"]["total"] + interest) * Decimal(choice.reinvest) / 100)
        cost = money(allocated * fee / (100 + fee))
        invested += allocated - cost
        charges += cost
        contributions += monthly
        earnings += interest
        month["base"] = money(base)
        month["scenario"] = money(base + contributions + earnings - charges)
        month["invested"] = invested
        month["fees"] = charges
        month["deposits"] = contributions
        month["interest"] = earnings


def forecast(engine, settings, choice):
    with Session(engine) as session, localcontext() as ctx:
        ctx.prec = 100
        view = portfolio_view(engine, settings, session=session)
        at = now()
        today = at.astimezone(MOSCOW).date()
        if (not view["current_until"] or view["current_until"] <= at or
                not view["payments"]["positions_current"] or view["payments"]["as_of"] != today.isoformat()):
            return dict(reason="sync", months=[])
        missing, events, lots = set(), [], {}
        positions = [p for p in view["positions"] if p["quantity"] != 0]
        excluded = {(p["ticker"], p["board"]) for p in view["payments"]["excluded"]}
        for item in positions:
            symbol, board = item["ticker"], item["board"]
            if not item["is_bond"] or (symbol, board) in excluded or symbol in lots:
                missing.update(KINDS)
                continue
            row = Holding(symbol, board, item["quantity"])
            issue = session.get(Instrument, (row.ticker, row.board))
            rows, gaps, _ = held_events(session, settings, row, issue, today, at)
            missing.update(gaps)
            events.extend(rows)
            if (item["nominal"] and item["nominal"] > 0 and item["clean_value"] and item["clean_value"] > 0
                    and item["accrued"] is not None and item["accrued"] >= 0):
                lots[row.ticker] = dict(clean=item["clean_value"], accrued=item["accrued"],
                                        face=item["nominal"] * row.quantity)
        horizon = f"{today.year + choice.years:04d}-{today.month:02d}"
        windows = payments_by_month(today, [e for e in events if e["date"][:7] < horizon], missing,
                                    years=choice.years)
        months = [dict(month=m["month"], events=m["events"], before=m["before"])
                  for window in windows[:choice.years] for m in window["months"]]
        profile = view["fee_profile"]
        fee = (Decimal(choice.fee) if choice.fee is not None else
               ZERO if profile and profile["plan"] == "investor" and profile["confirmed_at"] else None)
        reason = None
        if missing or any(m["before"]["total"] is None for m in months):
            reason = "schedule"
        elif (view["currency"] != "RUB" or view["total"] is None or view["free"] is None or
              len(lots) != len(positions)):
            reason = "valuation"
        elif fee is None and Decimal(choice.reinvest):
            reason = "fee"
        else:
            simulate(months, view["total"], lots, choice, fee if fee is not None else ZERO)
        return dict(as_of=today, reason=reason, months=months, capital=view["total"], fee=fee,
                    current_until=view["current_until"], missing=sorted(missing))
