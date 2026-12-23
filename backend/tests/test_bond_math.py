from datetime import timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.bonds.books import process_book
from app.bonds.math import Ask, EstimateError, Terms, estimate
from app.config import Settings
from app.integrations.bcs.client import BrokerError
from app.main import create_app
from app.market.models import AskSnapshot, Base, Instrument, Issue, Snapshot, SyncState
from app.market.sync import now
from app.portfolio.auth import password_hash
from app.portfolio.fees import refresh_account
from app.portfolio.models import Control, FeeProfile, LocalAuth

TERMS = Terms(D("700"), D("8"), 1, D("0.01"))
KEY = ("SU26238RMFS4", "TQOB")
URL = "/api/market/instruments/SU26238RMFS4/TQOB/estimate"
ORIGIN = "http://127.0.0.1:8080"
SCENARIO = dict(source="bcs", lots=3, fee_pct="0.1", budget="3000.00")


def test_amortized_face_and_exact_budget_boundary():
    for budget, limit in [("4882.47", 6), ("4882.48", 7), ("0", 0)]:
        result = estimate(TERMS, price_pct=D("98.4"), lots=7, budget=D(budget), fee_pct=D("0.1"))
        order = result["selected"]
        assert order["clean"] == D("4821.60")
        assert order["accrued"] == 56 and order["gross"] == D("4877.60")
        assert order["fee"] == D("4.88") and order["total"] == D("4882.48")
        assert result["maximum"]["lots"] == limit
        assert result["maximum"]["remaining"] >= 0
        assert result["next_shortfall"] > 0
        assert result["limited_by"] == "budget"
        if limit == 6:
            assert result["next_shortfall"] == D("0.01")


def test_round_once_per_level_and_count_units_in_lots():
    result = estimate(Terms(D("100.01"), D("0"), 5, D("0.001")), lots=2,
                      price_pct=D("99.999"), fee_pct=D(0), budget=D("1000.09"))
    row = result["selected"]
    assert row["units"] == 10 and row["gross"] == D("1000.09")
    assert row["rounding"] == D("0.000001") and row["fee"] == 0
    assert row["remaining"] == 0
    assert result["maximum"]["lots"] == 2


@pytest.mark.parametrize("rate,fee,total", [("0", "0.00", "993.28"), ("0.05", "0.50", "993.78")])
def test_one_kopeck_at_second_ask_and_depth_limit(rate, fee, total):
    terms = Terms(D("250"), D("2.28"), 1, D("0.01"))
    asks = [Ask(D("98.41"), 3), Ask(D("98.43"), 1)]

    def quote(budget):
        return estimate(terms, asks=asks, lots=4, fee_pct=D(rate), budget=budget)

    # 744.915 and 248.355 are rounded separately, then the fee is charged once.
    exact = quote(D(total))
    selected = exact["selected"]
    assert [row["gross"] for row in selected["levels"]] == [D("744.92"), D("248.36")]
    assert selected["rounding"] == D("0.01") and selected["fee"] == D(fee)
    assert selected == exact["maximum"] and selected["total"] == D(total)
    assert selected["remaining"] == 0 and exact["limited_by"] == "depth"
    assert exact["next_shortfall"] is None

    short = quote(D(total) - D("0.01"))
    assert short["maximum"]["lots"] == 3 and short["maximum"]["remaining"] >= 0
    assert short["limited_by"] == "budget" and short["next_shortfall"] == D("0.01")
    assert short["selected"]["remaining"] == D("-0.01")


def test_unknown_fee_is_not_free_even_with_budget():
    r = estimate(TERMS, price_pct=D("100"), lots=1, fee_pct=None, budget=D(1000))
    assert r["selected"]["gross"] == 708
    assert r["selected"]["total"] is r["selected"]["fee"] is r["maximum"] is None


