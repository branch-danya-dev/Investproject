from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.integrations.bcs.client import BrokerError, TradeHistory, OperationHistory
from app.main import create_app
from app.market.models import Base, Instrument, Issue, Snapshot, SyncState
from app.portfolio.auth import password_hash, verify_password
from app.portfolio.cost import confirm_cost
from app.portfolio.models import Position, Cash, Trade, Operation, Dataset, Control, LocalAuth, OfferCalendar
from app.portfolio.sync import PortfolioSync, positions, cash, queue_sync
from app.portfolio.view import portfolio_view, history_view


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
        ui = {"x-portfolio-request": "1"}
        assert c.get("/api/portfolio/session", headers=ui).json() == {"access": "password", "authenticated": False}
        assert c.get("/api/portfolio", headers=ui).status_code == 401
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


def test_local_access_requires_explicit_server_setting(monkeypatch):
    monkeypatch.delenv("APP_PORTFOLIO_ACCESS", raising=False)
    assert Settings().portfolio_access == "password"
    monkeypatch.setenv("APP_PORTFOLIO_ACCESS", "local")
    assert Settings().portfolio_access == "local"
    monkeypatch.setenv("APP_PORTFOLIO_ACCESS", "unknown")
    with pytest.raises(ValidationError):
        Settings()


def test_offer_calendar_is_only_returned_with_private_access(db, settings):
    with Session(db) as session, session.begin():
        session.add(OfferCalendar(id=1, checked_at=datetime.now(timezone.utc), events=[{"isin": "XX0000000002"}]))
    local = settings.model_copy(update={"portfolio_access": "local"})
    with TestClient(create_app(local, db), base_url="http://127.0.0.1:8080") as c:
        assert c.get("/api/portfolio").status_code == 401
        ui = {"x-portfolio-request": "1", "sec-fetch-site": "same-origin"}
        res = c.get("/api/portfolio", headers=ui)
        assert res.headers["cache-control"] == "no-store"
        assert res.json()["bcs_calendar"]["events"] == [{"isin": "XX0000000002"}]
        assert "XX0000000002" not in c.get("/api/market/instruments").text


def test_local_access_without_password_or_session(db, settings):
    base = "http://127.0.0.1:8080"
    local = settings.model_copy(update={"portfolio_access": "local"})
    ui = {"x-portfolio-request": "1", "sec-fetch-site": "same-origin"}
    write = {**ui, "origin": base}
    with TestClient(create_app(local, db), base_url=base) as c:
        assert c.get("/api/portfolio/session", headers=ui).json() == {"access": "local", "authenticated": True}
        for path in ("/api/portfolio", "/api/portfolio/history"):
            assert c.get(path).status_code == 401
            result = c.get(path, headers=ui)
            assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert c.post("/api/portfolio/login", headers=write).status_code == 403
        assert c.post("/api/portfolio/logout", headers=write).status_code == 403
        assert c.post("/api/portfolio/sync", headers=ui).status_code == 403
        assert c.post("/api/portfolio/sync", headers={"origin": base}).status_code == 401
        assert c.post("/api/portfolio/sync", headers=write).json()["queued"]
        assert not c.cookies
    with TestClient(create_app(settings, db), base_url=base) as c:
        assert c.get("/api/portfolio/history", headers=ui).status_code == 401
        assert c.post("/api/portfolio/sync", headers=write).status_code == 401


