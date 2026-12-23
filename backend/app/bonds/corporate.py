"""Corporate filters. Each alternative independently uses one issuer's remaining RUB limit."""
from decimal import Decimal, InvalidOperation, localcontext
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.bonds.math import MAX_LOTS, EstimateError, ceil_money, valid
from app.bonds.payments import RUB, day
from app.integrations.cbr_ratings import GRADES
from app.market.corporate import BOARD
from app.market.models import Instrument
from app.portfolio.models import Position
from app.portfolio.view import empty_limit, position_view

MONEY = r"^[0-9]{1,15}(\.[0-9]{1,2})?$"


class IssuerGroup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=60, pattern=r"^[^\x00-\x1f\x7f]+$")
    inns: list[str] = Field(min_length=2, max_length=100)
    cap: str = Field(pattern=MONEY)

    @model_validator(mode="after")
    def check_members(self):
        if (len(set(self.inns)) != len(self.inns) or Decimal(self.cap) <= 0 or
                any(not re.fullmatch(r"[0-9]{10}", inn) for inn in self.inns)):
            raise ValueError("invalid_group")
        return self


class CorporateLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    agency: Literal["acra", "expert", "ncr", "nra"]
    minimum_rating: str
    min_turnover: str = Field(pattern=MONEY)
    min_depth: int = Field(ge=1, le=MAX_LOTS)
    max_spread_pct: str = Field(pattern=r"^[0-9]{1,3}(\.[0-9]{1,8})?$")
    issuer_cap: str = Field(pattern=MONEY)
    excluded_inns: list[str] = Field(default_factory=list, max_length=100)
    groups: list[IssuerGroup] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check_limits(self):
        if (len({g.name.casefold() for g in self.groups}) != len(self.groups) or
                self.minimum_rating not in GRADES or Decimal(self.issuer_cap) <= 0 or
                not 0 < Decimal(self.max_spread_pct) <= 200 or
                any(not re.fullmatch(r"[0-9]{10}", inn) for inn in self.excluded_inns)):
            raise ValueError("invalid_limits")
        return self


def exposures(session, settings):
    totals, contexts = {}, {}
    for pos in session.scalars(select(Position)):
        if empty_limit(pos) or pos.board == "TQOB":
            continue
        if pos.board != BOARD:
            if pos.instrument_type.upper() not in ("STOCK", "FOREIGN_STOCK", "CURRENCY"):
                return None
            continue
        issue = session.get(Instrument, (pos.ticker, pos.board))
        if not issue or not re.fullmatch(r"[0-9]{10}", issue.issuer_inn or ""):
            return None
        inn = issue.issuer_inn
        view = position_view(session, pos, settings)
        ctx = pos.exchange, pos.settlement
        if (not pos.quantity or pos.quantity < 0 or pos.locked_buy != 0 or pos.locked_sell != 0 or
                pos.locked_buy_value != 0 or pos.locked_sell_value != 0 or not all(ctx) or
                contexts.setdefault(inn, ctx) != ctx or not view["quote_fresh"] or view["currency"] != "RUB" or
                view["clean_value"] is None or view["clean_value"] <= 0 or
                view["accrued"] is None or view["accrued"] < 0):
            totals[inn] = None
        elif totals.get(inn, 0) is not None:
            totals[inn] = totals.get(inn, Decimal(0)) + view["clean_value"] + view["accrued"]
    return {inn: ceil_money(amount) if amount is not None else None for inn, amount in totals.items()}, contexts


def group_exposures(inn, groups, totals, contexts):
    # An excluded issuer still contributes existing holdings. Overlapping groups are independent.
    result = []
    for group in groups:
        if inn not in group.inns:
            continue
        modes = {contexts[key] for key in group.inns if key in contexts}
        amounts = [totals.get(key, Decimal(0)) for key in group.inns]
        exposure = sum(amounts, Decimal(0)) if len(modes) <= 1 and None not in amounts else None
        result.append(dict(name=group.name, exposure=exposure, cap=Decimal(group.cap)))
    return result