def test_depth_and_partial_last_level():
    asks = [Ask(D("101"), 2), Ask(D("100"), 1)]
    r = estimate(TERMS, asks=asks, lots=2, budget=D("1423"), fee_pct=D("0"))
    assert [level["lots"] for level in r["selected"]["levels"]] == [1, 1]
    assert r["maximum"]["lots"] == 2 and r["selected"]["total"] == D(1423)
    assert r["next_shortfall"] == 715
    r = estimate(TERMS, asks=asks, lots=4, budget=D("9999"), fee_pct=D(0))
    assert r["selected"] is None and r["maximum"]["lots"] == r["visible_lots"] == 3
    assert r["limited_by"] == "depth" and r["next_shortfall"] is None


@pytest.mark.parametrize("price", [D("0"), D("NaN"), D("95.001"), D("-1"), 95.0])
def test_bad_prices_never_round_to_a_valid_tick(price):
    with pytest.raises(EstimateError):
        estimate(TERMS, price_pct=price, lots=1, budget=None, fee_pct=None)


@pytest.fixture
def database():
    db = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(db)
    with Session(db) as s, s.begin():
        s.add(Issue(isin="RU000A1038V6", name="Test"))
        s.add(Instrument(secid=KEY[0], board=KEY[1], isin="RU000A1038V6", name="Test", active=True, seen_at=now()))
        s.add(Snapshot(secid=KEY[0], board=KEY[1], nominal=D("1000"), nominal_on_settlement=D("700"),
                       face_currency="SUR", settlement_currency="RUB", lot_size=1, min_price_step=D("0.01"),
                       accrued_interest=D("8"), settlement_date=(now().date()+timedelta(days=2)).isoformat(),
                       trading_status="T", last_price_pct=D("10"), source="MOEX_ISS_PUBLIC"))
        for k in ("spec", "quote"):
            s.add(SyncState(key=f"{k}:{KEY[0]}:{KEY[1]}", source="MOEX_ISS_PUBLIC", last_success=now(),
                            result="success", incomplete=False))
        s.add(Control(id=1, state="idle"))
    yield db
    db.dispose()


@pytest.fixture
def api(database):
    settings = Settings(database_url="sqlite://", market_auto_sync=False)
    with TestClient(create_app(settings, database), base_url=ORIGIN, headers={"origin": ORIGIN}) as client:
        yield client


class Broker:
    def __init__(self, change=None):
        self.change = change or {}
        self.reads = 0

    def market_book(self, ticker, board, *, depth):
        self.reads += 1
        assert (ticker, board) == KEY and depth == 20
        return {"book": {"bids": [], "asks": [{"price": D("100"), "quantity": 2},
                         {"price": D("101.00"), "quantity": 3}], "dateTime": now().isoformat(),
                         "ignored": "private", **self.change}}


def test_book_pipeline_coalesces_and_never_uses_last_price(api, database):
    broker = Broker()
    for _ in range(2):
        assert api.post(URL, json=SCENARIO).status_code == 202
    process_book(database, broker)
    process_book(database, broker)
    assert broker.reads == 1
    response = api.post(URL, json=SCENARIO)
    data = response.json()
    assert response.status_code == 200 and not data["execution_ready"]
    assert data["source"] == "bcs" and 0 < data["valid_seconds"] <= 30
    assert data["face"] == "700" and data["selected"]["total"] == "2133.14"
    assert data["maximum"]["lots"] == 4 and data["selected"]["units"] == 3
    assert "private" not in response.text and response.headers["cache-control"] == "no-store"
    with Session(database) as s, s.begin():
        row = s.get(AskSnapshot, KEY)
        assert row.asks == [["100", 2], ["101.00", 3]]
        row.source_time = now() - timedelta(seconds=31)
    assert api.post(URL, json=SCENARIO).status_code == 202


@pytest.mark.parametrize("change,code", [
    ({"asks": []}, "empty_book"), ({"dateTime": "2020-01-01T10:00:00Z"}, "stale_book"),
    ({"dateTime": "2100-01-01T00:00:00Z"}, "stale_book"), ({"dateTime": None}, "stale_book"),
    ({"bids": [{"price": D("102"), "quantity": 1}]}, "invalid_book"),
])
def test_reject_unusable_books(api, database, change, code):
    assert api.post(URL, json=SCENARIO).status_code == 202
    process_book(database, Broker(change))
    assert api.post(URL, json=SCENARIO).json()["error"] == code


