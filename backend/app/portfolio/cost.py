"""Explicitly confirmed remaining clean cost from a broker statement."""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.market.sync import now
from app.market.models import Snapshot
from app.portfolio.models import Position, Trade, Operation, ConfirmedCost, Dataset, Control
from app.portfolio.sync import digest


def history_fingerprint(s, ticker):
    trades = s.scalars(select(Trade).where(Trade.ticker == ticker).order_by(Trade.key))
    operations = s.scalars(select(Operation).order_by(Operation.key))
    return digest([(r.key, r.quantity, r.price, r.volume, r.accrued, r.side) for r in trades],
                  [(r.key, r.kind, r.status, r.amount, r.currency) for r in operations])


def confirm_cost(engine, position_key, currency, clean_cost):
    if not isinstance(clean_cost, Decimal) or not clean_cost.is_finite() or clean_cost < 0:
        raise ValueError("invalid_cost")
    if not currency or len(currency) > 12 or not currency.isascii() or not currency.isalpha():
        raise ValueError("invalid_currency")
    with Session(engine) as s, s.begin():
        position = s.get(Position, position_key, with_for_update=True)
        dataset = s.get(Dataset, "positions")
        control = s.get(Control, 1)
        history_ok = all((state := s.get(Dataset, key)) and state.result == "success" for key in ("trades", "operations"))
        snap = s.get(Snapshot, (position.ticker, position.board)) if position else None
        face = ("RUB" if snap.face_currency == "SUR" else snap.face_currency) if snap else None
        if (not position or position.quantity is None or position.quantity <= 0 or not dataset or
                dataset.result != "success" or not control or control.state != "idle" or
                not history_ok or face != currency.upper()):
            raise ValueError("position_unavailable")
        cost = ConfirmedCost(position_key=position_key, quantity=position.quantity, currency=currency.upper(),
            clean_cost=clean_cost, history_fingerprint=history_fingerprint(s, position.ticker), confirmed_at=now())
        s.merge(cost)