def test_local_access_blocks_other_origins(db, settings):
    local = settings.model_copy(update={"portfolio_access": "local"})
    with TestClient(create_app(local, db), base_url="http://localhost:8080") as c:
        for header in ({"host": "evil.example"}, {"host": "localhost:8080/other"},
                       {"host": "127.0.0.1:65536"}, {"origin": "http://localhost:9999"},
                       {"origin": "null"}, {"origin": "https://evil.example"},
                       {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"}):
            headers = {"x-portfolio-request": "1", "origin": "http://localhost:8080", **header}
            assert c.get("/api/portfolio", headers=headers).status_code == 403
            assert c.get("/api/portfolio/history", headers=headers).status_code == 403
            assert c.post("/api/portfolio/sync", headers=headers).status_code == 403
        preflight = c.options("/api/portfolio", headers={"origin": "https://evil.example",
                              "access-control-request-method": "GET",
                              "access-control-request-headers": "x-portfolio-request"})
        assert "access-control-allow-origin" not in preflight.headers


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


def closed_limit():
    return {**position(), "instrumentType": "STOCK", "classCode": "TQBR",
            "quantity": {"type": "T1", "value": "0.00"}, "lockedBuyQuantity": 0,
            "lockedSellQuantity": 0, "lockedBuyValue": 0, "lockedSellValue": 0}


def test_cash_only_account_ignores_zero_limits_but_preserves_source(db, settings):
    broker = Broker()
    empty = dict(currencyCode="USD", exchange="SPB", quantity={"type": "T2", "value": 0}, locked=0)
    broker.limits = lambda: {"depoLimit": [closed_limit()], "moneyLimits": [balance(), empty]}
    sync = PortfolioSync(db, settings, lambda: nullcontext(broker))
    sync.run()
    sync.run()
    with Session(db) as s:
        assert len(list(s.scalars(select(Position)))) == 1
        assert len(list(s.scalars(select(Cash)))) == 2
    view = portfolio_view(db, settings)
    assert view["positions"] == [] and len(view["cash"]) == 1
    assert view["total"] == view["cash_total"] == Decimal("100.25")
    assert view["currency"] == view["cash_currency"] == "RUB"
    assert view["cash"][0]["locked"] == Decimal("10")
    assert view["bonds_total"] == Decimal(0) and view["profit"] is None
    sync.fail(("positions",), "network_error")
    view = portfolio_view(db, settings)
    assert view["total"] is None and view["bonds_total"] is None
    assert view["cash_total"] == Decimal("100.25")


@pytest.mark.parametrize("change", [
    {"lockedBuyQuantity": 2}, {"lockedSellValue": 5}, {"lockedSellQuantity": None},
    {"quantity": {"type": "T1", "value": None}}, {"quantity": {"type": "T1", "value": -1}},
])
def test_zero_filter_keeps_unknown_negative_and_blocked_instruments(db, settings, change):
    broker = Broker()
    broker.limits = lambda: {"depoLimit": [{**closed_limit(), **change}], "moneyLimits": [balance()]}
    PortfolioSync(db, settings, lambda: nullcontext(broker)).run()
    v = portfolio_view(db, settings)
    assert len(v["positions"]) == 1 and v["total"] is None


@pytest.mark.parametrize("value,locked", [(0, None), (0, 3), (None, 0), (1, 0), (-1, 0)])
def test_foreign_cash_with_uncertainty_or_exposure_blocks_total(db, settings, value, locked):
    broker = Broker()
    other = {**balance(), "currencyCode": "USD", "quantity": {"type": "T1", "value": value}, "locked": locked}
    broker.limits = lambda: {"depoLimit": [], "moneyLimits": [balance(), other]}
    PortfolioSync(db, settings, lambda: nullcontext(broker)).run()
    v = portfolio_view(db, settings)
    assert len(v["cash"]) == 2 and v["total"] is None and v["cash_total"] is None


def test_same_currency_across_settlement_terms_is_not_summed(db, settings):
    broker = Broker()
    second = {**balance(), "quantity": {"type": "T2", "value": "100.25"}}
    broker.limits = lambda: {"depoLimit": [], "moneyLimits": [balance(), second]}
    PortfolioSync(db, settings, lambda: nullcontext(broker)).run()
    v = portfolio_view(db, settings)
    assert len(v["cash"]) == 2 and v["total"] is None and v["cash_total"] is None


def test_zero_cash_and_unknown_cash_are_distinct(db, settings):
    broker = Broker()
    sync = PortfolioSync(db, settings, lambda: nullcontext(broker))
    for value, expected in ((None, None), ("0", Decimal(0))):
        cash_row = {**balance(), "quantity": {"type": "T1", "value": value}, "locked": 0}
        broker.limits = lambda: {"depoLimit": [], "moneyLimits": [cash_row]}
        sync.run()
        v = portfolio_view(db, settings)
        assert v["cash_total"] == v["total"] == expected


def test_flow_direction_preserves_raw_amount_and_pending_status(db):
    examples = [("PayIn", "InProgress", 90, None), ("PayOut", "Approved", 30, -30),
                ("Commission", "Approved", 2, -2), ("Commission", "Approved", -1, -1),
                ("PayIn", "Approved", 12, 12), ("Dividend", "Approved", 8, 8),
                ("Unknown", "Approved", 5, None), ("PayIn", "Approved", None, None)]
    with Session(db) as s, s.begin():
        for i, (kind, status, value, _) in enumerate(examples):
            s.add(Operation(key=str(i), kind=kind, status=status, amount=value, currency="RUB", date="2026-01-26"))
    result = history_view(db, "operations", 0, 50)
    assert [(r["amount"], r["confirmed_flow"]) for r in result["items"]] == [
        (v, flow) for _, _, v, flow in examples]


def test_old_pending_deposit_is_rechecked_and_settled_once(db, settings):
    broker = Broker()
    sync = PortfolioSync(db, settings, lambda: nullcontext(broker))
    start = datetime(2026, 2, 1, tzinfo=timezone.utc)
    pending = dict(id="transfer", type="PayIn", sum="20", currency="RUB",
                   date="2026-02-02T00:00:00Z", status="InProgress")
    broker.operations = lambda a, b: OperationHistory([pending], 2, "empty_page")
    sync.history(broker, "operations", start, datetime(2026, 3, 10, tzinfo=timezone.utc))
    def settled(a, b):
        assert a <= datetime(2026, 2, 2, tzinfo=timezone.utc)
        return OperationHistory([{**pending, "status": "Approved"}], 2, "empty_page")
    broker.operations = settled
    sync.history(broker, "operations", start, datetime(2026, 3, 11, tzinfo=timezone.utc))
    result = history_view(db, "operations", 0, 10)
    assert result["count"] == 1
    assert result["items"][0]["confirmed_flow"] == Decimal(20)


def test_deposit_settlement_across_history_outage_and_restart(tmp_path, settings, monkeypatch):
    """The broker's cash snapshot can update before the operation history recovers."""
    url = f"sqlite:///{tmp_path / 'portfolio.sqlite'}"
    clock = datetime(2026, 2, 5, tzinfo=timezone.utc)
    monkeypatch.setattr("app.portfolio.sync.now", lambda: clock)
    broker = Broker()
    broker.trades = lambda a, b: TradeHistory([], 0, True)
    transfer = dict(id="synthetic-transfer", type="PayIn", currency="RUB", sum="25.75",
                    date="2026-02-04T10:00:00Z", status="InProgress")
    broker.operations = lambda a, b: OperationHistory([transfer], 2, "empty_page")
    cash_row = balance()
    broker.limits = lambda: {"depoLimit": [], "moneyLimits": [cash_row]}

    def history_unavailable(a, b):
        raise BrokerError("broker_unavailable")

    engine = create_engine(url)
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session, session.begin():
            session.add(Control(id=1, state="idle"))
        sync = PortfolioSync(engine, settings, lambda: nullcontext(broker))
        sync.run()
        before = portfolio_view(engine, settings)
        assert before["total"] == Decimal("100.25")
        previous = history_view(engine, "operations", 0, 10)
        assert previous["count"] == 1 and previous["items"][0]["confirmed_flow"] is None

        clock = datetime(2026, 2, 6, tzinfo=timezone.utc)
        cash_row["quantity"]["value"] = "126.00"
        broker.operations = history_unavailable
        sync.run()
        partial = portfolio_view(engine, settings)
        assert partial["cash_total"] == partial["total"] == Decimal("126.00")
        assert partial["datasets"]["operations"]["result"] == "failed"
        assert partial["datasets"]["operations"]["last_attempt"] > before["datasets"]["operations"]["last_success"]
        assert (partial["datasets"]["operations"]["last_success"] ==
                before["datasets"]["operations"]["last_success"])
        assert history_view(engine, "operations", 0, 10) == previous
    finally:
        engine.dispose()

    engine = create_engine(url)
    try:
        assert history_view(engine, "operations", 0, 10) == previous
        assert portfolio_view(engine, settings)["total"] == Decimal("126.00")
        clock = datetime(2026, 2, 7, tzinfo=timezone.utc)
        broker.operations = lambda a, b: OperationHistory([{**transfer, "status": "Approved"}], 2, "empty_page")
        restarted = PortfolioSync(engine, settings, lambda: nullcontext(broker))
        for _ in range(2):
            restarted.run()
            view = portfolio_view(engine, settings)
            assert view["datasets"]["operations"]["result"] == "success"
            assert view["cash_total"] == view["total"] == Decimal("126.00")
            assert view["cash"][0]["locked"] == Decimal("10")
            history = history_view(engine, "operations", 0, 10)
            assert history["count"] == 1
            assert history["items"][0]["confirmed_flow"] == Decimal("25.75")
    finally:
        engine.dispose()


def test_closed_bond_is_not_refreshed_as_an_open_position(db, settings, monkeypatch):
    from app.portfolio import worker
    broker = Broker()
    broker.limits = lambda: {"depoLimit": [{**closed_limit(), "classCode": "TQOB"}],
                             "moneyLimits": [balance()]}
    PortfolioSync(db, settings, lambda: nullcontext(broker)).run()
    monkeypatch.setattr(worker.Synchronizer, "registry", lambda self: pytest.fail("unused registry request"))
    monkeypatch.setattr(worker.Synchronizer, "instrument", lambda *args: pytest.fail("closed instrument"))
    worker.refresh_owned_market(db, settings)


def test_history_api_preserves_execution_precision_and_hides_internal_keys(db, settings):
    broker = Broker()
    original = broker.trades
    def split(a, b):
        source = original(a, b).records[0]
        return TradeHistory([{**source, "orderNum": 42, "tradeNum": i, "price": "12.345"}
                             for i in (101, 102)], 2, True)
    broker.trades = split
    sync = PortfolioSync(db, settings, lambda: nullcontext(broker))
    sync.run()
    sync.run()
    with Session(db) as s, s.begin():
        s.add(LocalAuth(id=1, password_hash=password_hash("long local password"), failures=0))
    with TestClient(create_app(settings, db), base_url="http://localhost") as client:
        path = "/api/portfolio/history?kind=trades"
        assert client.get(path).status_code == 401
        assert client.post("/api/portfolio/login", headers={"origin": "http://localhost"},
                           json={"password": "long local password"}).status_code == 200
        data = client.get(path).json()
        assert data["count"] == len(data["items"]) == 2
        for item in data["items"]:
            assert item["price"] == "12.345" and item["quantity"] == "3"
            assert not {"clientCode", "key", "orderNum", "tradeNum"}.intersection(item)
        assert client.get("/api/portfolio/history").json()["items"][0]["confirmed_flow"] == "12.34"

def test_forecast_runs_without_a_plan_and_separates_principal(db, settings):
    from datetime import date, timedelta
    from app.market.models import ScheduleEvent
    from app.market.sync import now
    from app.bonds.payments import MOSCOW
    from app.portfolio.forecast import forecast, Scenario

    PortfolioSync(db, settings, lambda: nullcontext(Broker())).run()
    today = now().astimezone(MOSCOW).date()
    first = date(today.year + (today.month == 12), today.month % 12 + 1, 5)
    last = first + timedelta(days=35)
    key = dict(secid="SU26238RMFS4", board="TQOB")
    with Session(db) as s, s.begin():
        s.add(Issue(isin=key["secid"], name="Bond"))
        s.add(Instrument(**key, isin=key["secid"], name="Bond", seen_at=now()))
        s.add(Snapshot(**key, nominal_on_settlement=1000, nominal=1000, trading_status="N",
                       maturity_date=last.isoformat(), face_currency="RUB", settlement_currency="RUB",
                       accrued_interest=2, last_price_pct=100, exchange_yield_pct=8,
                       source="MOEX", source_time=now().isoformat()))
        for kind in ("spec", "quote", "schedule"):
            s.add(SyncState(key=f"{kind}:SU26238RMFS4:TQOB", source="MOEX", result="success",
                            last_success=now(), incomplete=False))
        for i, (stamp, kind, value) in enumerate([(first, "coupon", 10), (first, "amortization", 200),
                                                 (last, "coupon", 8), (last, "redemption", 800)]):
            s.add(ScheduleEvent(**key, event_key=str(i), kind=kind, event_date=stamp.isoformat(),
                                raw={}, amount=value, currency="RUB"))
    view = portfolio_view(db, settings)
    assert view["free"] == Decimal("90.25") and view["locked"] == 10
    assert view["market"]["active"] is False
    assert view["positions"][0]["yield_pct"] == 8
    scenario = Scenario(monthly="0", reinvest="0", years=5, annual="0")
    result = forecast(db, settings, scenario)
    assert result["reason"] is None
    months = result["months"]
    assert len(months) == 60 and months[1]["month"] == first.isoformat()[:7]
    assert months[1]["before"] == dict(coupon=30, amortization=600, redemption=0, total=630)
    assert months[2]["before"]["redemption"] == 2400
    assert months[-1]["base"] == months[-1]["scenario"] == Decimal("3154.25")
    assert forecast(db, settings, scenario.model_copy(update={"reinvest": "50"}))["reason"] == "fee"
    reinvest = scenario.model_copy(update={"reinvest": "100", "annual": "12", "fee": "0"})
    path = forecast(db, settings, reinvest)["months"]
    assert path[1]["invested"] == 630 and path[1]["interest"] == 0
    assert path[2]["interest"] == Decimal("6.30") and path[2]["scenario"] == Decimal("3160.55")
    assert path[2]["invested"] == Decimal("3060.30")
    assert path[3]["interest"] == Decimal("36.90")
    with Session(db) as s, s.begin():
        s.get(Snapshot, (key["secid"], key["board"])).source_time = (now() - timedelta(minutes=6)).isoformat()
        s.scalar(select(Cash)).locked = None
    stale = portfolio_view(db, settings)
    assert stale["market"] is None and stale["locked"] is stale["free"] is None
    assert forecast(db, settings, scenario)["reason"] == "valuation"
    with Session(db) as s, s.begin():
        s.get(ScheduleEvent, ("SU26238RMFS4", "TQOB", "0")).amount = None
    result = forecast(db, settings, scenario)
    assert result["reason"] == "schedule" and result["months"][1]["before"]["coupon"] is None
    assert result["months"][1]["before"]["amortization"] == 600
    assert "scenario" not in result["months"][1]
    with Session(db) as s, s.begin():
        s.get(Dataset, "positions").last_success = now() - timedelta(days=1)
    assert not forecast(db, settings, scenario)["months"]


def test_forecast_cash_contributions_fee_reinvestment_and_auth(db, settings):
    from app.market.sync import now
    with Session(db) as s, s.begin():
        for key in ("positions", "cash", "other_assets"):
            s.add(Dataset(key=key, result="success", last_success=now(), complete=True))
        s.add(Cash(key="R", currency="RUB", amount=100, locked=0, exchange="MOEX", settlement="T1"))
    path = "/api/portfolio/forecast"
    body = dict(monthly="202", annual="12", years=1, reinvest="50", fee="1")
    origin = "http://127.0.0.1:8080"
    with TestClient(create_app(settings, db), base_url=origin, headers={"origin": origin}) as c:
        assert c.post(path, json=body).status_code == 401
    with TestClient(create_app(settings.model_copy(update={"portfolio_access": "local"}), db),
                    base_url=origin, headers={"origin": origin, "X-Portfolio-Request": "1"}) as c:
        assert c.post(path, json=body, headers={"origin": "http://evil.example"}).status_code == 403
        for changes in ({"years": 6}, {"monthly": "-100"}, {"annual": "NaN"}, {"reinvest": "100.01"},
                        {"fee": 0.1}, {"send": True}):
            assert c.post(path, json=body | changes).status_code == 422
        months = c.post(path, json=body).json()["months"]
        assert len(months) == 12 and months[0]["invested"] == "100.00"
        assert months[0]["scenario"] == "301.00" and months[1]["interest"] == "1.00"
        assert months[1]["scenario"] == "503.00" and months[1]["fees"] == "2.00"
        assert months[-1]["deposits"] == "2424" and months[-1]["base"] == "100.00"
        assert c.get("/api/portfolio").json()["total"] == "100"
