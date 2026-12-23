"""Normalize broker data without retaining credentials or raw account payloads."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from contextlib import contextmanager

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.integrations.bcs.client import BrokerError
from app.portfolio.models import Position, Cash, Trade, Operation, Dataset, Control, ConfirmedCost
from app.market.sync import aware, now


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, separators=(",", ":"), default=str).encode()).hexdigest()


def number(v):
    if v is None:
        return None
    if type(v) not in (int, str, Decimal):
        raise BrokerError("invalid_number")
    try:
        n = Decimal(v)
        if not n.is_finite(): raise ValueError()
        return n
    except (ValueError, InvalidOperation):
        raise BrokerError("invalid_number") from None


def label(v, limit=40, *, optional=False):
    if optional and v in (None, ""): return None
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_.+ -]{1," + str(limit) + r"}", v):
        raise BrokerError("invalid_label")
    return v


def timestamp(v):
    if not isinstance(v, str) or len(v) > 40:
        raise BrokerError("invalid_date")
    try: datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError: raise BrokerError("invalid_date") from None
    return v


def unique(rows):
    if len({r.key for r in rows}) != len(rows):
        raise BrokerError("duplicate_records")
    return rows


def positions(rows):
    result = []
    for r in rows:
        ticker, board = label(r.get("ticker"), 36), label(r.get("classCode"), 20)
        exchange, typ = label(r.get("exchange"), 30), label(r.get("instrumentType"))
        q = r.get("quantity")
        if not isinstance(q, dict): raise BrokerError("invalid_quantity")
        term = label(q.get("type"), 12)
        result.append(Position(key=digest(ticker, board, exchange, term), ticker=ticker, board=board,
            exchange=exchange, settlement=term, instrument_type=typ, quantity=number(q.get("value")),
            locked_buy=number(r.get("lockedBuyQuantity")), locked_sell=number(r.get("lockedSellQuantity")),
            locked_buy_value=number(r.get("lockedBuyValue")), locked_sell_value=number(r.get("lockedSellValue")),
            reported_average=number(r.get("averagePrice")), source_time=timestamp(r["loadDate"]) if r.get("loadDate") else None))
    return unique(result)


def cash(rows):
    result = []
    for r in rows:
        q = r.get("quantity")
        if not isinstance(q, dict): raise BrokerError("invalid_quantity")
        currency, exchange, term = label(r.get("currencyCode"), 12), label(r.get("exchange"), 30), label(q.get("type"), 12)
        result.append(Cash(key=digest(currency, exchange, term), currency=currency, exchange=exchange,
            settlement=term, amount=number(q.get("value")), locked=number(r.get("locked")),
            source_time=timestamp(r["loadDate"]) if r.get("loadDate") else None))
    return unique(result)


def trade(r):
    if not isinstance(r.get("tradeNum"), (int, str)) or not r.get("clientCode"):
        raise BrokerError("missing_trade_identity")
    date, ticker, board, side = timestamp(r.get("tradeDateTime")), label(r.get("ticker"), 36), label(r.get("classCode"), 20), label(r.get("side"), 12)
    return Trade(key=digest(r["clientCode"], r["tradeNum"], date, ticker, board, side), ticker=ticker,
        board=board, side=side, date=date, quantity=number(r.get("tradeQuantity")),
        price=number(r.get("price")), price_currency=label(r.get("priceCurrency"), 12, optional=True),
        settlement_currency=label(r.get("settlementCurrency"), 12, optional=True),
        accrued=number(r.get("accruedCoupon")), volume=number(r.get("volume")))


def operation(r):
    if not isinstance(r.get("id"), str) or not r["id"]: raise BrokerError("missing_operation_identity")
    return Operation(key=digest(r["id"]), kind=label(r.get("type")), status=label(r.get("status")),
        date=timestamp(r.get("date")), currency=label(r.get("currency"), 12, optional=True),
        amount=number(r.get("sum")), ticker=label(r.get("ticker"), 36, optional=True))


@contextmanager
def worker_lock(engine):
    with engine.connect() as conn:
        locked = conn.execute(text("SELECT pg_try_advisory_lock(732190044)")).scalar_one()
        conn.commit()
        try: yield locked
        finally:
            if locked:
                conn.execute(text("SELECT pg_advisory_unlock(732190044)"))
                conn.commit()


def dataset(s, key, *, error=None, start=None, end=None, complete=True):
    row = s.get(Dataset, key)
    if row is None:
        row = Dataset(key=key, result="pending", complete=False)
        s.add(row)
    row.last_attempt = now()
    row.error = error
    row.result = "failed" if error else "success" if complete else "partial"
    if not error:
        row.complete = complete
        if complete:
            row.last_success = row.last_attempt
            row.coverage_start = start.isoformat() if start else None
            row.coverage_end = end.isoformat() if end else None


class PortfolioSync:
    def __init__(self, engine, settings, broker_factory):
        self.engine, self.settings, self.broker_factory = engine, settings, broker_factory

    def fail(self, keys, code):
        with Session(self.engine) as s, s.begin():
            for key in keys: dataset(s, key, error=code)

    def replace(self, model, key, rows):
        with Session(self.engine) as s, s.begin():
            if model is Position:
                quantities = {r.key: r.quantity for r in rows}
                for cost in s.scalars(select(ConfirmedCost)):
                    if cost.position_key not in quantities or quantities[cost.position_key] != cost.quantity:
                        s.delete(cost)
            s.execute(delete(model))
            s.add_all(rows)
            dataset(s, key)

    def history(self, broker, kind, start, end, *, account_tag=None):
        with Session(self.engine) as s:
            previous = s.get(Dataset, kind)
            cursor = start
            model = Trade if kind == "trades" else Operation
            # Re-fetch old unbound records once. A different account requires a separate database.
            if s.scalar(select(model.key).where(model.account_tag != account_tag).limit(1)):
                raise BrokerError("history_account_changed" if account_tag else "history_account_unverified")
            unbound = account_tag and s.scalar(select(model.key).where(model.account_tag.is_(None)).limit(1))
            if (not unbound and previous and previous.result == "success" and previous.complete
                    and previous.coverage_end and previous.coverage_start
                    and datetime.fromisoformat(previous.coverage_start) == start):
                cursor = max(start, datetime.fromisoformat(previous.coverage_end) - timedelta(days=7))
            if kind == "operations":
                # The broker can settle an old transfer after the normal overlap.
                pending = s.scalars(select(Operation.date).where(Operation.status == "InProgress"))
                for date in pending:
                    opened = aware(datetime.fromisoformat(date.replace("Z", "+00:00")))
                    cursor = min(cursor, max(start, opened - timedelta(days=1)))
        complete = True
        while cursor < end:
            stop = min(cursor + timedelta(days=90), end)
            result = broker.trades(cursor, stop) if kind == "trades" else broker.operations(cursor, stop)
            rows = unique([trade(r) if kind == "trades" else operation(r) for r in result.records])
            complete &= result.complete_pages if kind == "trades" else result.reached_empty_page
            with Session(self.engine) as s, s.begin():
                for row in rows:
                    row.account_tag = account_tag
                    s.merge(row)
            cursor = stop
        with Session(self.engine) as s, s.begin():
            dataset(s, kind, start=start, end=end, complete=complete)

    def run(self, *, account_tag=None):
        keys = ("positions", "cash", "trades", "operations", "other_assets")
        try:
            with self.broker_factory() as broker:
                broker.verify_authorization()
                try:
                    limits = broker.limits()
                except BrokerError as exc:
                    self.fail(("positions", "cash", "other_assets"), exc.code)
                else:
                    with Session(self.engine) as s, s.begin():
                        # Futures are outside the bond valuation model.
                        other = any(limits.get(k) for k in ("futureHolding", "futuresLimits"))
                        dataset(s, "other_assets", complete=not other)
                    for key, model, field, normalize in (("positions", Position, "depoLimit", positions),
                                                         ("cash", Cash, "moneyLimits", cash)):
                        try: self.replace(model, key, normalize(limits[field]))
                        except BrokerError as exc: self.fail((key,), exc.code)
                end = now()
                try:
                    start = datetime.fromisoformat(self.settings.portfolio_history_start)
                    start = start.replace(tzinfo=timezone.utc) if start.tzinfo is None else start.astimezone(timezone.utc)
                except ValueError:
                    raise BrokerError("invalid_period") from None
                if start >= end: raise BrokerError("invalid_period")
                for key in ("trades", "operations"):
                    try: self.history(broker, key, start, end, account_tag=account_tag)
                    except BrokerError as exc: self.fail((key,), exc.code)
        except BrokerError as exc:
            self.fail(keys, exc.code)


def queue_sync(engine):
    with Session(engine) as s, s.begin():
        control = s.get(Control, 1, with_for_update=True)
        if not control or control.state in ("queued", "running", "disabled"): return False
        control.state, control.requested_at = "queued", now()
        return True
