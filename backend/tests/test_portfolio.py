from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.integrations.bcs.client import BrokerError, TradeHistory, OperationHistory
from app.main import create_app
from app.market.models import Base, Instrument, Issue, Snapshot, SyncState
from app.portfolio.auth import password_hash, verify_password
from app.portfolio.cost import confirm_cost
from app.portfolio.models import Position, Cash, Trade, Operation, Dataset, Control, LocalAuth
from app.portfolio.sync import PortfolioSync, positions, cash, queue_sync
from app.portfolio.view import portfolio_view


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as s, s.begin():
        s.add(Control(id=1, state="idle"))
    yield engine
    engine.dispose()


@pytest.fixture
def settings():
    return Settings(database_url="sqlite://", portfolio_history_start="2026-01-26T00:00:00")


def position():
    return dict(ticker="SU26238RMFS4", classCode="TQOB", exchange="MOEX",
                instrumentType="Bond", quantity={"type": "T1", "value": "3"}, averagePrice="99.2")


def balance():
    return dict(currencyCode="RUB", exchange="MOEX", quantity={"type": "T1", "value": "100.25"}, locked="10")


class Broker:
    def __init__(self):
        self.fail_cash = False

    def verify_authorization(self): pass

    def limits(self):
        return {"depoLimit": [position()], "moneyLimits": [balance()]}

    def trades(self, start, end):
        return TradeHistory([dict(clientCode="private", tradeNum=123, tradeDateTime="2026-02-01T10:00:00Z",
            ticker="SU26238RMFS4", classCode="TQOB", side="1", tradeQuantity=3,
            price="99.2", priceCurrency="PCT", volume="2976")], 1, True)

    def operations(self, start, end):
        return OperationHistory([dict(id="private-id", type="Coupon", status="Approved",
            date="2026-02-01T10:00:00Z", currency="RUB", sum="12.34")], 2, "empty_page")


def test_idempotent_sync_and_partial_failure(db, settings):
    broker = Broker()
    sync = PortfolioSync(db, settings, lambda: nullcontext(broker))
    sync.run()
    sync.run()
    with Session(db) as s:
        assert len(list(s.scalars(select(Position)))) == 1
        assert len(list(s.scalars(select(Cash)))) == 1
        assert len(list(s.scalars(select(Trade)))) == 1
        assert len(list(s.scalars(select(Operation)))) == 1
        assert s.get(Dataset, "operations").complete
    def unavailable(): raise BrokerError("broker_unavailable")
    broker.limits = unavailable
    sync.run()
    with Session(db) as s:
        assert len(list(s.scalars(select(Position)))) == 1
        assert s.get(Dataset, "positions").result == "failed"
        assert s.get(Dataset, "positions").last_success is not None
    assert portfolio_view(db, settings)["total"] is None


def test_distinct_settlements_and_invalid_duplicates():
    p = position()
    q = {**p, "quantity": {"type": "T0", "value": "2"}}
    assert len(positions([p, q])) == 2
    with pytest.raises(BrokerError, match="duplicate_records"): positions([p, p])
    with pytest.raises(BrokerError, match="invalid_number"): cash([{**balance(), "locked": "NaN"}])


def test_decimal_valuation_and_unconfirmed_fields(db, settings):
    broker = Broker()
    PortfolioSync(db, settings, lambda: nullcontext(broker)).run()
    from app.market.sync import now
    with Session(db) as s, s.begin():
        s.add(Issue(isin="SU26238RMFS4", name="Bond"))
        s.add(Instrument(secid="SU26238RMFS4", board="TQOB", isin="SU26238RMFS4", name="Bond", seen_at=now()))
        s.add(Snapshot(secid="SU26238RMFS4", board="TQOB", nominal_on_settlement=Decimal("1000"),
            face_currency="RUB", settlement_currency="RUB", accrued_interest=Decimal("2.11"),
            last_price_pct=Decimal("99.25"), source="MOEX", source_time=now().isoformat()))
        for kind in ("spec", "quote"):
            s.add(SyncState(key=f"{kind}:SU26238RMFS4:TQOB", source="MOEX", result="success",
                            last_success=now(), incomplete=False))
    v = portfolio_view(db, settings)
    assert v["positions"][0]["clean_value"] == Decimal("2977.50")
    assert v["positions"][0]["accrued"] == Decimal("6.33")
    assert v["total"] == Decimal("3084.08")
    assert v["coupons"] == {"RUB": Decimal("12.34")}
    assert v["profit"] is None and v["positions"][0]["acquisition_price"] is None
    with Session(db) as s, s.begin():
        s.add(Cash(key="other", currency="USD", exchange="MOEX", settlement="T1", amount=Decimal(1)))
    assert portfolio_view(db, settings)["total"] is None


