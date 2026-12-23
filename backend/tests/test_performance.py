"""Synthetic histories. No broker account, credentials or market network required."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.integrations.bcs.client import BrokerError, OperationHistory, TradeHistory
from app.main import create_app
from app.market.models import Base, Instrument, Issue, ScheduleEvent, Snapshot, SyncState
from app.portfolio.cost import confirm_cost
from app.portfolio.models import Cash, Control, Dataset, FeeProfile, Operation, Position, Trade
from app.portfolio.sync import PortfolioSync
from app.portfolio.view import portfolio_view

AT = datetime(2026, 4, 21, 12, tzinfo=timezone.utc)
START = AT - timedelta(days=40)
TAG = "private-test-scope"
KEY = ("TEST", "TQCB")
CONFIG = Settings(database_url="sqlite://", portfolio_access="local", portfolio_history_start=START.isoformat())


def stamp(day):
    return f"2026-04-{day:02d}T09:00:00Z"


def op(day, kind, value, **kw):
    return Operation(key=kind + str(day), account_tag=TAG, date=stamp(day), status="Approved",
                     kind=kind, amount=D(value), currency="RUB", **kw)


def trade(day, side, quantity, volume, accrued, board="TQCB"):
    return Trade(key=str(day), account_tag=TAG, ticker="TEST", board=board, date=stamp(day), side=side,
                 quantity=D(quantity), volume=D(volume), accrued=D(accrued), settlement_currency="RUB")


@pytest.fixture
def db(monkeypatch):
    for module in ("market.sync", "portfolio.fees", "portfolio.view", "portfolio.sync"):
        monkeypatch.setattr("app." + module + ".now", lambda: AT)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as s, s.begin():
        s.add(Control(id=1, state="idle"))
        s.add(FeeProfile(id=1, account_tag=TAG, revision="a"*32, checked_at=AT))
        for key in ("positions", "cash", "other_assets", "trades", "operations"):
            row = Dataset(key=key, result="success", last_success=AT, complete=True)
            if key in ("trades", "operations"):
                row.coverage_start, row.coverage_end = START.isoformat(), AT.isoformat()
            s.add(row)
        s.add(Cash(key="R", amount=D(10000), currency="RUB", exchange="MOEX", settlement="T1"))
        s.add(op(1, "PayIn", 10000))
    yield engine
    engine.dispose()


@pytest.fixture
def bonds(db):
    with Session(db) as s, s.begin():
        s.add(Issue(isin="TEST", name="Test"))
        s.add(Instrument(secid="TEST", board="TQCB", isin="TEST", name="Test", seen_at=AT))
        s.add(Snapshot(secid="TEST", board="TQCB", nominal_on_settlement=D(1000), last_price_pct=D(101),
                       face_currency="SUR", settlement_currency="RUB", accrued_interest=D(5),
                       source="MOEX", source_time=AT.isoformat()))
        for kind in ("spec", "quote"):
            s.add(SyncState(key=kind+":TEST:TQCB", result="success", last_success=AT,
                            source="MOEX", incomplete=False))
        s.add(Position(key="P", ticker="TEST", board="TQCB", instrument_type="BOND",
                       exchange="MOEX", settlement="T1", quantity=D(1)))
        s.add_all([trade(4, "1", 2, 2020, 20), trade(2, "1", 3, 2706, 6), trade(8, "2", 4, 3812, 12),
                   op(9, "Commission", 6), op(7, "Coupon", 50, ticker="TEST")])
        s.get(Cash, "R").amount = D(9130)
    return db


def actual(engine):
    return portfolio_view(engine, CONFIG)["performance"]


def test_partial_fifo_two_lots_with_interest_and_fees(bonds):
    view = portfolio_view(bonds, CONFIG)
    p, v = view["positions"][0], view["performance"]
    assert p["cost_source"] == "fifo" and p["acquisition_price"] == 1000
    assert view["profit"] == 10 and view["total"] == 10145
    assert v["result"] == 145 and v["return_pct"] == D("1.45")
    assert v["totals"]["fees"] == -6 and v["totals"]["coupons"] == 50
    book = v["bonds"][0]
    assert book["realized"] == 100 and book["cost"] == 1000
    sale = book["entries"][-1]
    assert sale["clean"] == 3800 and sale["accrued"] == 12 and sale["released"] == 3700
    assert [(p["quantity"], p["cost"]) for p in sale["sources"]] == [(3, 2700), (1, 1000)]
    assert actual(bonds) == v


def test_closed_loss_repurchase_and_repeated_fractional_basis(db):
    with Session(db) as s, s.begin():
        s.add_all([trade(2, "1", 3, 100, 0), trade(3, "2", 1, 30, 0), trade(4, "2", 1, 30, 0),
                   trade(5, "2", 1, 30, 0), trade(6, "1", 1, 50, 0), trade(7, "2", 1, 45, 0)])
        s.get(Cash, "R").amount = D(9985)
    v = actual(db)
    book = v["bonds"][0]
    assert book["quantity"] == book["cost"] == 0
    assert book["entries"][3]["remaining_cost"] == 0
    assert book["entries"][-1]["released"] == 50
    assert book["realized"] == v["result"] == -15
    assert v["return_pct"] == D("-0.15")


def test_simultaneous_sale_fills_share_one_fifo_disposal(bonds):
    with Session(bonds) as s, s.begin():
        sale = s.get(Trade, "8")
        sale.quantity, sale.volume, sale.accrued = D(3), D(2811), D(11)
        fill = trade(8, "2", 1, 1001, 1)
        fill.key = "split"
        fill.date = "2026-04-08T12:00:00+03:00"
        s.add(fill)
    v = actual(bonds)
    sale = v["bonds"][0]["entries"][-1]
    assert sale["fills"] == 2 and sale["realized"] == 100
    assert sale["remaining_cost"] == 1000 and v["result"] == 145


def test_amortization_before_partial_sale(bonds):
    with Session(bonds) as s, s.begin():
        s.add_all([schedule("2026-04-05", 200), schedule("2026-05-01", 800),
                   op(5, "Amortization", 1000, ticker="TEST")])
        s.get(Cash, "R").amount += 1000
        s.get(Snapshot, KEY).nominal_on_settlement = D(800)
    book = actual(bonds)["bonds"][0]
    assert book["entries"][2]["released"] == 940
    assert book["entries"][3]["released"] == 2960 and book["cost"] == 800
    with Session(bonds) as s, s.begin():
        s.get(Operation, "Amortization5").amount -= 1
        s.get(Cash, "R").amount -= 1
    assert actual(bonds)["reason"] == "principal"


def test_cash_reconciliation_and_modified_dietz_with_external_movements(db):
    with Session(db) as s, s.begin():
        s.add_all([trade(2, "1", 5, 1200, 0, "TQBR"), trade(3, "2", 5, 1300, 0, "TQBR"),
                   op(5, "Dividend", 30), op(6, "Commission", -5),
                   op(11, "PayOut", 5000), op(21, "PayIn", 4000)])
        s.get(Cash, "R").amount = D(9125)
    v = actual(db)
    assert v["net"] == 9000 and v["weighted_capital"] == 7500 and v["result"] == 125
    assert v["return_pct"] == D("1.66666667") and v["days"] == 20
    assert v["totals"]["dividends"] == 30 and v["totals"]["coupons"] == 0
    assert [row["days"] for row in v["flows"]] == [20, 10, 0]
    assert v["bonds"] == []


def schedule(date, amount):
    return ScheduleEvent(secid="TEST", board="TQCB", kind="amortization", event_date=date,
                         event_key=date, currency="SUR", amount=D(amount),
                         raw={"INITIALFACEVALUE": 1000, "FACEVALUE": 600})


def test_principal_after_earlier_amortization_and_final_redemption(bonds):
    with Session(bonds) as s, s.begin():
        s.add_all([schedule("2026-03-19", 200), schedule("2026-04-10", 200),
                   schedule("2026-05-01", 600), op(10, "Amortization", 200, ticker="TEST")])
        s.get(Snapshot, KEY).nominal_on_settlement = D(600)
        s.get(Cash, "R").amount += 200
    book = actual(bonds)["bonds"][0]
    assert book["cost"] == 750 and book["entries"][-1]["before"] == 800
    assert book["realized"] == 50 and book["quantity"] == 1
    with Session(bonds) as s, s.begin():
        s.get(ScheduleEvent, (*KEY, "2026-05-01")).event_date = "2026-04-20"
        s.add(op(20, "Redemption", 600, ticker="TEST"))
        s.get(Cash, "R").amount += 600
        s.delete(s.get(Position, "P"))
    v = actual(bonds)
    assert v["bonds"][0]["realized"] == -100 and v["bonds"][0]["cost"] == 0
    assert v["result"] == -70 and v["totals"]["principal"] == 800


@pytest.mark.parametrize("change,reason", [
    (lambda s: setattr(s.get(Cash, "R"), "amount", D("9130.01")), "cash"),
    (lambda s: setattr(s.get(Trade, "2"), "board", "OTHER"), "trades"),
    (lambda s: setattr(s.get(Trade, "2"), "settlement_currency", "USD"), "trades"),
    (lambda s: setattr(s.get(Trade, "2"), "account_tag", None), "account"),
    (lambda s: setattr(s.get(Operation, "Commission9"), "account_tag", "foreign"), "account"),
    (lambda s: setattr(s.get(Operation, "Coupon7"), "status", "InProgress"), "operations"),
    (lambda s: setattr(s.get(Operation, "Coupon7"), "kind", "Transfer"), "operations"),
    (lambda s: setattr(s.get(Trade, "8"), "date", stamp(3)), "opening_positions"),
    (lambda s: setattr(s.get(Position, "P"), "quantity", D(2)), "positions"),
    (lambda s: setattr(s.get(Position, "P"), "settlement", "T0"), "positions"),
    (lambda s: setattr(s.get(Dataset, "trades"), "complete", False), "history"),
    (lambda s: setattr(s.get(Dataset, "cash"), "last_success", START), "stale"),
    (lambda s: setattr(s.get(Dataset, "operations"), "coverage_start", stamp(1)), "history"),
    (lambda s: setattr(s.get(Control, 1), "state", "running"), "sync"),
    (lambda s: setattr(s.get(FeeProfile, 1), "checked_at", None), "account"),
    (lambda s: setattr(s.get(Operation, "PayIn1"), "date", stamp(9)), "opening_cash"),
    (lambda s: setattr(s.get(Operation, "Coupon7"), "kind", "Amortization"), "principal"),
    (lambda s: s.add(schedule("2026-04-10", 1000)), "principal"),
])
def test_unreconciled_history_never_becomes_zero(bonds, change, reason):
    with Session(bonds) as s, s.begin():
        change(s)
    v = portfolio_view(bonds, CONFIG)
    assert v["performance"]["reason"] == reason
    assert v["performance"]["return_pct"] is v["performance"]["result"] is None
    assert v["positions"][0]["acquisition_price"] is None


def test_dirty_volume_is_sufficient_for_account_but_not_for_clean_price(bonds):
    with Session(bonds) as s, s.begin():
        s.get(Trade, "2").accrued = None
    v = portfolio_view(bonds, CONFIG)
    assert v["performance"]["result"] == 145
    assert v["performance"]["bonds"][0]["reason"] == "accrued"
    assert v["positions"][0]["acquisition_price"] is None


def test_ambiguous_execution_order_and_manual_override(bonds):
    with Session(bonds) as s, s.begin():
        s.get(Trade, "2").date = stamp(4)
    assert actual(bonds)["bonds"][0]["reason"] == "order"
    with Session(bonds) as s, s.begin():
        s.get(Trade, "2").date = stamp(2)
    confirm_cost(bonds, "P", "RUB", D(999))
    p = portfolio_view(bonds, CONFIG)["positions"][0]
    assert p["cost_source"] == "statement" and p["acquisition_price"] == 999


def test_no_live_quote_keeps_basis_only(bonds):
    with Session(bonds) as s, s.begin():
        s.get(SyncState, "quote:TEST:TQCB").result = "failed"
    v = portfolio_view(bonds, CONFIG)
    assert v["performance"]["reason"] == "valuation" and v["performance"]["result"] is None
    assert v["positions"][0]["acquisition_price"] == 1000


def test_same_day_zero_gain_and_nonpositive_capital(db):
    assert actual(db)["return_pct"] == 0
    with Session(db) as s, s.begin():
        s.get(Operation, "PayIn1").date = stamp(21)
    assert actual(db)["reason"] == "duration" and actual(db)["result"] == 0
    with Session(db) as s, s.begin():
        s.get(Operation, "PayIn1").date = stamp(1)
        s.add(op(1, "PayOut", 10000))
        s.get(Cash, "R").amount = D(0)
    assert actual(db)["reason"] == "capital" and actual(db)["return_pct"] is None


def test_private_wire_decimal_strings_and_no_scope_leak(bonds):
    with TestClient(create_app(CONFIG, bonds), base_url="http://127.0.0.1:8080") as client:
        assert client.get("/api/portfolio").status_code != 200
        headers = {"X-Portfolio-Request": "1", "Origin": "http://127.0.0.1:8080"}
        for path in ("/api/portfolio", "/api/portfolio/history", "/api/portfolio/history?kind=trades"):
            response = client.get(path, headers=headers)
            assert response.status_code == 200 and TAG not in response.text
            if path == "/api/portfolio":
                assert D(response.json()["performance"]["return_pct"]) == D("1.45")


def test_legacy_history_reread_and_immutable_scope(db):
    class Source:
        def trades(self, start, end):
            return TradeHistory([], 1, True)

        def operations(self, start, end):
            self.start = start
            return OperationHistory([dict(id="external", type="PayIn", status="Approved",
                                          date=stamp(1), currency="RUB", sum="10000")], 2, "empty_page")

    from app.portfolio.sync import digest
    with Session(db) as s, s.begin():
        op_row = s.get(Operation, "PayIn1")
        op_row.key, op_row.account_tag = digest("external"), None
    broker = Source()
    sync = PortfolioSync(db, CONFIG, lambda: nullcontext(broker))
    for cursor in (START, AT - timedelta(days=7)):
        sync.history(broker, "operations", START, AT, account_tag=TAG)
        assert broker.start == cursor
        assert actual(db)["return_pct"] == 0
    sync.fail(("operations",), "history_interrupted")
    assert actual(db)["reason"] == "history"
    sync.history(broker, "operations", START, AT, account_tag=TAG)
    assert broker.start == START and actual(db)["return_pct"] == 0
    for other in ("other", None):
        with pytest.raises(BrokerError):
            sync.history(broker, "operations", START, AT, account_tag=other)
    with Session(db) as s:
        assert list(s.scalars(select(Operation.account_tag))) == [TAG]
