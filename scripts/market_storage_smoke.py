"""PostgreSQL-only migration/storage check. All synthetic rows roll back."""
from decimal import Decimal

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import make_engine, database_ready, expected_heads
from app.market.models import Snapshot, Instrument
from app.market.sync import store_registry, sync_lock, Synchronizer


def main():
    engine = make_engine(Settings())
    assert engine.dialect.name == "postgresql"
    assert database_ready(engine, expected_heads())
    assert {"bond_issues", "bond_instruments", "bond_snapshots", "bond_schedule_events",
            "bond_quote_samples", "market_sync_states"} <= set(inspect(engine).get_table_names())
    with sync_lock(engine) as first:
        assert first
        with sync_lock(engine) as second:
            assert not second
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            with Session(bind=conn, join_transaction_mode="create_savepoint") as s:
                entry = dict(secid="TESTM32", board="TQOB", isin="XX0000000001", name="Synthetic", active=True)
                boards = {"TQOB": ([entry], True)}
                store_registry(s, boards)
                s.commit()
                store_registry(s, boards)
                s.commit()
                s.add(Snapshot(secid="TESTM32", board="TQOB", source="test",
                               nominal=Decimal("123.000000000000000001")))
                s.commit()
                assert s.get(Snapshot, ("TESTM32", "TQOB")).nominal == Decimal("123.000000000000000001")
                assert len(list(s.scalars(select(Instrument).where(Instrument.secid == "TESTM32")))) == 1
        finally:
            transaction.rollback()
    engine.dispose()
    print("PASS PostgreSQL migrations, decimal precision, idempotency, advisory lock")


if __name__ == "__main__":
    main()