def test_authentication_and_csrf(db, settings):
    encoded = password_hash("long local password")
    assert verify_password("long local password", encoded)
    assert not verify_password("wrong", encoded)
    with Session(db) as s, s.begin():
        s.add(LocalAuth(id=1, password_hash=encoded, failures=0))
    with TestClient(create_app(settings, db), base_url="http://localhost:8080") as c:
        assert c.get("/api/portfolio").status_code == 401
        assert c.get("/api/portfolio/session", headers={"host": "evil.example"}).status_code == 403
        assert c.post("/api/portfolio/login", json={"password": "long local password"}).status_code == 403
        origin = {"origin": "http://localhost:8080"}
        r = c.post("/api/portfolio/login", headers=origin, json={"password": "long local password"})
        assert r.status_code == 200 and "HttpOnly" in r.headers["set-cookie"]
        assert c.get("/api/portfolio").status_code == 200
        assert c.post("/api/portfolio/sync", headers={"origin": "http://evil.example"}).status_code == 403
        assert c.post("/api/portfolio/sync", headers=origin).json()["queued"]
        assert not queue_sync(db)
        assert c.post("/api/portfolio/logout", headers=origin).status_code == 200
        assert c.get("/api/portfolio").status_code == 401


def test_failed_passwords_lock_account(db, settings):
    with Session(db) as s, s.begin():
        s.add(LocalAuth(id=1, password_hash=password_hash("long local password"), failures=0))
    with TestClient(create_app(settings, db), base_url="http://localhost") as c:
        for _ in range(5):
            assert c.post("/api/portfolio/login", headers={"origin": "http://localhost"},
                          json={"password": "wrong"}).status_code == 401
        assert c.post("/api/portfolio/login", headers={"origin": "http://localhost"},
                      json={"password": "long local password"}).status_code == 429


def test_partial_history_and_unsupported_assets(db, settings):
    broker = Broker()
    original_limits = broker.limits
    broker.limits = lambda: {**original_limits(), "futureHolding": [{"present": True}]}
    original_operations = broker.operations
    broker.operations = lambda a, b: OperationHistory(original_operations(a, b).records, 10, "page_limit")
    sync = PortfolioSync(db, settings, lambda: nullcontext(broker))
    sync.run()
    with Session(db) as s:
        assert s.get(Dataset, "operations").result == "partial"
        assert s.get(Dataset, "other_assets").result == "partial"
        assert len(list(s.scalars(select(Operation)))) == 1
    assert portfolio_view(db, settings)["coupons"] is None


def test_only_approved_explicit_coupons_count(db, settings):
    broker = Broker()
    sync = PortfolioSync(db, settings, lambda: nullcontext(broker))
    sync.run()
    with Session(db) as s, s.begin():
        s.add(Operation(key="dividend", kind="Dividend", status="Approved", date="2026-02-01",
                        currency="RUB", amount=Decimal("100")))
        s.add(Operation(key="pending", kind="Coupon", status="InProgress", date="2026-02-01",
                        currency="RUB", amount=Decimal("100")))
    assert portfolio_view(db, settings)["coupons"] == {"RUB": Decimal("12.34")}


def test_confirmed_cost_and_invalidation(db, settings):
    from app.market.sync import now
    broker = Broker()
    sync = PortfolioSync(db, settings, lambda: nullcontext(broker))
    sync.run()
    with Session(db) as s, s.begin():
        s.add(Issue(isin="SU26238RMFS4", name="Bond"))
        s.add(Instrument(secid="SU26238RMFS4", board="TQOB", isin="SU26238RMFS4", name="Bond", seen_at=now()))
        s.add(Snapshot(secid="SU26238RMFS4", board="TQOB", nominal_on_settlement=Decimal(1000),
            face_currency="RUB", settlement_currency="RUB", accrued_interest=Decimal(2),
            last_price_pct=Decimal(99), source="MOEX", source_time=now().isoformat()))
        for kind in ("spec", "quote"):
            s.add(SyncState(key=f"{kind}:SU26238RMFS4:TQOB", source="MOEX", result="success",
                            last_success=now(), incomplete=False))
    with Session(db) as s: key = s.scalar(select(Position.key))
    with pytest.raises(ValueError): confirm_cost(db, key, "USD", Decimal(2900))
    confirm_cost(db, key, "RUB", Decimal(2900))
    view = portfolio_view(db, settings)
    assert view["positions"][0]["acquisition_price"] == Decimal(2900) / Decimal(3)
    assert view["profit"] == Decimal(70)
    with Session(db) as s, s.begin():
        s.add(Operation(key="new", kind="PayIn", status="Approved", date="2026-03-01",
                        currency="RUB", amount=Decimal(10)))
    assert portfolio_view(db, settings)["profit"] is None
    confirm_cost(db, key, "RUB", Decimal(2900))
    broker.limits = lambda: {"depoLimit": [{**position(), "quantity": {"type": "T1", "value": "4"}}],
                             "moneyLimits": [balance()]}
    sync.run()
    with Session(db) as s:
        from app.portfolio.models import ConfirmedCost
        assert s.get(ConfirmedCost, key) is None
