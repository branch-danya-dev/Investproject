from datetime import timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.bonds.payments import MOSCOW
from app.config import Settings
from app.main import create_app
from app.market.models import AskSnapshot, Base, Instrument, Issue, ScheduleEvent, Snapshot, SyncState
from app.market.sync import now, record, state_key
from app.portfolio.models import Control, Dataset, Operation, Position

SEC = "SU26238RMFS4"
KEY = SEC, "TQOB"
ORIGIN = "http://127.0.0.1:8080"
URL = f"/api/portfolio/instruments/{SEC}/TQOB/estimate"
CASE = dict(source="manual", price_pct="98.41", lots=2)
ACCOUNT = "/api/portfolio"


def iso(offset):
    return (now().astimezone(MOSCOW).date() + timedelta(days=offset)).isoformat()


def event(key, kind, offset, value, currency="RUB", record_day=None):
    raw = {"RECORDDATE": iso(record_day)} if record_day is not None else {}
    return ScheduleEvent(secid=SEC, board=KEY[1], kind=kind, event_key=key,
                         event_date=iso(offset) if offset is not None else None, raw=raw,
                         amount=D(value) if value is not None else None, currency=currency)


def holding(key, term):
    return Position(key=key, ticker=SEC, board=KEY[1], exchange="MOEX",
                    settlement=term, instrument_type="BOND", quantity=D("3"))


@pytest.fixture
def setup():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    cfg = Settings(database_url="sqlite://", market_auto_sync=False, portfolio_access="local")
    with Session(engine) as s, s.begin():
        s.add(Issue(isin="RU000A1038V6", name="Synthetic"))
        s.add(Instrument(secid=SEC, board=KEY[1], isin="RU000A1038V6", name="Synthetic", seen_at=now(), active=True))
        s.add(Snapshot(secid=SEC, board=KEY[1], nominal_on_settlement=D("250"), lot_size=1,
                       accrued_interest=D("2.28"), min_price_step=D("0.01"), face_currency="SUR",
                       settlement_currency="RUB", settlement_date=iso(2), source="MOEX_ISS_PUBLIC"))
        for key in ("spec", "schedule"):
            record(s, state_key(key, *KEY))
        s.add(Control(id=1, state="idle"))
        for key in ("operations", "positions"):
            s.add(Dataset(key=key, result="success", last_success=now(), complete=True))
        s.add(holding("first", "T1"))
        s.add_all([event("past", "coupon", -2, "50"), event("today", "coupon", 0, "25"),
                   event("paid", "coupon", 1, "10"), event("same", "coupon", 2, "11"),
                   event("record", "coupon", 5, "12", record_day=1),
                   event("coupon1", "coupon", 10, "15.96", "SUR", record_day=8),
                   event("offer", "offer", 10, "1000"), event("amort", "amortization", 10, "125"),
                   event("coupon2", "coupon", 20, None), event("last", "redemption", 20, "125")])
    headers = {"origin": ORIGIN, "x-portfolio-request": "1"}
    with TestClient(create_app(cfg, engine), base_url=ORIGIN, headers=headers) as client:
        yield engine, client
    engine.dispose()


def test_selected_quantity_settlement_record_date_and_unknown_coupon(setup):
    engine, client = setup
    with Session(engine) as s, s.begin():
        s.get(Snapshot, KEY).lot_size = 5
    response = client.post(URL, json=CASE).json()
    assert response["fee_source"] == "unknown" and response["selected"]["total"] is None
    plan = response["payments"]
    assert plan["units"] == 10 and plan["after"] == iso(2)
    assert plan["coupon_total"] is None and D(plan["principal_total"]) == D("2500")
    assert set(plan["warnings"]) == {"past_record", "unknown_amount"}
    assert [(e["date"], e["kind"]) for e in plan["events"]] == [
        (iso(10), "amortization"), (iso(10), "coupon"), (iso(20), "coupon"), (iso(20), "redemption")]
    assert D(plan["events"][1]["amount"]) == D("159.6")
    assert plan["events"][2]["amount"] is None