def test_broker_failure_and_explicit_manual_mode(api, database):
    class Offline:
        def market_book(self, *args, **kwargs):
            raise BrokerError("offline", diagnostic="secret")
    assert api.post(URL, json=SCENARIO).status_code == 202
    process_book(database, Offline())
    assert api.post(URL, json=SCENARIO).json() == {"error": "book_unavailable"}
    manual = dict(source="manual", price_pct="98.40", lots=1)
    result = api.post(URL, json=manual).json()
    assert result["selected"]["gross"] == "696.80" and result["selected"]["total"] is None
    assert result["book_at"] is None and result["source"] == "manual"


@pytest.mark.parametrize("change,code", [
    ({"nominal_on_settlement": None}, "missing_terms"), ({"accrued_interest": None}, "missing_terms"),
    ({"face_currency": "USD"}, "unsupported_currency"), ({"settlement_date": None}, "stale_settlement"),
    ({"lot_size": 5}, "book_units_unverified"), ({"trading_status": "N"}, "trading_unconfirmed"),
])
def test_incomplete_or_incompatible_card(api, database, change, code):
    with Session(database) as s, s.begin():
        snap = s.get(Snapshot, KEY)
        for k, v in change.items():
            setattr(snap, k, v)
    assert api.post(URL, json=SCENARIO).json() == {"error": code}


def test_no_implicit_broker_access_or_user_data(api, database):
    assert api.post(URL, json=SCENARIO, headers={"origin": "http://untrusted.invalid"}).status_code == 403
    for extra in ({"lots": True}, {"amount": 100}, {"fee_pct": 0.1}, {"fee_pct": "101"},
                  {"budget": "-1"}, {"price_pct": "98"}, {"budget": "1e10"}, {"lots": 0}):
        assert api.post(URL, json={**SCENARIO, **extra}).status_code == 422
    with Session(database) as s, s.begin():
        assert not s.scalar(select(AskSnapshot))
        s.get(Control, 1).state = "disabled"
    assert api.post(URL, json=SCENARIO).json() == {"error": "broker_disabled"}
    with Session(database) as s, s.begin():
        s.get(SyncState, "spec:" + ":".join(KEY)).last_success = now() - timedelta(days=1)
    assert api.post(URL, json=SCENARIO).json() == {"error": "stale_spec"}


class AccountBroker:
    def __init__(self):
        self.identity = {"agreementId": "fake-contract", "account": "fake-account", "subAccountId": "fake-sub"}

    def portfolio(self):
        return [{**self.identity, "term": "T0"}, {**self.identity, "term": "T1"}]


LOCAL = {"origin": ORIGIN, "x-portfolio-request": "1"}
PROFILE = "/api/portfolio/fee-plan"
MANUAL = dict(source="manual", lots=1, price_pct="100", budget="1416.00")


@pytest.fixture
def fee_api(database):
    settings = Settings(database_url="sqlite://", market_auto_sync=False, portfolio_access="local")
    with TestClient(create_app(settings, database), base_url=ORIGIN, headers=LOCAL) as client:
        yield client


def fee_profile(client):
    response = client.get("/api/portfolio")
    assert response.status_code == 200 and "fake-" not in response.text and "account_tag" not in response.text
    return response.json()["fee_profile"]


def test_automatic_purchase_fee_is_opt_in_and_manual_overrides_are_temporary(fee_api, database):
    broker = AccountBroker()
    refresh_account(database, broker)
    profile = fee_profile(fee_api)
    assert profile["plan"] is None
    unknown = fee_api.post(URL, json=MANUAL).json()
    assert unknown["selected"]["fee"] is None and unknown["maximum"] is None
    choice = dict(revision=profile["revision"], plan="investor")
    assert fee_api.post(PROFILE, json=choice).status_code == 200
    assert fee_api.post(PROFILE, json=choice).status_code == 409
    refresh_account(database, broker)
    explicit = fee_api.post(URL, json={**MANUAL, "fee_pct": "0.1"}).json()
    assert explicit["fee_source"] == "manual" and explicit["selected"]["fee"] == "0.71"
    assert explicit["maximum"]["lots"] == 1
    automatic = fee_api.post(URL, json=MANUAL).json()
    assert automatic["fee_source"] == "bcs_investor" and automatic["fee_pct"] == "0"
    assert automatic["selected"]["total"] == automatic["selected"]["gross"] == "708.00"
    assert automatic["maximum"]["lots"] == 2 and automatic["execution_ready"] is False
    assert fee_api.post(PROFILE, json={"revision": fee_profile(fee_api)["revision"], "plan": None}).is_success
    assert fee_api.post(URL, json=MANUAL).json()["fee_pct"] is None


