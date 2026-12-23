"""Only isolated synthetic BCS accounts, quotes and cash flows."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.payments import MOSCOW
from app.main import create_app
from app.market.models import Snapshot
from app.market.service import MarketService
from app.market.sync import now
from app.portfolio.models import (Cash, FeeProfile, Operation, Position, ReinvestmentPolicy, SelectionLibrary,
                                  Simulation, VirtualPortfolio)
from app.portfolio.simulation_worker import process_simulation
from app.portfolio.virtual_engine import tick
from app.portfolio.virtual_ledger import ledger, coupon_gaps
from test_bond_selection import db, INPUT, HEADERS, ORIGIN, CORP, INN, LIMITS, corporate_market
from test_simulation import journal, TAG, REV, SETTINGS, Reader

PATH = "/api/portfolio/virtual"
ZERO = dict(rule="test", reinvest_pct="0")
FULL = dict(rule="test", reinvest_pct="100")
START = dict(action="start", request_id="1" * 32, account_revision=REV, library_revision="b" * 32,
             capital="3300.00", limit="2000.00", variants=[ZERO, FULL])
AT = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


def source(at=AT):
    def event(days, kind, value):
        return dict(date=(at.astimezone(MOSCOW).date() + timedelta(days=days)).isoformat(),
                    kind=kind, per_unit=value)
    item = dict(secid="LATER", board="TQOB", isin="ISINLATER", issuer_inn=None, name="Test", lots=3,
                settlement=(at.astimezone(MOSCOW).date() - timedelta(days=10)).isoformat(), face="1000",
                events=[event(0, "coupon", "40.03"), event(0, "amortization", "250"),
                        event(35, "coupon", "25"), event(35, "redemption", "750")])
    result = dict(status="partial", lots=2, total="1700.00", fee="2", accrued="10")
    return dict(plan=dict(items=[item], budget="3300"), results=[result], pending=False,
                started_at=at - timedelta(days=11), expires_at=at - timedelta(days=11) + timedelta(seconds=30))


def test_replay_payment_boundary_partial_lots_carry_and_redemption():
    run = SimpleNamespace(**source())
    params = dict(capital="3300", reinvest_pct="50")
    before = ledger(params, [run], datetime(2026, 12, 19, 20, 59, tzinfo=timezone.utc))
    assert before["cash"] == 1600 and before["coupons"] == 0
    due = ledger(params, [run], datetime(2026, 12, 19, 21, tzinfo=timezone.utc))
    assert due == ledger(params, [run], AT)
    assert due["coupons"] == D("80.06") and due["principal"] == 500
    assert due["cash"] == D("2180.06") and due["reserved"] == due["coupon_pool"] == D("40.03")
    assert due["positions"][0]["nominal"] == 1500 and due["positions"][0]["lots"] == 2
    assert coupon_gaps(due, D(70), AT)["2027-01"] == 20
    end = ledger(params, [run], AT + timedelta(days=36))
    assert end["positions"] == end["upcoming"] == []
    assert end["principal"] == 2000 and end["coupons"] == D("130.06")
    assert end["cash"] == D("3730.06") and end["available"] == D("3665.03")
    assert len(end["entries"]) == 5 and end["fees"] == 2


def test_multiple_generations_only_debit_eligible_coupons_once():
    params = dict(capital="5100", reinvest_pct="25")
    runs = [SimpleNamespace(**source(AT + timedelta(days=i))) for i in (0, 15, 30)]
    result = ledger(params, runs, AT + timedelta(days=31))
    assert result["reinvested"] == D("40.02") and result["coupon_pool"] == D("20.01")
    assert result["positions"][0]["lots"] == 6 and result["reserved"] == D("180.15")
    assert result["cash"] == result["capital"] - result["spent"] + result["coupons"] + result["principal"]
    assert sum(e["from_coupons"] for e in result["entries"] if e["kind"] == "buy") == D("40.02")


def post(api, **changes):
    return api.post(PATH, json=dict(START, **changes))


def control(api, group, action):
    return api.post(PATH, json=dict(action=action, account_revision=REV, experiment=group)).json()


def drive(db, market):
    for _ in range(12):
        with Session(db) as s, s.begin():
            waiting = [r for r in s.scalars(select(VirtualPortfolio)) if
                       r.enabled and r.status["reason"] in ("queued", "searching")]
            if not waiting:
                return
            for row in waiting:
                row.next_check = now() - timedelta(seconds=1)
        assert tick(market)
    pytest.fail("screening never completed")


def mark_prices(s):
    for ticker, price in (("LATER", "80"), ("EARLY", "100")):
        snap = s.get(Snapshot, (ticker, "TQOB"))
        snap.source_time = now().isoformat()
        snap.last_price_pct = D(price)


def test_live_pipeline_is_separate_and_idempotent_after_restart(db, journal):
    market = MarketService(db, SETTINGS)
    try:
        assert journal.get(PATH).json()["experiments"] == []
        response = post(journal)
        assert TAG not in response.text and response.headers["cache-control"] == "no-store"
        first = response.json()
        assert len(first["variants"]) == 2 and not first["execution_ready"]
        assert len(post(journal).json()["experiments"]) == 1
        assert post(journal, request_id="2"*32).json()["error"] == "already_active"
        with Session(db) as s, s.begin():
            s.get(SelectionLibrary, TAG).rules = []
            s.get(Cash, "R").amount = D(0)
            mark_prices(s)
        drive(db, market)
        assert not journal.get(PATH).json()["complete"]
        reader = Reader("thin")
        while process_simulation(db, SETTINGS, reader):
            pass
        assert len(reader.calls) == 4
        data = journal.get(PATH).json()
        assert data["complete"] and len(data["experiments"]) == 1
        for row in data["variants"]:
            assert len(row["positions"]) == 2 and len(row["upcoming"]) == 4
            assert [e["secid"] for e in row["entries"]] == ["LATER", "EARLY"]
            assert row["cycles"][0]["filled"] == 2 and row["cycles"][0]["status"] == "partial"
            assert D(row["cash"]) == D("1708.40") and D(row["gain"]) == D("218.40")
            assert D(row["delta"]) == 0 and D(row["fees"]) == D("1.60")
            assert sum(D(e["amount"]) for e in row["upcoming"] if e["kind"] == "coupon") == 200
        assert journal.get("/api/portfolio/simulations").json()["runs"] == []
        control(journal, data["selected"], "check")
        drive(db, market)
        with TestClient(create_app(SETTINGS, db), base_url=ORIGIN, headers=HEADERS) as restarted:
            assert restarted.get(PATH).json()["variants"][0]["entries"] == data["variants"][0]["entries"]
        with Session(db) as s, s.begin():
            assert len(s.scalars(select(Simulation)).all()) == 2
            assert not s.scalar(select(Position)) and not s.scalar(select(ReinvestmentPolicy))
            assert s.get(Cash, "R").amount == 0 and len(s.scalars(select(Operation)).all()) == 1
            s.get(Snapshot, ("LATER", "TQOB")).source_time = None
        missing = journal.get(PATH).json()
        assert not missing["complete"]
        assert all(r["value"] is r["return_pct"] is r["delta"] is None for r in missing["variants"])
    finally:
        market.close()


def test_different_strategy_priorities_and_delta_on_common_market(db, journal):
    market = MarketService(db, SETTINGS)
    try:
        with Session(db) as s, s.begin():
            s.get(SelectionLibrary, TAG).rules = [
                dict(name="test", criteria=INPUT),
                dict(name="short", criteria=dict(INPUT, goal="maturity")),
            ]
            mark_prices(s)
        initial = post(journal, capital="1100", variants=[FULL, dict(FULL, rule="short")]).json()
        assert not initial["complete"]
        assert tick(market)
        refreshed = control(journal, initial["selected"], "check")
        assert any(row["status"]["reason"] == "searching" for row in refreshed["variants"])
        drive(db, market)
        broker = Reader()
        while process_simulation(db, SETTINGS, broker):
            pass
        comparison = journal.get(PATH).json()
        assert comparison["complete"]
        high, short = comparison["variants"]
        assert high["positions"][0]["secid"] == "LATER" and short["positions"][0]["secid"] == "EARLY"
        assert D(high["gain"]) == D("9.20") and D(short["gain"]) == D("209.20")
        assert D(short["delta"]) == 200 and D(short["return_pct"]) > D(high["return_pct"])
    finally:
        market.close()


def test_scheduler_uses_paid_coupons_for_another_purchase_only_when_enabled(db, journal):
    market = MarketService(db, SETTINGS)
    try:
        post(journal, capital="1750")
        with Session(db) as s, s.begin():
            for n, row in enumerate(s.scalars(select(VirtualPortfolio))):
                payload = source(now())
                payload["plan"]["items"][0]["events"][0]["per_unit"] = "150"
                s.add(Simulation(**payload, id=str(n)*64, portfolio_id=row.id, account_tag=TAG, account_revision=REV))
        drive(db, market)
        broker = Reader()
        assert process_simulation(db, SETTINGS, broker)
        assert broker.calls == ["LATER"]
        retained, reinvested = journal.get(PATH).json()["variants"]
        assert D(retained["available"]) == 550 and D(retained["reserved"]) == 300
        assert D(retained["reinvested"]) == 0 and retained["cycle_count"] == 1
        assert D(reinvested["reinvested"]) == 300 and reinvested["cycle_count"] == 2
        assert D(reinvested["available"]) == D("54.20") and D(reinvested["coupon_pool"]) == 0
        assert reinvested["positions"][0]["lots"] == 3 and D(reinvested["coupons"]) == 300
    finally:
        market.close()


def test_pause_resume_and_account_visibility(db, journal):
    market = MarketService(db, SETTINGS)
    try:
        first = post(journal).json()["selected"]
        assert not control(journal, first, "pause")["experiments"][0]["enabled"]
        assert not tick(market)
        other = post(journal, request_id="2"*32, variants=[FULL]).json()["selected"]
        assert other != first
        assert control(journal, first, "resume")["error"] == "already_active"
        control(journal, other, "pause")
        assert control(journal, first, "resume")["selected"] == first
        with Session(db) as s, s.begin():
            profile = s.get(FeeProfile, 1)
            profile.revision, profile.account_tag = "e" * 32, "other-account"
        assert not tick(market)
        assert journal.get(PATH).json()["experiments"] == []
        assert journal.get(PATH+"?experiment="+first).json()["error"] == "unknown_experiment"
        assert control(journal, first, "pause")["error"] == "account_changed"
    finally:
        market.close()


def test_private_validation_and_no_free_form_trades(journal):
    assert journal.get(PATH, headers={"X-Portfolio-Request": ""}).status_code == 401
    assert journal.post(PATH, json=START, headers={"origin": "http://other.invalid"}).status_code == 403
    for changes in (dict(capital="0"), dict(limit=-1), dict(variants=[]), dict(variants=[FULL]*5),
                    dict(variants=[ZERO, dict(ZERO, reinvest_pct="0.00")]), dict(variants=[dict(FULL, reinvest_pct="101")]),
                    dict(action="buy"), dict(price="100"), dict(variants=[dict(FULL, lots=3)])):
        assert post(journal, **changes).status_code == 422
    assert post(journal, variants=[dict(FULL, rule="unknown")]).json()["error"] == "rules_changed"
    assert post(journal, library_revision="d"*32).json()["error"] == "rules_changed"


def test_virtual_corporate_limits_use_only_virtual_holdings(corporate_market, db, journal):
    with Session(db) as s, s.begin():
        s.get(SelectionLibrary, TAG).rules = [dict(name="test", criteria=dict(INPUT, corporate=LIMITS))]
    post(journal, variants=[FULL])
    with Session(db) as s, s.begin():
        row = s.scalar(select(VirtualPortfolio))
        prev = source(now())
        prev["plan"]["items"][0].update(board="TQCB", isin=CORP, secid=CORP, issuer_inn=INN)
        events = prev["plan"]["items"][0]["events"]
        events.pop(1)
        events[-1]["per_unit"] = "1000"
        snap = s.get(Snapshot, (CORP, "TQCB"))
        snap.source_time = now().isoformat()
        snap.last_price_pct = D("100")
        s.add(Simulation(**prev, id="f"*64, portfolio_id=row.id, account_tag=TAG, account_revision=REV))
    drive(db, corporate_market)
    variant = journal.get(PATH).json()["variants"][0]
    assert variant["status"]["reason"] == "no_match"
    assert "issuer_limit" in variant["status"]["reasons"] and variant["cycle_count"] == 1
