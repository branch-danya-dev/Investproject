"""RUB bond scenarios. All quotes are percentages of the settlement face value."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, localcontext

CENT = Decimal("0.01")
ZERO = Decimal(0)
MAX_LOTS = 1_000_000_000


class EstimateError(ValueError):
    """Stable public error code, never a provider payload."""


@dataclass(frozen=True)
class Terms:
    face: Decimal
    accrued: Decimal
    lot_size: int
    tick: Decimal


@dataclass(frozen=True)
class Ask:
    percent: Decimal
    lots: int


def valid(value, *, zero=False):
    return (isinstance(value, Decimal) and value.is_finite() and
            (value >= 0 if zero else value > 0) and value < 10**15
            and value.as_tuple().exponent >= -18)


def ceil_money(value):
    return value.quantize(CENT, rounding=ROUND_CEILING)


def estimate(terms: Terms, *, lots: int, fee_pct: Decimal | None, budget: Decimal | None,
             price_pct: Decimal | None = None, asks: list[Ask] | None = None):
    """Price a specified quantity and, independently, the largest affordable whole lot count."""
    if not (valid(terms.face) and valid(terms.accrued, zero=True) and valid(terms.tick)
            and type(terms.lot_size) is int and 1 <= terms.lot_size <= 10**6):
        raise EstimateError("missing_terms")
    if type(lots) is not int or not 1 <= lots <= MAX_LOTS:
        raise EstimateError("invalid_lots")
    if fee_pct is not None and (not valid(fee_pct, zero=True) or fee_pct > 100):
        raise EstimateError("invalid_fee")
    if budget is not None and (not valid(budget, zero=True) or budget.as_tuple().exponent < -2):
        raise EstimateError("invalid_budget")
    if (price_pct is None) == (asks is None):
        raise EstimateError("invalid_source")
    if asks is None:
        levels = [Ask(price_pct, MAX_LOTS)]
    else:
        if not asks:
            raise EstimateError("empty_book")
        levels = sorted(asks, key=lambda a: a.percent)
    with localcontext() as ctx:
        ctx.prec = 100
        seen = set()
        for level in levels:
            if (not valid(level.percent) or type(level.lots) is not int or
                    not 1 <= level.lots <= MAX_LOTS or level.percent in seen):
                raise EstimateError("invalid_level")
            if level.percent % terms.tick:
                raise EstimateError("off_tick")
            seen.add(level.percent)
        depth = min(sum(level.lots for level in levels), MAX_LOTS)

        def cost(count):
            remaining = count
            clean = gross = ZERO
            fills = []
            for level in levels:
                if not remaining:
                    break
                take = min(remaining, level.lots)
                pieces = take * terms.lot_size
                principal = terms.face * level.percent * pieces / 100
                # One ceiling per price level, never multiply a rounded single-lot price.
                amount = ceil_money(principal + terms.accrued * pieces)
                gross += amount
                clean += principal
                fills.append(dict(price_pct=level.percent, lots=take, gross=amount))
                remaining -= take
            accrued = terms.accrued * terms.lot_size * count
            fee = ceil_money(gross * fee_pct / 100) if fee_pct is not None else None
            total = gross + fee if fee is not None else None
            return dict(lots=count, units=count * terms.lot_size, clean=clean, accrued=accrued,
                        rounding=gross - clean - accrued, gross=gross, fee=fee, total=total,
                        remaining=budget - total if budget is not None and total is not None else None,
                        levels=fills)

        selected = cost(lots) if lots <= depth else None
        maximum = next_shortfall = limited_by = None
        if budget is not None and fee_pct is not None:
            low, high = 0, depth
            while low < high:
                mid = (low + high + 1) // 2
                if cost(mid)["total"] <= budget:
                    low = mid
                else:
                    high = mid - 1
            maximum = cost(low)
            if low < depth:
                limited_by = "budget"
                next_shortfall = cost(low + 1)["total"] - budget
            else:
                limited_by = "depth" if asks is not None and depth < MAX_LOTS else "calculation_limit"
        return dict(currency="RUB", fee_pct=fee_pct, budget=budget, selected=selected, maximum=maximum,
                    visible_lots=depth if asks is not None else None, limited_by=limited_by,
                    next_shortfall=next_shortfall, execution_ready=False)