def test_confirmed_credits_are_independent_and_not_counted_as_future(setup):
    engine, client = setup
    with Session(engine) as s, s.begin():
        for key, kind, status, value, currency in (
            ("a", "CouponPayment", "Approved", "75.00", "SUR"),
            ("b", "Amortization", "Approved", "123", "RUB"),
            ("c", "Redemption", "Approved", "321", "RUB"),
            ("d", "Dividend", "Approved", "300", "RUB"),
            ("e", "Coupon", "InProgress", "90", "RUB"),
            ("f", "Coupon", "Approved", "5.12", "USD"),
        ):
            s.add(Operation(key="internal-secret-" + key, date=iso(0), kind=kind,
                            status=status, amount=D(value), ticker=SEC, currency=currency))
    response = client.get(ACCOUNT)
    assert "internal-secret" not in response.text
    data = response.json()
    flows = data["payments"]
    assert data["coupons"] == {"RUB": "75.00", "USD": "5.12"}
    assert len(flows["credited"]) == 4 and flows["history_complete"]
    plan, = flows["holdings"]
    assert all(row["date"] > iso(0) for row in plan["events"])
    assert plan["units"] == 3 and D(plan["principal_total"]) == D("750")
    assert client.get(ACCOUNT).json()["payments"] == flows
    assert "credited" not in client.post(URL, json=CASE).text
    assert client.get(ACCOUNT, headers={"x-portfolio-request": "0"}).status_code == 401
    with Session(engine) as s, s.begin():
        s.get(Dataset, "operations").result = "failed"
        s.get(Dataset, "positions").last_success = now() - timedelta(days=2)
    data = client.get(ACCOUNT).json()
    assert data["coupons"] is None and not data["payments"]["history_complete"]
    assert len(data["payments"]["credited"]) == 4 and not data["payments"]["holdings"]


def test_separate_settlement_contexts_never_multiply_the_position(setup):
    engine, client = setup
    with Session(engine) as s, s.begin():
        s.add(holding("second", "T0"))
    payments = client.get(ACCOUNT).json()["payments"]
    assert not payments["holdings"]
    assert {row["reason"] for row in payments["excluded"]} == {"multiple_positions"}


def test_missing_blocks_never_reuse_old_payments_or_break_estimate(setup):
    engine, client = setup
    with Session(engine) as s, s.begin():
        record(s, state_key("schedule", *KEY), incomplete=True)
        record(s, state_key("coupons", *KEY), incomplete=True)
        record(s, state_key("amortizations", *KEY))
    plan = client.post(URL, json=CASE).json()["payments"]
    assert "missing_coupons" in plan["warnings"] and plan["coupon_total"] is None
    assert [r["kind"] for r in plan["events"]] == ["amortization", "redemption"]
    with Session(engine) as s, s.begin():
        record(s, state_key("schedule", *KEY), error="offline")
    data = client.post(URL, json=CASE).json()
    assert data["selected"]["gross"] == "496.61"
    assert not data["payments"]["events"] and data["payments"]["warnings"] == ["refresh_required"]


def test_ambiguous_principal_currency_and_unknown_dates(setup):
    engine, client = setup
    with Session(engine) as s, s.begin():
        s.add_all([event("other", "amortization", 20, "125"), event("fx", "coupon", 12, "2", "USD"),
                   event("undated", "coupon", None, "99")])
    plan = client.post(URL, json=CASE).json()["payments"]
    assert plan["principal_total"] is plan["coupon_total"] is None
    assert {"ambiguous", "unknown_currency", "missing_date"} <= set(plan["warnings"])
    assert next(e for e in plan["events"] if e["date"] == iso(12))["amount"] is None
    assert not any(e["kind"] == "redemption" for e in plan["events"])


@pytest.fixture
def amortizing(setup):
    engine, client = setup
    with Session(engine) as s, s.begin():
        s.execute(delete(ScheduleEvent))
        snap = s.get(Snapshot, KEY)
        snap.nominal_on_settlement, snap.accrued_interest = D("1000"), D("20")
        snap.next_coupon, snap.maturity_date = iso(367), iso(732)
        snap.trading_status = "T"
        record(s, state_key("quote", *KEY))
        s.add_all([event("c1", "coupon", 367, "100"), event("a1", "amortization", 367, "500"),
                   event("c2", "coupon", 732, "50"), event("a2", "amortization", 732, "500")])
    return engine, client


BUY = dict(source="manual", lots=2, price_pct="98", fee_pct="0")


