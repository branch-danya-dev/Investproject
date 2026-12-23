"""Reconcile posted BCS cash and units before publishing a period return or FIFO cost."""
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
from itertools import groupby

from sqlalchemy import select

from app.bonds.payments import MOSCOW, RUB, day
from app.market.models import ScheduleEvent, SyncState
from app.market.sync import aware, state_key
from app.portfolio.fifo import BondBook, ZERO
from app.portfolio.models import Operation, Trade

BOND_BOARDS = ("TQOB", "TQCB")
PRINCIPAL = ("Amortization", "Redemption")
CATEGORIES = {"PayIn": "deposits", "PayOut": "withdrawals", "Commission": "fees",
              "Coupon": "coupons", "CouponPayment": "coupons", "Dividend": "dividends",
              "Amortization": "principal", "Redemption": "principal"}


class Incomplete(Exception):
    pass


def confirmed_flow(row):
    """Signed cash per posted operation. Keep the original API amount separately."""
    if row.status != "Approved" or row.amount is None or not row.currency or row.kind not in CATEGORIES:
        return None
    return -abs(row.amount) if row.kind in ("Commission", "PayOut") else row.amount


def instant(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not stamp.tzinfo:
        if len(value) != 10:
            raise Incomplete("dates")
        stamp = stamp.replace(tzinfo=MOSCOW)
    return stamp.astimezone(MOSCOW)


def rounded(value):
    if value is None:
        return None
    return value.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)


def period(datasets, at, settings):
    lag = timedelta(seconds=max(60, settings.portfolio_sync_seconds) + 60)
    for name in ("positions", "cash", "other_assets", "operations", "trades"):
        ds = datasets.get(name, {})
        if ds.get("error") in ("history_account_changed", "history_account_unverified"):
            raise Incomplete("account")
        if ds.get("result") != "success" or not ds.get("complete") or not ds.get("last_success"):
            raise Incomplete("history")
        if not timedelta(0) <= at - aware(ds["last_success"]) <= lag:
            raise Incomplete("stale")
    bounds = {(datasets[name]["coverage_start"], datasets[name]["coverage_end"])
              for name in ("trades", "operations")}
    if len(bounds) != 1 or not all(next(iter(bounds))):
        raise Incomplete("history")
    start, end = map(instant, bounds.pop())
    if start != aware(datetime.fromisoformat(settings.portfolio_history_start)):
        raise Incomplete("history")
    if start >= end or not timedelta(0) <= at - end <= lag:
        raise Incomplete("dates")
    return start, end


def repayments(session, key, trades, payments, end):
    """Validate all principal events during ownership. FACEVALUE can be today's value on every row."""
    rows = list(session.scalars(select(ScheduleEvent).where(
        ScheduleEvent.secid == key[0], ScheduleEvent.board == key[1],
        ScheduleEvent.kind.in_(("amortization", "redemption"))
    ).order_by(ScheduleEvent.event_date)))
    first = trades[0][0].date()
    if not payments and not any(not day(r.event_date) or first <= day(r.event_date) <= end for r in rows):
        return {}
    block = session.get(SyncState, state_key("amortizations", *key))
    if not rows or (block and block.result != "success"):
        raise Incomplete("principal")
    initial = {Decimal(str(r.raw.get("INITIALFACEVALUE") or 0)) for r in rows}
    if len(initial) != 1 or any(r.currency not in RUB or not day(r.event_date)
                                or r.amount is None or r.amount <= 0 for r in rows):
        raise Incomplete("principal")
    face = initial.pop()
    if (not face.is_finite() or sum(r.amount for r in rows) != face
            or len({r.event_date for r in rows}) != len(rows)):
        raise Incomplete("principal")
    posted = {stamp.date(): op for stamp, op in payments}
    if len(posted) != len(payments):
        raise Incomplete("principal")
    events = {}
    for row in rows:
        due = day(row.event_date)
        if first <= due <= end:
            record = day(row.raw.get("RECORDDATE") or row.event_date)
            if not record or record > due or any(record <= t.date() <= due for t, _ in trades):
                raise Incomplete("principal")
            events[due] = (posted.pop(due, None), face, row.amount)
        face -= row.amount
    if posted:
        raise Incomplete("principal")
    return events


def replay(session, key, trades, payments, expected, end):
    """Quantities can be reconciled even when dirty volume cannot be split into price and interest."""
    bond = key[1] in BOND_BOARDS
    if not trades:
        raise Incomplete("opening_positions")
    events = repayments(session, key, trades, payments, end) if bond else {}
    by_day = defaultdict(list)
    for stamp, trade in trades:
        by_day[stamp.date()].append((stamp, trade))
    book = BondBook()
    units = ZERO
    reason = None
    for date in sorted(set(by_day) | set(events)):
        if date in events:
            op, before, per_unit = events[date]
            if units == 0 and not op:
                continue
            if (not op or not units or op.amount != units * per_unit
                    or (op.kind == "Redemption" and per_unit != before)):
                raise Incomplete("principal")
            if not reason:
                book.principal(op, before, per_unit)
            if per_unit == before:
                units = ZERO
            continue
        for _, group in groupby(by_day[date], key=lambda pair: pair[0]):
            fills = [t for _, t in group]
            row = fills[0]
            if any(t.side != row.side for t in fills):
                raise Incomplete("order")
            quantity = sum(t.quantity for t in fills)
            units += quantity if row.side == "1" else -quantity
            if units < 0:
                raise Incomplete("opening_positions")
            if bond:
                if any(t.accrued is None or not ZERO <= t.accrued < t.volume for t in fills):
                    reason = "accrued"
                elif row.side == "1" and any(
                    (t.volume - t.accrued) * row.quantity != (row.volume - row.accrued) * t.quantity
                    for t in fills
                ):
                    # Hash order cannot determine which purchase a later sale consumed.
                    reason = "order"
                if not reason:
                    book.trade(fills)
    if units != expected:
        raise Incomplete("positions")
    if bond:
        return dict(ticker=key[0], board=key[1], quantity=units, reason=reason,
                    cost=None if reason else rounded(book.cost),
                    realized=None if reason else rounded(book.realized),
                    entries=[] if reason else book.entries)


