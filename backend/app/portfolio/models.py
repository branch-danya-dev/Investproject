from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.market.models import Base, ExactDecimal


class OfferCalendar(Base):
    """Last checked selection of visible calendar rows, independent of account sync."""
    __tablename__ = "bcs_offer_calendar"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    events: Mapped[list[dict]] = mapped_column(JSON)


class Position(Base):
    __tablename__ = "portfolio_positions"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(36))
    board: Mapped[str] = mapped_column(String(20))
    exchange: Mapped[str] = mapped_column(String(30))
    settlement: Mapped[str] = mapped_column(String(12))
    instrument_type: Mapped[str] = mapped_column(String(40))
    quantity: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    locked_buy: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    locked_sell: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    locked_buy_value: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    locked_sell_value: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    reported_average: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    source_time: Mapped[str | None] = mapped_column(String(40))


class Cash(Base):
    __tablename__ = "portfolio_cash"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    currency: Mapped[str] = mapped_column(String(12))
    exchange: Mapped[str] = mapped_column(String(30))
    settlement: Mapped[str] = mapped_column(String(12))
    amount: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    locked: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    source_time: Mapped[str | None] = mapped_column(String(40))


class Trade(Base):
    __tablename__ = "portfolio_trades"
    account_tag: Mapped[str | None] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(36))
    board: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(12))
    date: Mapped[str] = mapped_column(String(40), index=True)
    quantity: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    price_currency: Mapped[str | None] = mapped_column(String(12))
    settlement_currency: Mapped[str | None] = mapped_column(String(12))
    accrued: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    volume: Mapped[Decimal | None] = mapped_column(ExactDecimal())


class Operation(Base):
    __tablename__ = "portfolio_operations"
    account_tag: Mapped[str | None] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(40))
    date: Mapped[str] = mapped_column(String(40), index=True)
    currency: Mapped[str | None] = mapped_column(String(12))
    amount: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    ticker: Mapped[str | None] = mapped_column(String(36))


class Dataset(Base):
    __tablename__ = "portfolio_datasets"
    key: Mapped[str] = mapped_column(String(30), primary_key=True)
    last_attempt: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    coverage_start: Mapped[str | None] = mapped_column(String(40))
    coverage_end: Mapped[str | None] = mapped_column(String(40))
    result: Mapped[str] = mapped_column(String(24))
    complete: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(String(80))


class Control(Base):
    __tablename__ = "portfolio_control"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    state: Mapped[str] = mapped_column(String(20))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TradeAccess(Base):
    """One local credential and at most one short approval session per account."""
    __tablename__ = "portfolio_trade_access"
    account_tag: Mapped[str] = mapped_column(String(64), primary_key=True)
    password_hash: Mapped[str] = mapped_column(Text)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    session_digest: Mapped[str | None] = mapped_column(String(64))
    generation: Mapped[str | None] = mapped_column(String(32))
    revision: Mapped[str | None] = mapped_column(String(32))
    viewer: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TradingGate(Base):
    """Single worker heartbeat and revocable permission for this installation."""
    __tablename__ = "portfolio_trading_gate"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    epoch: Mapped[str] = mapped_column(String(32))
    account_tag: Mapped[str | None] = mapped_column(String(64))
    heartbeat: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    boards: Mapped[list[str]] = mapped_column(JSON)
    generation: Mapped[str | None] = mapped_column(String(32))
    armed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrokerOrder(Base):
    """One explicit real buy per review. Never generated from a local confirmation."""
    __tablename__ = "portfolio_broker_orders"
    review_id: Mapped[str] = mapped_column(ForeignKey("portfolio_order_reviews.id"), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(36), unique=True)
    active_slot: Mapped[int | None] = mapped_column(Integer, unique=True)
    account_tag: Mapped[str] = mapped_column(String(64), index=True)
    epoch: Mapped[str] = mapped_column(String(32))
    generation: Mapped[str] = mapped_column(String(32))
    terms: Mapped[str] = mapped_column(String(64))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    state: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(48))
    filled: Mapped[int | None] = mapped_column(Integer)
    average: Mapped[str | None] = mapped_column(String(48))
    cancel_id: Mapped[str | None] = mapped_column(String(36), unique=True)
    cancel_generation: Mapped[str | None] = mapped_column(String(32))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    events: Mapped[list[dict]] = mapped_column(JSON)


class OrderConfirmation(Base):
    """Single-use local decision. It cannot be submitted to a broker."""
    __tablename__ = "portfolio_confirmations"
    review_id: Mapped[str] = mapped_column(ForeignKey("portfolio_order_reviews.id"), primary_key=True)
    generation: Mapped[str] = mapped_column(String(32))
    terms: Mapped[str] = mapped_column(String(64))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    result: Mapped[dict] = mapped_column(JSON)


class OrderReview(Base):
    """Local review of a proposed purchase. No broker order or reserved cash."""
    __tablename__ = "portfolio_order_reviews"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_tag: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshot: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)


class VirtualPortfolio(Base):
    """Fixed strategy. Balances are derived from simulation fills, never from the BCS account."""
    __tablename__ = "virtual_portfolios"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_tag: Mapped[str] = mapped_column(String(64), index=True)
    experiment: Mapped[str] = mapped_column(String(64))
    ordinal: Mapped[int] = mapped_column(Integer)
    config: Mapped[dict] = mapped_column(JSON)
    enabled: Mapped[bool] = mapped_column(Boolean)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_check: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[dict] = mapped_column(JSON)


class Simulation(Base):
    """One explicit paper run per immutable planning snapshot. No ledger references."""
    __tablename__ = "portfolio_simulations"
    portfolio_id: Mapped[str | None] = mapped_column(String(64), index=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_tag: Mapped[str] = mapped_column(String(64), index=True)
    account_revision: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    pending: Mapped[bool] = mapped_column(Boolean, index=True)
    plan: Mapped[dict] = mapped_column(JSON)
    results: Mapped[list[dict]] = mapped_column(JSON)


class ReinvestmentPolicy(Base):
    __tablename__ = "portfolio_reinvestment_policy"
    account_tag: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(Boolean)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    baseline: Mapped[str] = mapped_column(String(64))
    settings: Mapped[dict] = mapped_column(JSON)
    rule_digest: Mapped[str | None] = mapped_column(String(64))


class SelectionLibrary(Base):
    __tablename__ = "portfolio_selection_rules"
    account_tag: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision: Mapped[str] = mapped_column(String(32))
    rules: Mapped[list[dict]] = mapped_column(JSON)


class FeeProfile(Base):
    __tablename__ = "portfolio_fee_profile"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_tag: Mapped[str] = mapped_column(String(64))
    revision: Mapped[str] = mapped_column(String(32))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    plan: Mapped[str | None] = mapped_column(String(24))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LocalAuth(Base):
    __tablename__ = "portfolio_auth"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    password_hash: Mapped[str] = mapped_column(Text)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LocalSession(Base):
    __tablename__ = "portfolio_sessions"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ConfirmedCost(Base):
    __tablename__ = "portfolio_confirmed_costs"
    position_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    quantity: Mapped[Decimal] = mapped_column(ExactDecimal())
    currency: Mapped[str] = mapped_column(String(12))
    clean_cost: Mapped[Decimal] = mapped_column(ExactDecimal())
    history_fingerprint: Mapped[str] = mapped_column(String(64))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
