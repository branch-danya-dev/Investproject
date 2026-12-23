from datetime import datetime
from decimal import Decimal

from sqlalchemy import (Boolean, DateTime, ForeignKey, ForeignKeyConstraint, Integer,
                        Numeric, String, Text, JSON)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class ExactDecimal(TypeDecorator):
    """Unbounded PostgreSQL NUMERIC, decimal text in SQLite tests."""
    impl = Numeric
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(String() if dialect.name == "sqlite" else Numeric())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        value = Decimal(value)
        if not value.is_finite():
            raise ValueError("non-finite decimal")
        return str(value) if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):
        return None if value is None else Decimal(value)


class Base(DeclarativeBase):
    pass


class Issue(Base):
    __tablename__ = "bond_issues"
    isin: Mapped[str] = mapped_column(String(12), primary_key=True)
    name: Mapped[str] = mapped_column(Text)


class Instrument(Base):
    __tablename__ = "bond_instruments"
    secid: Mapped[str] = mapped_column(String(36), primary_key=True)
    board: Mapped[str] = mapped_column(String(4), primary_key=True)
    isin: Mapped[str] = mapped_column(ForeignKey("bond_issues.isin"), index=True)
    name: Mapped[str] = mapped_column(Text)
    active: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    bond_type: Mapped[str | None] = mapped_column(Text)
    registry_maturity: Mapped[str | None] = mapped_column(String(10))
    registry_currency: Mapped[str | None] = mapped_column(String(12))
    issuer_inn: Mapped[str | None] = mapped_column(String(10), index=True)
    issuer_name: Mapped[str | None] = mapped_column(Text)
    security_type: Mapped[str | None] = mapped_column(String(48))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Snapshot(Base):
    __tablename__ = "bond_snapshots"
    __table_args__ = (ForeignKeyConstraint(["secid", "board"], ["bond_instruments.secid", "bond_instruments.board"]),)
    secid: Mapped[str] = mapped_column(String(36), primary_key=True)
    board: Mapped[str] = mapped_column(String(4), primary_key=True)
    nominal: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    nominal_on_settlement: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    settlement_date: Mapped[str | None] = mapped_column(String(10))
    trading_status: Mapped[str | None] = mapped_column(String(16))
    face_currency: Mapped[str | None] = mapped_column(String(12))
    settlement_currency: Mapped[str | None] = mapped_column(String(12))
    accrued_interest: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    lot_size: Mapped[int | None] = mapped_column(Integer)
    min_price_step: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    last_price_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    exchange_yield_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    coupon_percent: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    coupon_amount: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    next_coupon: Mapped[str | None] = mapped_column(String(10))
    maturity_date: Mapped[str | None] = mapped_column(String(10))
    offer_date: Mapped[str | None] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(40))
    source_time: Mapped[str | None] = mapped_column(String(40))


class AskSnapshot(Base):
    """One bounded public book per instrument. No budgets, credentials or account data."""
    __tablename__ = "bond_ask_snapshots"
    __table_args__ = (ForeignKeyConstraint(["secid", "board"], ["bond_instruments.secid", "bond_instruments.board"]),)
    secid: Mapped[str] = mapped_column(String(36), primary_key=True)
    board: Mapped[str] = mapped_column(String(4), primary_key=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    asks: Mapped[list | None] = mapped_column(JSON)
    bids: Mapped[list | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(40))


class ScheduleEvent(Base):
    __tablename__ = "bond_schedule_events"
    __table_args__ = (ForeignKeyConstraint(["secid", "board"], ["bond_instruments.secid", "bond_instruments.board"]),)
    secid: Mapped[str] = mapped_column(String(36), primary_key=True)
    board: Mapped[str] = mapped_column(String(4), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    event_date: Mapped[str | None] = mapped_column(String(10))
    amount: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    currency: Mapped[str | None] = mapped_column(String(12))
    raw: Mapped[dict] = mapped_column(JSON)


class QuoteSample(Base):
    __tablename__ = "bond_quote_samples"
    __table_args__ = (ForeignKeyConstraint(["secid", "board"], ["bond_instruments.secid", "bond_instruments.board"]),)
    secid: Mapped[str] = mapped_column(String(36), primary_key=True)
    board: Mapped[str] = mapped_column(String(4), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    yield_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    source: Mapped[str] = mapped_column(String(40))
    source_time: Mapped[str | None] = mapped_column(String(40))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SyncState(Base):
    __tablename__ = "market_sync_states"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    source: Mapped[str] = mapped_column(String(40))
    last_success: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_time: Mapped[str | None] = mapped_column(String(40))
    last_attempt: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str] = mapped_column(String(24))
    error: Mapped[str | None] = mapped_column(String(80))
    incomplete: Mapped[bool] = mapped_column(Boolean, default=False)