def holdings(positions, balances):
    if (len(balances) != 1 or balances[0]["currency"] not in RUB
            or balances[0]["amount"] is None):
        raise Incomplete("currency")
    cash = balances[0]
    expected = {}
    for p in positions:
        key = (p["ticker"], p["board"])
        if (key in expected or p["exchange"] != cash["exchange"] or p["settlement"] != cash["settlement"]
                or p["currency"] not in (*RUB, None) or p["quantity"] is None or p["quantity"] < 0):
            raise Incomplete("positions")
        if p["quantity"]:
            expected[key] = p["quantity"]
    return expected


def ledger(session, tag, start, end):
    totals = dict.fromkeys((*CATEGORIES.values(), "purchases", "sales"), ZERO)
    funding = []
    executions = defaultdict(list)
    principal = defaultdict(list)
    earliest = end
    for model in (Trade, Operation):
        for row in session.scalars(select(model).order_by(model.key)):
            stamp = instant(row.date)
            if stamp < start:
                continue
            if stamp > end:
                raise Incomplete("dates")
            if row.account_tag != tag:
                raise Incomplete("account")
            earliest = min(earliest, stamp)
            if model is Trade:
                if (row.settlement_currency not in RUB or row.board not in (*BOND_BOARDS, "TQBR")
                        or row.side not in ("1", "2") or row.volume is None or row.volume <= 0
                        or row.quantity is None or row.quantity <= 0 or row.quantity != row.quantity.to_integral_value()):
                    raise Incomplete("trades")
                executions[row.ticker, row.board].append((stamp, row))
                if row.side == "1":
                    totals["purchases"] -= row.volume
                else:
                    totals["sales"] += row.volume
            else:
                flow = confirmed_flow(row)
                if (flow is None or row.currency not in RUB or flow == 0
                        or (flow < 0 and row.kind not in ("PayOut", "Commission"))):
                    raise Incomplete("operations")
                totals[CATEGORIES[row.kind]] += flow
                if row.kind in ("PayIn", "PayOut"):
                    funding.append((stamp, flow))
                if row.kind in PRINCIPAL:
                    principal[row.ticker].append((stamp, row))
    funding.sort()
    if not funding or not any(stamp == earliest and flow > 0 for stamp, flow in funding):
        raise Incomplete("opening_cash")
    payments = {}
    for ticker, rows in principal.items():
        keys = [k for k in executions if k[0] == ticker]
        if len(keys) != 1 or keys[0][1] not in BOND_BOARDS:
            raise Incomplete("principal")
        payments[keys[0]] = rows
    return totals, funding, executions, payments


def reconcile(session, tag, start, end, positions, balances, total):
    expected = holdings(positions, balances)
    totals, funding, executions, payments = ledger(session, tag, start, end)
    if sum(totals.values()) != balances[0]["amount"]:
        raise Incomplete("cash")
    bonds = []
    for key in sorted(set(executions) | set(expected)):
        trades = sorted(executions[key], key=lambda pair: pair[0])
        bond = replay(session, key, trades, payments.get(key, []), expected.get(key, ZERO), end.date())
        if bond:
            bonds.append(bond)
    first, last = funding[0][0].date(), end.date()
    days = (last - first).days
    flows = [dict(date=t.date().isoformat(), amount=v, days=(last - t.date()).days) for t, v in funding]
    capital_days = sum(f["amount"] * f["days"] for f in flows)
    net = totals["deposits"] + totals["withdrawals"]
    result = total - net if total is not None else None
    reason = ("valuation" if result is None else "duration" if not days else
              "capital" if capital_days <= 0 else None)
    return dict(reason=reason, start=first.isoformat(), end=last.isoformat(), days=days, flows=flows,
                totals=totals, net=net, bonds=bonds, result=result, method="modified_dietz",
                weighted_capital=rounded(capital_days / days) if days else None,
                return_pct=rounded(result * days * 100 / capital_days) if not reason else None)


def performance(session, settings, profile, control, datasets, positions, balances, total, at):
    try:
        if not control or control.state != "idle":
            raise Incomplete("sync")
        if not profile:
            raise Incomplete("account")
        start, end = period(datasets, at, settings)
        with localcontext() as ctx:
            ctx.prec = 64
            return reconcile(session, profile.account_tag, start, end, positions, balances, total)
    except Incomplete as exc:
        reason = str(exc)
    except (DecimalException, ValueError, OverflowError):
        reason = "invalid_data"
    return dict(reason=reason, result=None, return_pct=None, bonds=[])