def test_automatic_fee_on_book_requires_account_access(fee_api, database):
    refresh_account(database, AccountBroker())
    choice = dict(revision=fee_profile(fee_api)["revision"], plan="investor")
    assert fee_api.post(PROFILE, json=choice, headers={"origin": "http://other.invalid"}).status_code == 403
    assert fee_api.post(PROFILE, json={**choice, "plan": "trader"}).status_code == 422
    assert fee_api.post(PROFILE, json=choice).is_success
    book = {**SCENARIO, "fee_pct": None}
    assert fee_api.post(URL, json=book).status_code == 202
    process_book(database, Broker())
    data = fee_api.post(URL, json=book).json()
    assert data["fee_source"] == "bcs_investor" and data["selected"]["fee"] == "0.00"
    for mode in ("local", "password"):
        settings = Settings(database_url="sqlite://", market_auto_sync=False, portfolio_access=mode)
        with TestClient(create_app(settings, database), base_url=ORIGIN, headers={"origin": ORIGIN}) as anonymous:
            assert anonymous.post(PROFILE, json=choice).status_code == 401
            result = anonymous.post(URL, json=book).json()
            assert result["fee_source"] == "unknown" and result["fee_pct"] is None


def test_fee_follows_password_session_without_widening_cookie_scope(database):
    settings = Settings(database_url="sqlite://", market_auto_sync=False, portfolio_access="password")
    refresh_account(database, AccountBroker())
    with Session(database) as s, s.begin():
        s.add(LocalAuth(id=1, password_hash=password_hash("test-only password"), failures=0))
    path = URL.replace("/api/market/", "/api/portfolio/")
    with TestClient(create_app(settings, database), base_url=ORIGIN, headers=LOCAL) as client:
        assert client.post("/api/portfolio/login", json={"password": "test-only password"}).is_success
        choice = dict(revision=fee_profile(client)["revision"], plan="investor")
        assert client.post(PROFILE, json=choice).is_success
        assert client.post(path, json=MANUAL).json()["fee_source"] == "bcs_investor"
        assert client.post(URL, json=MANUAL).json()["fee_source"] == "unknown"
        assert client.post("/api/portfolio/logout").is_success
        assert client.post(path, json=MANUAL).json()["fee_source"] == "unknown"


def test_fee_binding_suspends_on_outage_and_resets_on_account_change(fee_api, database):
    broker = AccountBroker()
    refresh_account(database, broker)
    assert fee_api.post(PROFILE, json={"revision": fee_profile(fee_api)["revision"], "plan": "investor"}).is_success
    revision = fee_profile(fee_api)["revision"]
    with Session(database) as s, s.begin():
        s.get(FeeProfile, 1).checked_at = now() - timedelta(days=1)
    assert fee_api.post(URL, json=MANUAL).json()["fee_pct"] is None
    class Unavailable:
        def portfolio(self):
            raise BrokerError("offline")
    refresh_account(database, Unavailable())
    assert fee_profile(fee_api) is None
    refresh_account(database, broker)
    assert fee_api.post(URL, json=MANUAL).json()["fee_pct"] == "0"
    broker.identity["account"] = "different-account"
    refresh_account(database, broker)
    assert fee_profile(fee_api)["plan"] is None
    assert fee_api.post(PROFILE, json=dict(revision=revision, plan="investor")).status_code == 409
    assert fee_api.post(URL, json=MANUAL).json()["fee_source"] == "unknown"
    broker.portfolio = lambda: [broker.identity, {**broker.identity, "subAccountId": "another"}]
    refresh_account(database, broker)
    assert fee_profile(fee_api) is None
