"""Isolated synthetic ledger. No network or broker account."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.main import create_app
from app.market.models import Base
from app.portfolio.models import Cash, Control, Dataset, FeeProfile, Operation, ReinvestmentPolicy
from app.portfolio.reinvestment import Event, Ledger, Strategy, budget


AT = datetime(2026, 12, 12, 14, tzinfo=timezone.utc)
START = AT - timedelta(days=30)
TAG = "private-test-account"
URL = "/api/portfolio/reinvestment"
ORIGIN = "http://127.0.0.1:8080"
SETTINGS = Settings(database_url="sqlite://", portfolio_access="local", market_auto_sync=False,
                    portfolio_history_start=START.isoformat())
STRATEGY = dict(opening="0", reserve="100", daily_limit="9000", purchase_limit="2000",
                deposits="50", coupons="100", amortizations="30", redemptions="25")
COMMAND = dict(account_revision="a" * 32, revision=None)


def operation(key, at, amount, kind="PayIn"):
    return Operation(key=key, account_tag=TAG, date=at.isoformat(), kind=kind, status="Approved",
                     amount=D(amount), currency="RUB")


@pytest.fixture
def db(monkeypatch):
    for module in ("portfolio.fees", "portfolio.reinvestment_api", "bonds.reinvestment"):
        monkeypatch.setattr("app." + module + ".now", lambda: AT)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as s, s.begin():
        s.add(Control(id=1, state="idle"))
        s.add(FeeProfile(id=1, revision="a" * 32, account_tag=TAG, checked_at=AT))
        for key in ("positions", "cash", "other_assets", "trades", "operations"):
            ds = Dataset(key=key, result="success", last_success=AT, complete=True)
            if key in ("trades", "operations"):
                ds.coverage_start = START.isoformat()
                ds.coverage_end = (AT - timedelta(minutes=2)).isoformat()
            s.add(ds)
        s.add(Cash(key="R", amount=D(10000), locked=D(0), currency="SUR", exchange="MOEX", settlement="T1"))
        s.add(operation("first", START + timedelta(days=1), 10000))
    yield engine
    engine.dispose()


def client(engine):
    return TestClient(create_app(SETTINGS, engine), base_url=ORIGIN, headers={"Origin": ORIGIN, "X-Portfolio-Request": "1"})


@pytest.fixture
def api(db):
    with client(db) as test:
        yield test


def post(api, action="save", strategy=STRATEGY, **changes):
    return api.post(URL, json={**COMMAND, "action": action, "strategy": strategy, **changes})


def test_opt_in_and_disposable_preview(api, db):
    assert api.get(URL).json()["enabled"] is False
    r = post(api, "preview", dict(STRATEGY, opening="3000.01"))
    assert r.headers["cache-control"] == "no-store" and TAG not in r.text and not r.json()["execution_ready"]
    assert r.json()["summary"]["available"] == "3000.01" and r.json()["plan"]["reason"] == "no_rule"
    with Session(db) as s:
        assert not s.scalar(select(ReinvestmentPolicy))
    assert post(api).json()["saved"]
    status = api.get(URL).json()
    assert status["summary"]["available"] == "0.00"
    assert status["summary"]["credits"]["deposits"]["count"] == 0


def test_new_credit_replay_correction_and_app_restart(db):
    with client(db) as api:
        assert post(api).json()["saved"]
    with Session(db) as s, s.begin():
        s.add(operation("new", AT - timedelta(seconds=20), "100.03"))
        s.get(Cash, "R").amount = D("10100.03")
        for key in ("trades", "operations"):
            s.get(Dataset, key).coverage_end = AT.isoformat()
    with client(db) as api:
        first = api.get(URL).json()
        assert first["summary"]["available"] == "50.01"
        assert api.get(URL).json() == first
        with Session(db) as s, s.begin():
            s.merge(operation("new", AT - timedelta(seconds=20), "80.03"))
            s.get(Cash, "R").amount = D("10080.03")
        data = api.get(URL).json()["summary"]
        assert data["available"] == "40.01" and data["credits"]["deposits"]["count"] == 1
        with Session(db) as s, s.begin():
            s.get(Operation, "first").amount = D(9900)
            s.get(Cash, "R").amount = D("9980.03")
        r = api.get(URL).json()
        assert r["reason"] == "baseline_changed" and "summary" not in r


def test_version_and_account_pause(api, db):
    rev = post(api).json()["revision"]
    assert post(api).json()["error"] == "strategy_changed"
    assert post(api, strategy=dict(STRATEGY, opening="1"), revision=rev).json()["reason"] == "opening_changed"
    cmd = dict(COMMAND, revision=rev, action="pause")
    assert api.post(URL, json=cmd).json()["paused"]
    assert not api.get(URL).json()["enabled"]
    assert api.post(URL, json=cmd).json()["error"] == "strategy_changed"
    with Session(db) as s, s.begin():
        profile = s.get(FeeProfile, 1)
        profile.revision, profile.account_tag = "b" * 32, "other"
    assert api.get(URL).json()["settings"] is None
    assert post(api).json()["error"] == "account_changed"


@pytest.mark.parametrize("fault,reason", [
    ("blocked", "locked"), ("partial", "history"), ("stale", "stale"), ("pending", "operations"),
    ("cash", "cash"), ("foreign", "currency"), ("missing_rule", "rules_changed"), ("over", "opening_too_large")
])
def test_unknown_or_partial_data_never_produces_a_budget(db, api, fault, reason):
    policy = dict(STRATEGY)
    with Session(db) as s, s.begin():
        if fault == "blocked":
            s.get(Cash, "R").locked = None
        elif fault == "partial":
            s.get(Dataset, "trades").complete = False
        elif fault == "stale":
            s.get(Dataset, "cash").last_success -= timedelta(hours=1)
        elif fault == "pending":
            s.get(Operation, "first").status = "InProgress"
        elif fault == "cash":
            s.get(Cash, "R").amount = D("9999.99")
        elif fault == "foreign":
            s.get(Cash, "R").currency = "CNY"
        elif fault == "missing_rule":
            policy["rule"] = "missing"
        else:
            policy["opening"] = "9900.01"
    result = post(api, strategy=policy).json()
    assert result["reason"] == reason and "summary" not in result and "plan" not in result
    assert api.get(URL).json()["enabled"] is False


def test_rule_revision_pending_quotes_and_reconfirmation(api, monkeypatch):
    rules_url = "/api/portfolio/bond-selection/rules"
    criteria = dict(budget="1600", maturity_by="2031-02-01", min_annual_pct="0", goal="yield", fee_pct="0.1")
    item = dict(COMMAND, action="save", name="OFZ", criteria=criteria)
    library = api.post(rules_url, json=item).json()["revision"]
    strategy = dict(STRATEGY, rule="OFZ", opening="3500")
    assert post(api, strategy=strategy).json()["reason"] == "rules_changed"
    rev = post(api, strategy=strategy, library_revision=library).json()["revision"]
    plan = dict(COMMAND, action="plan", revision=rev)

    def wait_for_book(session, market, scenarios, page, revision, **kwargs):
        assert D(scenarios[0].budget) == 1600
        return dict(pending="books", waiting=1, count=1)

    monkeypatch.setattr("app.bonds.reinvestment.run_comparison", wait_for_book)
    pending = api.post(URL, json=plan)
    assert pending.status_code == 202 and pending.json()["plan"]["pending"] == "books"
    assert pending.json()["summary"]["available"] == "3500.00"
    changed = dict(item, revision=library, criteria=dict(criteria, goal="maturity"))
    revision = api.post(rules_url, json=changed).json()["revision"]
    blocked = api.post(URL, json=plan).json()
    assert blocked["reason"] == "rules_changed" and "plan" not in blocked
    result = post(api, strategy=strategy, revision=rev, library_revision=revision).json()
    assert result["saved"] and result["revision"] != rev


def test_target_scope_validation_and_settings_roundtrip(api):
    criteria = dict(budget="1600", maturity_by="2031-02-01", min_annual_pct="0", goal="yield", fee_pct="0.1")
    key = api.post("/api/portfolio/bond-selection/rules", json=dict(
        COMMAND, action="save", name="OFZ", criteria=criteria)).json()["revision"]
    strategy = dict(STRATEGY, rule="OFZ", search_mode="all", monthly_target="50.03")
    for fields in (dict(monthly_target="-1"), dict(monthly_target="1.001"), dict(monthly_target=1.2),
                   dict(rule=None), dict(search_mode="other")):
        assert post(api, strategy={**strategy, **fields}).status_code == 422
    assert post(api, strategy=strategy, library_revision=key, restart=True).status_code == 422
    preview = post(api, "preview", strategy, library_revision=key).json()
    goal = preview["plan"]["comparison"]["coupon_goal"]
    assert preview["plan"]["reason"] == "no_budget" and goal["gap_after"] == "600.36"
    assert goal["months"][0]["month"] == "2027-01" and goal["months"][-1]["month"] == "2027-12"
    assert api.get(URL).json()["settings"] is None
    rev = post(api, strategy=strategy, library_revision=key).json()["revision"]
    assert api.get(URL).json()["settings"] == strategy
    plan = api.post(URL, json=dict(COMMAND, action="plan", revision=rev)).json()
    assert plan["plan"]["comparison"]["coupon_goal"] == goal


def test_pause_excludes_receipts_before_next_start(api, db):
    rev = post(api, strategy=dict(STRATEGY, opening="500")).json()["revision"]
    assert api.post(URL, json=dict(COMMAND, revision=rev, action="pause")).json()["paused"]
    with Session(db) as s, s.begin():
        s.add(operation("paused", AT - timedelta(seconds=20), "50.03"))
        s.get(Cash, "R").amount = D("10050.03")
        for key in ("trades", "operations"):
            s.get(Dataset, key).coverage_end = AT.isoformat()
    assert post(api, revision=api.get(URL).json()["revision"]).json()["saved"]
    state = api.get(URL).json()["summary"]
    assert state["available"] == "0.00" and state["credits"]["deposits"]["count"] == 0


def test_no_foreign_origin_and_no_execution_fields(api):
    assert api.get(URL, headers={"x-portfolio-request": ""}).status_code == 401
    payload = dict(COMMAND, action="save", strategy=STRATEGY)
    assert api.post(URL, json=payload, headers={"origin": "http://other.invalid"}).status_code == 403
    for changes in (dict(deposits="100.01"), dict(opening=0.1), dict(daily_limit="0"),
                    dict(purchase_limit="-1"), dict(reserve="0.001"), dict(auto_buy=True)):
        assert post(api, strategy=dict(STRATEGY, **changes)).status_code == 422
    assert post(api, action="trade").status_code == 422


def test_budget_uses_four_sources_debits_reserve_and_one_cash_lock():
    initial = Ledger(START, AT - timedelta(days=2), D(10000), D(0), [])
    previous = SimpleNamespace(enabled=True, started_at=initial.end, baseline=initial.fingerprint(initial.end),
                               settings=STRATEGY)
    flows = [("PayIn", "1000.01"), ("CouponPayment", "10.40"), ("Amortization", "110"),
             ("Redemption", "1000"), ("Buy", "-100"), ("PayOut", "-20"), ("Commission", "-1"),
             ("Sell", "900"), ("Dividend", "77")]
    events = [Event(AT - timedelta(minutes=20-i), str(i), kind, D(value)) for i, (kind, value) in enumerate(flows)]
    snapshot = Ledger(START, AT, D("12976.41"), D(30), events)
    summary = budget(snapshot, Strategy(**STRATEGY), AT, previous)
    assert summary["unspent"] == D("672.40") and summary["used"] == 121
    assert summary["available"] == D("642.40") and summary["daily_left"] == 8869
    for changes, expected in [(dict(daily_limit="150"), 19), (dict(reserve="12940"), D("6.41"))]:
        assert budget(snapshot, Strategy(**{**STRATEGY, **changes}), AT, previous)["available"] == expected
