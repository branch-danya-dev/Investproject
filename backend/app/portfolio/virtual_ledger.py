"""Replay a virtual account from immutable M10 fills and the schedules captured at purchase."""
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext

from app.bonds.math import CENT, ZERO
from app.bonds.payments import MOSCOW, RUB, day
from app.market.models import Instrument, Snapshot, SyncState
from app.market.sync import aware, fresh, state_key


def money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def ledger(config, runs, at):
    with localcontext() as ctx:
        ctx.prec = 100
        return _ledger(config, runs, at)


def _ledger(config, runs, at):
    today = at.astimezone(MOSCOW).date().isoformat()
    capital = Decimal(config["capital"])
    share = Decimal(config["reinvest_pct"]) / 100
    positions, entries, upcoming = {}, [], []
    fees = spent = coupons = principal = reinvested = reserved = pool = ZERO
    pending = False
    for run in runs:
        trade_day = aware(run.started_at).astimezone(MOSCOW).date().isoformat()
        if trade_day > today:
            continue
        pending |= run.pending and aware(run.expires_at) > at
        for line, fill in zip(run.plan["items"], run.results):
            lots = fill.get("lots", 0)
            if not lots or fill["status"] not in ("filled", "partial"):
                continue
            # The BCS reader only accepts single-unit lots. Each fill owns its own schedule.
            ticker, board, isin = line["secid"], line["board"], line["isin"]
            identity = dict(secid=ticker, board=board, isin=isin, name=line["name"])
            cost, fee = Decimal(fill["total"]), Decimal(fill["fee"])
            entries.append(dict(**identity, date=trade_day, kind="buy", amount=-cost, lots=lots,
                                fee=fee, settlement=line["settlement"], accrued=Decimal(fill["accrued"])))
            fees += fee
            spent += cost
            outstanding = Decimal(line["face"])
            for event in line["events"]:
                stamp = event["date"]
                if stamp <= line["settlement"]:
                    raise ValueError("invalid_payment_date")
                per_unit = Decimal(event["per_unit"])
                cash = dict(**identity, date=stamp, kind=event["kind"], lots=lots, amount=money(per_unit * lots))
                if stamp > today:
                    upcoming.append(cash)
                else:
                    entries.append(cash)
                    if event["kind"] != "coupon":
                        outstanding -= per_unit
            if outstanding < 0:
                raise ValueError("invalid_principal")
            if outstanding:
                position = positions.setdefault((ticker, board, isin), dict(
                    **identity, lots=0, nominal=ZERO, cost=ZERO, issuer_inn=line["issuer_inn"]))
                position["lots"] += lots
                position["nominal"] += outstanding * lots
                position["cost"] += cost

    # Due payments enter first. Eligible coupons are used before other free cash.
    entries.sort(key=lambda e: (e["date"], e["kind"] == "buy"))
    cash = capital
    for entry in entries:
        amount = entry["amount"]
        if entry["kind"] == "coupon":
            coupons += amount
            eligible = (amount * share).quantize(CENT, rounding=ROUND_DOWN)
            entry["eligible"] = eligible
            reserved += amount - eligible
            pool += eligible
        elif entry["kind"] == "buy":
            used = min(pool, -amount)
            entry["from_coupons"] = used
            reinvested += used
            pool -= used
        else:
            principal += amount
        cash += amount
        if cash < reserved:
            raise ValueError("negative_virtual_balance")
        entry["balance"] = cash
    upcoming.sort(key=lambda e: (e["date"], e["secid"], e["kind"]))
    return dict(capital=capital, cash=cash, reserved=reserved, available=cash - reserved, fees=fees,
                spent=spent, coupons=coupons, principal=principal, reinvested=reinvested, coupon_pool=pool,
                pending=pending, positions=list(positions.values()), entries=entries, upcoming=upcoming)


def coupon_gaps(state, target, at):
    if not target:
        return {}
    totals = defaultdict(Decimal)
    for event in state["upcoming"]:
        if event["kind"] == "coupon":
            totals[event["date"][:7]] += event["amount"]
    current = at.astimezone(MOSCOW).date()
    gaps = {}
    for index in range(current.year * 12 + current.month, current.year * 12 + current.month + 12):
        month = f"{index // 12:04d}-{index % 12 + 1:02d}"
        if totals[month] < target:
            gaps[month] = target - totals[month]
    return gaps


def quote(session, settings, position, at):
    key = position["secid"], position["board"]
    issue = session.get(Instrument, key)
    snap = session.get(Snapshot, key)
    if not issue or issue.isin != position["isin"] or not issue.active or not snap:
        return None
    if key[1] == "TQCB" and (not position["issuer_inn"] or issue.issuer_inn != position["issuer_inn"]):
        return None
    for kind, ttl in (("quote", settings.quote_ttl_seconds), ("spec", settings.spec_ttl_seconds)):
        stamp = session.get(SyncState, state_key(kind, *key))
        if not fresh(stamp, ttl, at) or stamp.result != "success" or aware(stamp.last_success) > at:
            return None
    try:
        moment = datetime.fromisoformat(snap.source_time or "")
    except ValueError:
        return None
    today = at.astimezone(MOSCOW).date()
    if (moment.tzinfo is None or not timedelta(0) <= at - moment <= timedelta(hours=24)
            or moment.astimezone(MOSCOW).date() != today or not day(snap.settlement_date)
            or day(snap.settlement_date) < today or snap.face_currency not in RUB or snap.settlement_currency not in RUB
            or not snap.last_price_pct or snap.last_price_pct <= 0 or snap.accrued_interest is None
            or snap.accrued_interest < 0 or not snap.nominal_on_settlement or snap.nominal_on_settlement <= 0):
        return None
    return (snap.nominal_on_settlement, snap.nominal_on_settlement * snap.last_price_pct / 100
            + snap.accrued_interest, moment.isoformat())


def mark(session, settings, state, at, quotes):
    """Reuse the same timestamp and per-unit mark in every variant of one comparison."""
    total = ZERO
    complete = not state["pending"]
    for row in state["positions"]:
        key = row["secid"], row["board"], row["isin"], row["issuer_inn"]
        if key not in quotes:
            quotes[key] = quote(session, settings, row, at)
        price = quotes[key]
        row.update(value=None, quote_at=None)
        if not price or row["nominal"] != price[0] * row["lots"]:
            complete = False
            continue
        row.update(value=money(price[1] * row["lots"]), quote_at=price[2])
        total += row["value"]
    value = state["cash"] + total if complete else None
    gain = value - state["capital"] if complete else None
    state.update(bonds=total if complete else None, value=value, gain=gain,
                 return_pct=(gain * 100 / state["capital"]).quantize(Decimal("0.0001")) if complete else None)


def exposures(state):
    totals = defaultdict(Decimal)
    for row in state["positions"]:
        if row["board"] == "TQCB":
            if not row["issuer_inn"] or row["value"] is None:
                return None
            totals[row["issuer_inn"]] += row["value"]
    return dict(totals), {}