def prefilter(issue, criteria, stats):
    if issue.registry_maturity > criteria.maturity_by:
        return "horizon"
    if criteria.corporate:
        if issue.issuer_inn in criteria.corporate.excluded_inns:
            return "issuer_excluded"
        if stats["turnover"] < Decimal(criteria.corporate.min_turnover):
            return "turnover"
    return None


def universe(session, today, horizon, held, fixed_type, scenarios, turnover):
    rows = session.scalars(select(Instrument).where(
        Instrument.board == BOARD, Instrument.security_type.in_(("corporate_bond", "exchange_bond")),
        Instrument.active.is_(True), Instrument.bond_type == fixed_type, Instrument.registry_currency.in_(RUB),
        Instrument.registry_maturity > today.isoformat(), Instrument.registry_maturity <= horizon.isoformat()))
    eligible, skipped = [], {}
    for issue in rows:
        stats = turnover.get((issue.secid, issue.isin))
        reason = None
        if issue.secid in held or issue.isin in held:
            reason = "held"
        elif (not issue.issuer_name or not re.fullmatch(r"[0-9]{10}", issue.issuer_inn or "") or
              not re.fullmatch(r"RU[A-Z0-9]{9}[0-9]", issue.isin) or not day(issue.registry_maturity)):
            reason = "rating_identity"
        elif not stats:
            reason = "market_terms"
        else:
            reasons = {prefilter(issue, rule, stats) for rule in scenarios}
            if None not in reasons:
                reason = reasons.pop() if len(reasons) == 1 else "all_filtered"
        if reason:
            skipped[reason] = skipped.get(reason, 0) + 1
        else:
            eligible.append(issue)
    eligible.sort(key=lambda i: (-turnover[(i.secid, i.isin)]["turnover"], i.registry_maturity, i.secid))
    return eligible, skipped


def qualify(issue, limits, entry, turnover, portfolio):
    totals, contexts = portfolio
    checked, ratings, error = entry
    rating = ratings.get(limits.agency, {"error": "rating_missing"})
    detail = dict(issuer=issue.issuer_name, inn=issue.issuer_inn, checked_at=checked.isoformat(),
                  rating=rating.get("value"), published=rating.get("published"), agency=limits.agency,
                  **turnover[(issue.secid, issue.isin)])
    reason = error or rating.get("error")
    exposure = totals.get(issue.issuer_inn, Decimal(0))
    if not reason:
        if GRADES.index(rating["level"]) > GRADES.index(limits.minimum_rating):
            reason = "below_rating"
        elif exposure is None:
            reason = "issuer_unknown"
        else:
            cap = Decimal(limits.issuer_cap)
            groups = group_exposures(issue.issuer_inn, limits.groups, totals, contexts)
            detail.update(exposure=exposure, cap=cap, groups=groups)
            if any(g["exposure"] is None for g in groups):
                reason = "group_unknown"
            elif exposure >= cap:
                reason = "issuer_limit"
            elif any(g["exposure"] >= g["cap"] for g in groups):
                reason = "group_limit"
    return detail, reason


def liquidity(book, lot, tick, limits, detail):
    if not book.bids:
        return "no_bid"
    with localcontext() as ctx:
        ctx.prec = 100
        try:
            bids = {}
            for price, size in book.bids:
                value = Decimal(price)
                if (not valid(value) or value % tick or value in bids or
                        type(size) is not int or not 1 <= size <= MAX_LOTS):
                    raise EstimateError("invalid_book")
                bids[value] = size
        except (InvalidOperation, ValueError, TypeError):
            raise EstimateError("invalid_book") from None
        # The M5 calculator has validated all asks and their unique price levels.
        ask, size = min((Decimal(price), size) for price, size in book.asks)
        bid = max(bids)
        if bid >= ask or ask != lot["levels"][0]["price_pct"]:
            raise EstimateError("invalid_book")
        numerator = (ask - bid) * 200
        detail.update(bid=bid, ask=ask, bid_size=bids[bid], ask_size=size, spread_pct=numerator / (ask + bid))
        if numerator > Decimal(limits.max_spread_pct) * (ask + bid):
            return "spread"
        if min(size, bids[bid]) < limits.min_depth:
            return "depth"
    return None
