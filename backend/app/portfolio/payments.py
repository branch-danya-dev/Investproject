"""Bond payouts from private account data. Never match by amount or ticker alone."""
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from sqlalchemy import select

from app.bonds.payments import MOSCOW, schedule
from app.market.sync import aware
from app.portfolio.models import Operation

TYPES = {"Coupon": "coupon", "CouponPayment": "coupon", "Amortization": "amortization",
         "Redemption": "redemption"}


def credits(session, dataset, at):
    """Retain available facts on incomplete downloads, without claiming a complete total."""
    today = at.astimezone(MOSCOW).date()
    complete = dataset.get("result") == "success" and dataset.get("complete") is True
    posted = []
    totals = {}
    rows = session.scalars(select(Operation).where(
        Operation.status == "Approved", Operation.kind.in_(TYPES)
    ).order_by(Operation.date.desc(), Operation.key))
    for op in rows:
        try:
            timestamp = datetime.fromisoformat(op.date.replace("Z", "+00:00"))
            paid = timestamp.astimezone(MOSCOW).date() if timestamp.tzinfo else timestamp.date()
        except (ValueError, OverflowError):
            complete = False
            continue
        if paid > today or op.amount is None or op.amount <= 0 or not op.currency:
            complete = False
            continue
        currency = "RUB" if op.currency == "SUR" else op.currency
        kind = TYPES[op.kind]
        posted.append(dict(date=paid.isoformat(), kind=kind, operation=op.kind, ticker=op.ticker,
                           credited_at=op.date, currency=currency, amount=op.amount))
        if kind == "coupon":
            totals[currency] = totals.get(currency, Decimal(0)) + op.amount
    posted.sort(key=lambda row: row["date"], reverse=True)
    return posted, bool(complete), (totals or None) if complete else None


def account_payments(session, settings, positions, datasets, control, at):
    posted, complete, coupons = credits(session, datasets.get("operations", {}), at)
    today = at.astimezone(MOSCOW).date()
    plans, skipped = [], []
    data = dict(as_of=today.isoformat(), credited=posted, history_complete=complete,
                holdings=plans, excluded=skipped, positions_current=False)
    updated = datasets.get("positions", {})
    last = aware(updated.get("last_success"))
    if (not control or control.state != "idle" or updated.get("result") != "success"
            or not last or not timedelta(0) <= at - last <= timedelta(seconds=max(60, settings.portfolio_sync_seconds) + 60)):
        return data, coupons
    data["positions_current"] = True
    bonds = [p for p in positions if p["is_bond"] and p["quantity"] != 0]
    # Do not add a T0 position to a T1 position or count an issue on two boards twice.
    counts = Counter(p["isin"] or p["ticker"] for p in bonds)
    for position in bonds:
        ticker, board, qty = position["ticker"], position["board"], position["quantity"]
        if counts[position["isin"] or ticker] > 1:
            reason = "multiple_positions"
        elif not position["isin"] or board not in ("TQOB", "TQCB"):
            reason = "unknown_issue"
        elif qty is None or qty <= 0 or qty > 10**15 or qty != qty.to_integral_value():
            reason = "unknown_units"
        else:
            plan = schedule(session, settings, (ticker, board), int(qty), today, at)
            plan.update(exchange=position["exchange"], settlement=position["settlement"])
            plans.append(plan)
            continue
        skipped.append(dict(ticker=ticker, board=board, reason=reason))
    return data, coupons
