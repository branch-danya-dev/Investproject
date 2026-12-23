"""Local owner confirmation. Use the broker statement for the remaining position."""
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import make_engine
from app.portfolio.cost import confirm_cost
from app.portfolio.models import Position


def main():
    engine = make_engine(Settings())
    try:
        with Session(engine) as s:
            rows = [r for r in s.scalars(select(Position).order_by(Position.ticker, Position.board))
                    if r.quantity is not None and r.quantity > 0 and r.board in ("TQOB", "TQCB")]
            if not rows:
                print("No open bond positions available for cost confirmation.")
                return
            for i, row in enumerate(rows, 1):
                print(i, row.ticker, row.board, row.exchange, row.settlement, row.quantity)
            choice = int(input("Position number: ")) - 1
            if not 0 <= choice < len(rows): raise ValueError()
            key = rows[choice].key
        currency = input("Statement currency: ").strip().upper()
        cost = Decimal(input("Remaining clean cost, excluding accrued interest and fees: ").strip().replace(",", "."))
        if input("Type CONFIRM if verified against the broker statement: ").strip() != "CONFIRM":
            raise SystemExit("Cancelled.")
        confirm_cost(engine, key, currency, cost)
        print("Confirmed. A change to the position or stored history invalidates this cost.")
    except (ValueError, InvalidOperation):
        raise SystemExit("Invalid input or position unavailable.") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
