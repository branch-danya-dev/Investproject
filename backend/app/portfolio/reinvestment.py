"""Rebuild one RUB planning budget from the reconciled BCS ledger. No broker writes."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import select

from app.bonds.corporate import MONEY
from app.bonds.math import CENT, ZERO
from app.bonds.payments import MOSCOW
from app.bonds.selection_rules import LABEL, StrictModel
from app.market.sync import aware
from app.portfolio.models import Cash, Dataset, Operation, Position, Trade
from app.portfolio.performance import Incomplete, confirmed_flow, instant, period, reconcile
from app.portfolio.sync import digest
from app.portfolio.view import empty_limit, fields

PERCENT = r"^[0-9]{1,3}(\.[0-9]{1,2})?$"
SOURCES = {"PayIn": "deposits", "Coupon": "coupons", "CouponPayment": "coupons",
           "Amortization": "amortizations", "Redemption": "redemptions"}


class Strategy(StrictModel):
    opening: str = Field(pattern=MONEY)
    reserve: str = Field(pattern=MONEY)
    daily_limit: str = Field(pattern=MONEY)
    purchase_limit: str = Field(pattern=MONEY)
    deposits: str = Field(pattern=PERCENT)
    coupons: str = Field(pattern=PERCENT)
    amortizations: str = Field(pattern=PERCENT)
    redemptions: str = Field(pattern=PERCENT)
    rule: str | None = Field(default=None, min_length=1, max_length=60, pattern=LABEL)
    # Existing saved strategies keep their original, inexpensive single-window behaviour.
    search_mode: Literal["all", "group"] = "group"
    monthly_target: str = Field(default="0", pattern=MONEY)

    @model_validator(mode="after")
    def check_limits(self):
        if (min(Decimal(self.daily_limit), Decimal(self.purchase_limit)) <= 0 or
                (Decimal(self.monthly_target) > 0 and not self.rule) or
                any(Decimal(getattr(self, name)) > 100 for name in set(SOURCES.values()))):
            raise ValueError("invalid_limits")
        return self


@dataclass(frozen=True)
class Event:
    at: datetime
    key: str
    kind: str
    amount: Decimal


@dataclass(frozen=True)
class Ledger:
    start: datetime
    end: datetime
    cash: Decimal
    locked: Decimal
    events: list[Event]

    def fingerprint(self, cutoff):
        # Even a corrected date must not move existing cash into the new-money bucket.
        return digest(self.start.isoformat(), [
            (e.key, e.at.isoformat(), e.kind, e.amount.as_integer_ratio())
            for e in self.events if e.at <= cutoff
        ])


def ledger_snapshot(session, settings, tag, at):
    datasets = {s.key: fields(s, "last_success result complete error coverage_start coverage_end")
                for s in session.scalars(select(Dataset))}
    start, end = period(datasets, at, settings)
    cash = list(session.scalars(select(Cash)))
    balances = [b for b in cash if not empty_limit(b)] or cash
    if len(balances) != 1 or balances[0].currency not in ("SUR", "RUB"):
        raise Incomplete("currency")
    balance = balances[0]
    if (balance.amount is None or balance.locked is None or balance.amount < 0 or
            not ZERO <= balance.locked <= balance.amount):
        raise Incomplete("locked")
    positions = []
    for pos in session.scalars(select(Position)):
        if empty_limit(pos):
            continue
        if pos.locked_buy is None or (pos.locked_buy and not balance.locked):
            raise Incomplete("locked")
        positions.append(dict(**fields(pos, "ticker board exchange settlement quantity"), currency=None))
    # M6 verifies actual quantities, complete history, currency, account and an exact cash balance.
    # No current price is needed to reconcile cash.
    reconcile(session, tag, start, end, positions,
              [fields(balance, "currency exchange settlement amount")], None)

    events = []
    for row in session.scalars(select(Operation)):
        stamp = instant(row.date)
        if start <= stamp <= end:
            flow = confirmed_flow(row)
            if flow is None:
                raise Incomplete("operations")
            events.append(Event(stamp, "op:" + row.key, row.kind, flow))
    for trade in session.scalars(select(Trade)):
        stamp = instant(trade.date)
        if start <= stamp <= end:
            buy = trade.side == "1"
            events.append(Event(stamp, "trade:" + trade.key, "Buy" if buy else "Sell",
                                -trade.volume if buy else trade.volume))
    # When times coincide apply inflows before debits, avoiding a spurious unused credit.
    events.sort(key=lambda e: (e.at, e.amount < 0, e.key))
    return Ledger(start, end, balance.amount, balance.locked, events)


def floor_money(amount):
    return max(ZERO, amount).quantize(CENT, rounding=ROUND_DOWN)


def budget(snapshot, strategy, at, previous=None):
    new_period = previous is None or not previous.enabled
    cutoff = snapshot.end if new_period else aware(previous.started_at).astimezone(MOSCOW)
    if not new_period:
        if cutoff > snapshot.end or snapshot.fingerprint(cutoff) != previous.baseline:
            raise Incomplete("baseline_changed")
        if Decimal(strategy.opening) != Decimal(previous.settings["opening"]):
            raise Incomplete("opening_changed")
    reserve = Decimal(strategy.reserve)
    spendable = floor_money(snapshot.cash - reserve - snapshot.locked)
    opening = Decimal(strategy.opening)
    if new_period and opening > spendable:
        raise Incomplete("opening_too_large")

    current = opening
    used = today_spent = ZERO
    credits = {key: dict(count=0, received=ZERO, allocated=ZERO) for key in dict.fromkeys(SOURCES.values())}
    today = at.astimezone(MOSCOW).date()
    for event in snapshot.events:
        if event.kind in ("Buy", "Commission") and event.at.astimezone(MOSCOW).date() == today:
            today_spent -= event.amount
        if event.at <= cutoff:
            continue
        if event.kind in SOURCES:
            key = SOURCES[event.kind]
            share = floor_money(event.amount * Decimal(getattr(strategy, key)) / 100)
            credits[key]["count"] += 1
            credits[key]["received"] += event.amount
            credits[key]["allocated"] += share
            current += share
        elif event.amount < 0:
            # Purchases, withdrawals and fees consume the pool first. Sales never refill it.
            debit = min(current, -event.amount)
            used += debit
            current -= debit

    # These are parallel ceilings. Do not subtract locked cash a second time from the minimum.
    daily_left = floor_money(Decimal(strategy.daily_limit) - today_spent - snapshot.locked)
    available = min(floor_money(current - snapshot.locked), spendable, daily_left)
    return dict(started_at=cutoff.isoformat(), as_of=snapshot.end.isoformat(), cash=snapshot.cash,
                locked=snapshot.locked, reserve=reserve, spendable=spendable, opening=opening,
                credits=credits, used=used, unspent=floor_money(current), today_spent=today_spent,
                daily_left=daily_left, available=available)
