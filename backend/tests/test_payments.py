from datetime import timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.bonds.payments import MOSCOW
from app.config import Settings
from app.main import create_app
from app.market.models import Base, Instrument, Issue, ScheduleEvent, Snapshot, SyncState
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
