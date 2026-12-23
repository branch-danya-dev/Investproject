"""Conditional holding-period return and ACT/365 XIRR for a single bond purchase."""
from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext

from app.bonds.payments import day

PERCENT_STEP = Decimal("0.00000001")


def xirr(cost: Decimal, settlement: date, flows: list[tuple[date, Decimal]]) -> Decimal:
    """Return a fraction, for one initial outflow followed by nonnegative dated receipts."""
    if not isinstance(cost, Decimal) or not cost.is_finite() or cost <= 0:
        raise ValueError("invalid_cost")
    with localcontext() as ctx:
        ctx.prec = 64
        amounts = {}
        for payment, cash in flows:
            if (not isinstance(cash, Decimal) or not cash.is_finite() or cash < 0
                    or not isinstance(payment, date) or payment <= settlement):
                raise ValueError("invalid_payment")
            if cash:
                days = (payment - settlement).days
                amounts[days] = amounts.get(days, Decimal(0)) + cash
        if not amounts:
            raise ValueError("no_receipts")

        # Solve for the daily discount factor q. Integer powers avoid float and
        # fractional exponents. Present value increases strictly with q > 0.
        def present(q):
            return sum(cash * q ** days for days, cash in amounts.items())

        receipts = sum(amounts.values())
        if receipts == cost:
            return Decimal(0)
        low, high = (Decimal(0), Decimal(1)) if receipts > cost else (Decimal(1), Decimal(2))
        if high > 1 and present(high) < cost:
            raise ValueError("rate_out_of_range")
        for _ in range(160):
            q = (low + high) / 2
            error = present(q) - cost
            if abs(error) <= cost * Decimal("1e-28"):
                return q ** -365 - 1
            if error < 0:
                low = q
            else:
                high = q
    raise ValueError("rate_out_of_range")


def _percent(rate):
    value = (rate * 100).quantize(PERCENT_STEP, rounding=ROUND_HALF_UP)
    if value <= -100:
        raise ValueError("rate_out_of_range")
    return value if value else Decimal(0)


def maturity_return(selected, plan, settlement, face, maturity_date, next_coupon):
    """Reuse the actual M5 estimate. Expose no annual rate for an incomplete schedule."""
    maturity = day(maturity_date)
    result = dict(method="XIRR", day_count="ACT/365", maturity_date=maturity.isoformat() if maturity else None,
                  days=None, receipts=None, profit=None, period_pct=None, annual_pct=None, reason=None)

    def unavailable(reason):
        return {**result, "reason": reason}

    if not selected or not plan:
        return unavailable("insufficient_depth")
    cost = selected["total"]
    if cost is None:
        return unavailable("unknown_fee")
    if plan["warnings"]:
        return unavailable("unknown_amount" if "unknown_amount" in plan["warnings"] else "incomplete_schedule")
    if not maturity or maturity <= settlement:
        return unavailable("missing_maturity")

    with localcontext() as ctx:
        ctx.prec = 100
        principal = Decimal(0)
        last_repayment = previous_coupon = None
        flows = []
        for event in plan["events"]:
            payment = day(event["date"])
            amount = event["amount"]
            if not payment or not settlement < payment <= maturity:
                return unavailable("invalid_dates")
            if amount is None or amount < 0:
                return unavailable("unknown_amount")
            if event["kind"] == "coupon":
                start = day(event.get("period_start"))
                if event.get("period_start") and (not start or start >= payment):
                    return unavailable("invalid_dates")
                if previous_coupon is None:
                    if (next_coupon and day(next_coupon) != payment) or (start and start > settlement):
                        return unavailable("coupon_gap")
                elif start and start != previous_coupon:
                    return unavailable("coupon_gap")
                previous_coupon = payment
            elif event["kind"] in ("amortization", "redemption"):
                if not amount or (event["kind"] == "redemption" and payment != maturity):
                    return unavailable("invalid_principal")
                principal += amount
                last_repayment = payment
            else:
                return unavailable("incomplete_schedule")
            flows.append((payment, amount))
        if last_repayment != maturity or principal != face * selected["units"]:
            return unavailable("invalid_principal")
        if previous_coupon != maturity:
            return unavailable("coupon_gap")

        receipts = sum(cash for _, cash in flows)
        profit = receipts - cost
        try:
            annual = _percent(xirr(cost, settlement, flows))
            period = _percent(profit / cost)
        except (DecimalException, ValueError):
            return unavailable("rate_out_of_range")
        return {**result, "days": (maturity - settlement).days, "receipts": receipts,
                "profit": profit, "period_pct": period, "annual_pct": annual}
