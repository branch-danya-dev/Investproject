"""Clean management cost by execution. Accrued interest stays in the cash ledger."""
from collections import deque
from dataclasses import dataclass
from decimal import Decimal

ZERO = Decimal(0)


@dataclass
class Lot:
    bought: str
    units: Decimal
    cost: Decimal


class BondBook:
    def __init__(self):
        self.lots = deque()
        self.units = self.cost = self.realized = ZERO
        self.entries = []

    def trade(self, fills):
        # A simultaneous sale has one total FIFO cost irrespective of fill order.
        row = fills[0]
        quantity = sum(t.quantity for t in fills)
        accrued = sum(t.accrued for t in fills)
        clean = sum(t.volume for t in fills) - accrued
        parts = []
        if row.side == "1":
            self.lots.append(Lot(row.date, quantity, clean))
            self.units += quantity
            self.cost += clean
            self.record(row.date, "buy", quantity, clean, accrued, parts, fills=len(fills))
            return
        if quantity > self.units:
            raise ValueError("opening_positions")
        left = quantity
        while left > 0:
            lot = self.lots[0]
            take = min(lot.units, left)
            # The last sale receives the entire residual, including any division remainder.
            released = lot.cost if take == lot.units else lot.cost * take / lot.units
            parts.append(dict(bought=lot.bought, quantity=take, cost=released))
            lot.units -= take
            lot.cost -= released
            if not lot.units:
                self.lots.popleft()
            left -= take
        self.units -= quantity
        self.record(row.date, "sell", quantity, clean, accrued, parts, fills=len(fills))

    def principal(self, row, before, per_unit):
        parts = []
        units = self.units
        for lot in self.lots:
            released = lot.cost if per_unit == before else lot.cost * per_unit / before
            parts.append(dict(bought=lot.bought, quantity=lot.units, cost=released))
            lot.cost -= released
        if per_unit == before:
            self.units = ZERO
            self.lots.clear()
        self.record(row.date, "redemption" if not self.units else "amortization",
                    units, row.amount, None, parts, before=before, per_unit=per_unit)

    def record(self, stamp, kind, quantity, clean, accrued, parts, **extra):
        released = result = None
        if parts:
            released = sum((p["cost"] for p in parts), ZERO)
            self.cost = self.cost - released if self.units else ZERO
            result = clean - released
            self.realized += result
        self.entries.append(dict(date=stamp, kind=kind, quantity=quantity, clean=clean, accrued=accrued,
                                 sources=parts, released=released, realized=result,
                                 remaining_quantity=self.units, remaining_cost=self.cost, **extra))