def test_annual_and_total_return_include_dirty_price_and_commission_once(amortizing):
    _, client = amortizing
    data = client.post(URL, json=BUY).json()
    result = data["yield_to_maturity"]
    assert result["reason"] is None and result["days"] == 730
    assert result["method"] == "XIRR" and result["day_count"] == "ACT/365"
    assert D(data["selected"]["clean"]) == 1960 and D(data["selected"]["accrued"]) == 40
    assert D(result["annual_pct"]) == 10 and D(result["period_pct"]) == 15
    assert D(result["profit"]) == 300 and D(result["receipts"]) == 2300
    charged = client.post(URL, json={**BUY, "fee_pct": "0.05"}).json()
    assert D(charged["selected"]["total"]) == 2001
    assert D(charged["yield_to_maturity"]["profit"]) == 299
    assert D(charged["yield_to_maturity"]["annual_pct"]) < 10
    expensive = client.post(URL, json={**BUY, "price_pct": "120"}).json()["yield_to_maturity"]
    assert D(expensive["profit"]) == -140 and D(expensive["annual_pct"]) < 0
    unknown = client.post(URL, json=CASE).json()["yield_to_maturity"]
    assert unknown["reason"] == "unknown_fee" and unknown["annual_pct"] is None


def test_yield_uses_all_book_prices_for_selected_quantity_not_budget_max(amortizing):
    engine, client = amortizing
    with Session(engine) as s, s.begin():
        s.add(AskSnapshot(secid=SEC, board=KEY[1], requested_at=now(), source_time=now(),
                          finished_at=now(), asks=[["98", 1], ["99", 2]]))
    book = dict(source="bcs", lots=2, fee_pct="0", budget="5000")
    data = client.post(URL, json=book).json()
    assert data["maximum"]["lots"] == 3 and D(data["selected"]["total"]) == 2010
    result = data["yield_to_maturity"]
    assert D(result["profit"]) == 290 and D(result["annual_pct"]) < 10
    assert result == client.post(URL, json={**BUY, "price_pct": "98.50"}).json()["yield_to_maturity"]
    missing = client.post(URL, json={**book, "lots": 4}).json()["yield_to_maturity"]
    assert missing["reason"] == "insufficient_depth" and missing["annual_pct"] is None


def test_explicit_zero_coupons_and_multi_unit_lots(amortizing):
    engine, client = amortizing
    with Session(engine) as s, s.begin():
        s.get(Snapshot, KEY).lot_size = 5
        for key in ("c1", "c2"):
            s.get(ScheduleEvent, (*KEY, key)).amount = D(0)
    data = client.post(URL, json=BUY).json()
    result = data["yield_to_maturity"]
    assert data["selected"]["units"] == 10 and D(result["receipts"]) == 10000
    assert result["reason"] is None and D(result["annual_pct"]) == D(result["profit"]) == 0


@pytest.mark.parametrize("change,reason", [
    ("coupon_unknown", "unknown_amount"), ("principal_mismatch", "invalid_principal"),
    ("principal_missing", "invalid_principal"), ("gap", "coupon_gap"), ("first_missing", "coupon_gap"),
    ("stale", "incomplete_schedule"), ("no_maturity", "missing_maturity"),
    ("after_maturity", "invalid_dates"),
])
def test_incomplete_yield_does_not_hide_acquisition_cost(amortizing, change, reason):
    engine, client = amortizing
    with Session(engine) as s, s.begin():
        first = s.get(ScheduleEvent, (*KEY, "c1"))
        last = s.get(ScheduleEvent, (*KEY, "c2"))
        if change == "coupon_unknown":
            last.amount = None
        elif change == "principal_mismatch":
            s.get(ScheduleEvent, (*KEY, "a1")).amount = D("501")
        elif change == "principal_missing":
            s.delete(s.get(ScheduleEvent, (*KEY, "a2")))
        elif change == "gap":
            last.raw = {"STARTDATE": iso(368)}
        elif change == "first_missing":
            s.delete(first)
        elif change == "stale":
            s.get(SyncState, state_key("schedule", *KEY)).last_success = now() - timedelta(days=3)
        elif change == "no_maturity":
            s.get(Snapshot, KEY).maturity_date = None
        elif change == "after_maturity":
            last.event_date = iso(733)
    data = client.post(URL, json=BUY).json()
    assert D(data["selected"]["total"]) == 2000
    result = data["yield_to_maturity"]
    assert result["reason"] == reason
    assert all(result[key] is None for key in ("annual_pct", "period_pct", "receipts", "profit"))
