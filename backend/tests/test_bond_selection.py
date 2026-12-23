"""Synthetic private selection using the real M5/M6 calculation and book queue."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.bonds.books import process_book
from app.bonds.payments import MOSCOW
from app.bonds.reinvestment import propose
from app.bonds.selection import BOARD, FIXED, Criteria, compare, rank
from app.config import Settings
from app.main import create_app
from app.market.models import AskSnapshot, Base, Instrument, Issue, ScheduleEvent, Snapshot, SyncState
from app.market.service import MarketService
from app.market.sync import now, state_key
from app.portfolio.models import Control, Dataset, FeeProfile, Position

ORIGIN = "http://127.0.0.1:8080"
PATH = "/api/portfolio/bond-selection"
HEADERS = {"Origin": ORIGIN, "X-Portfolio-Request": "1"}
TODAY = now().astimezone(MOSCOW).date()
INPUT = dict(budget="2000.00", min_annual_pct="0", goal="yield", fee_pct="0.1",
             maturity_by=(TODAY + timedelta(days=2000)).isoformat())


def add_bond(s, symbol, years, price, board=BOARD, **fields):
    start = TODAY + timedelta(days=1)
    end = (start + timedelta(days=365 * years)).isoformat()
    isin = symbol if board == "TQCB" else "ISIN" + symbol
    name = ("ОФЗ-ПД " if board == BOARD else "Компания ") + symbol
    s.add(Issue(isin=isin, name=name))
    terms = dict(bond_type=FIXED, registry_maturity=end, registry_currency="SUR", active=True)
    s.add(Instrument(secid=symbol, board=board, name=name, isin=isin, seen_at=now(), **{**terms, **fields}))
    s.add(Snapshot(secid=symbol, board=board, nominal=D(1000), nominal_on_settlement=D(1000),
                   face_currency="SUR", settlement_currency="RUB", lot_size=1, min_price_step=D("0.01"),
                   accrued_interest=D("5"), settlement_date=start.isoformat(), maturity_date=end,
                   trading_status="T", last_price_pct=D("1"), next_coupon=end, source="MOEX"))
    for kind in ("spec", "quote", "schedule", "coupons", "amortizations", "offers"):
        s.add(SyncState(key=state_key(kind, symbol, board), result="success", last_success=now(), source="MOEX"))
    for kind, amount in (("coupon", "100"), ("redemption", "1000")):
        s.add(ScheduleEvent(secid=symbol, board=board, kind=kind, event_key=kind, event_date=end,
                            amount=D(amount), currency="SUR", raw={"ISIN": isin}))
    if price:
        s.add(AskSnapshot(secid=symbol, board=board, requested_at=now(), finished_at=now(),
                          source_time=now(), asks=[[price, 5]]))


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as s, s.begin():
        s.add(Control(id=1, state="idle"))
        s.add(Dataset(key="positions", result="success", complete=True, last_success=now()))
        s.add(SyncState(key=state_key("registry", board=BOARD), source="MOEX", result="success", last_success=now()))
        add_bond(s, "EARLY", 1, "100")
        add_bond(s, "LATER", 2, "80")
        add_bond(s, "FLOAT", 1, "25", bond_type="Облигация с плавающим купоном")
        add_bond(s, "OTHER", 1, "20", registry_currency="CNY")
    yield engine
    engine.dispose()


@pytest.fixture
def api(db):
    cfg = Settings(database_url="sqlite://", portfolio_access="local", market_auto_sync=False)
    with TestClient(create_app(cfg, db), base_url=ORIGIN, headers=HEADERS) as client:
        yield client


def test_independent_lots_with_fee_full_price_and_two_goals(api):
    r = api.post(PATH, json=INPUT)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    data = r.json()
    assert data["reserve"] == "2000.00" and not data["execution_ready"]
    assert data["available"] == 2 and data["count"] == 2
    assert [row["secid"] for row in data["matches"]] == ["LATER", "EARLY"]
    a, b = data["matches"]
    assert D(a["annual_pct"]) > D(b["annual_pct"]) > 0
    assert D(b["accrued"]) == 5 and b["fee"] == "1.01" and b["total"] == "1006.01"
    assert b["remaining"] == "993.99" and b["max_lots"] == 1 and a["max_lots"] == 2
    assert datetime.fromisoformat(data["expires_at"]) > datetime.fromisoformat(data["as_of"])
    data = api.post(PATH, json={**INPUT, "goal": "maturity"}).json()
    assert [row["secid"] for row in data["matches"]] == ["EARLY", "LATER"]


def test_budget_boundary_horizon_and_reserve(api):
    settings = {**INPUT, "maturity_by": (TODAY + timedelta(days=366)).isoformat()}
    data = api.post(PATH, json={**settings, "budget": "1006.01"}).json()
    assert data["matches"][0]["remaining"] == "0.00" and data["available"] == 1
    data = api.post(PATH, json={**settings, "budget": "1006.00"}).json()
    assert not data["matches"] and data["rejected"][0]["reason"] == "over_budget" and data["expires_at"]
    data = api.post(PATH, json={**INPUT, "min_annual_pct": "99"}).json()
    assert data["matches"] == [] and {r["reason"] for r in data["rejected"]} == {"below_minimum"}


def test_unknown_fee_blocks_until_profile_confirmed(api, db):
    data = {**INPUT, "fee_pct": None}
    assert api.post(PATH, json=data).json()["error"] == "unknown_fee"
    with Session(db) as s, s.begin():
        s.add(FeeProfile(id=1, plan="investor", account_tag="private", checked_at=now(),
                         confirmed_at=now(), revision="0" * 32))
    r = api.post(PATH, json=data)
    assert "private" not in r.text and r.json()["fee_source"] == "bcs_investor"
    assert r.json()["matches"][0]["fee"] == "0.00"


@pytest.mark.parametrize("quantity", [D(1), D(-1), None])
def test_exclude_position_even_in_other_settlement(db, api, quantity):
    with Session(db) as s, s.begin():
        s.add(Position(key="held", ticker="LATER", board=BOARD, settlement="T0",
                       instrument_type="Bond", exchange="MOEX", quantity=quantity))
    data = api.post(PATH, json=INPUT).json()
    assert data["rejected"][0]["reason"] == "held"
    assert [r["secid"] for r in data["matches"]] == ["EARLY"]


@pytest.mark.parametrize("fault,reason", [
    ("offer", "offer"), ("gap", "incomplete_schedule"), ("stale", "stale_book"),
    ("isin", "identity"), ("expired", "trading_unconfirmed"),
])
def test_partial_results_never_fall_back_to_last_trade(api, db, fault, reason):
    with Session(db) as s, s.begin():
        if fault == "offer":
            s.add(ScheduleEvent(secid="LATER", board=BOARD, kind="offer", event_key="o",
                                event_date=INPUT["maturity_by"], raw={}))
        elif fault == "gap":
            s.get(SyncState, "schedule:LATER:TQOB").result = "failed"
        elif fault == "stale":
            s.get(AskSnapshot, ("LATER", BOARD)).error = "stale_book"
        elif fault == "isin":
            s.get(ScheduleEvent, ("LATER", BOARD, "coupon")).raw = {"ISIN": "OTHER"}
        else:
            s.get(SyncState, "quote:LATER:TQOB").last_success -= timedelta(hours=1)
    data = api.post(PATH, json=INPUT).json()
    assert [r["secid"] for r in data["matches"]] == ["EARLY"]
    assert data["rejected"][0]["reason"] == reason


def test_stale_book_queues_once_then_calculates(api, db):
    with Session(db) as s, s.begin():
        s.get(AskSnapshot, ("EARLY", BOARD)).source_time -= timedelta(seconds=31)
    for _ in range(2):
        r = api.post(PATH, json=INPUT)
        assert r.status_code == 202 and r.json()["pending"] == "books" and "matches" not in r.json()

    class Broker:
        def market_book(self, ticker, board, *, depth):
            assert ticker == "EARLY" and board == BOARD
            return {"book": {"bids": [], "asks": [{"price": D("101"), "quantity": 2}], "dateTime": now().isoformat()}}

    process_book(db, Broker())
    assert api.post(PATH, json=INPUT).json()["matches"][1]["ask_pct"] == "101"


@pytest.mark.parametrize("source", ["positions", "registry"])
def test_stale_sources_block_before_any_book_requests(api, db, source):
    with Session(db) as s, s.begin():
        if source == "positions":
            s.get(Dataset, "positions").complete = False
        else:
            s.get(SyncState, "registry:TQOB").last_success -= timedelta(days=2)
        s.delete(s.get(AskSnapshot, ("EARLY", BOARD)))
    assert api.post(PATH, json=INPUT).json()["error"] == source
    with Session(db) as s:
        assert set(s.scalars(select(AskSnapshot.secid))) == {"LATER", "FLOAT", "OTHER"}


def test_pagination_by_maturity_before_ranking(api, db):
    with Session(db) as s, s.begin():
        add_bond(s, "C", 3, "70")
        add_bond(s, "D", 4, "50")
    data = api.post(PATH, json=INPUT).json()
    assert data["count"] == 3 and data["available"] == 4
    assert all(r["secid"] != "D" for r in data["matches"])
    data = api.post(PATH, json={**INPUT, "page": 1}).json()
    assert [r["secid"] for r in data["matches"]] == ["D"]
    assert api.post(PATH, json={**INPUT, "page": 2}).json()["error"] == "page_changed"


def test_initial_registry_refresh_waits_and_resumes(db):
    market = MarketService(db, Settings(database_url="sqlite://"))
    try:
        with Session(db) as session:
            stamp = session.get(SyncState, "registry:TQOB")
            stamp.last_success = None
            market.pending.add("registry")
            assert compare(session, market, Criteria(**INPUT))["pending"] == "registry"
            market.pending.clear()
            assert compare(session, market, Criteria(**INPUT))["error"] == "registry"
            stamp.last_success = now()
            assert len(compare(session, market, Criteria(**INPUT))["matches"]) == 2
    finally:
        market.close()


def test_invalid_and_unauthorized_requests(db, api):
    assert api.post(PATH, json=INPUT, headers={"origin": "http://other.invalid"}).status_code == 403
    assert api.post(PATH, json=INPUT, headers={"x-portfolio-request": ""}).status_code == 401
    for extra in ({"goal": "invented"}, {"budget": 1.1}, {"buy": True}, {"budget": "1.001"}, {"page": -1}):
        assert api.post(PATH, json={**INPUT, **extra}).status_code == 422
    for extra in ({"budget": "0"}, {"maturity_by": "2027-02-31"}, {"fee_pct": "101"}):
        assert api.post(PATH, json={**INPUT, **extra}).json()["error"] == "invalid_limits"


def test_rate_ties_have_deterministic_order():
    rows = [dict(annual_pct=D("12.34"), maturity="2030-01-01", secid=s) for s in ["ZZ", "AA"]]
    assert rank(rows, "yield") == rows[::-1]


CORP = "RU0000000001"
OTHER = "RU0000000002"
INN = "1234567890"
LIMITS = dict(agency="acra", minimum_rating="AA-", min_turnover="1000000", min_depth=3,
              max_spread_pct="0.2", issuer_cap="3000")


@pytest.fixture
def corporate_market(db):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    with Session(db) as s, s.begin():
        s.add(SyncState(key="registry:TQCB", result="success", last_success=now(), source="MOEX"))
        for symbol in (CORP, OTHER):
            add_bond(s, symbol, 1, "100.10", board="TQCB", issuer_inn=INN,
                     issuer_name=symbol, security_type="exchange_bond")
            s.flush()
            s.get(AskSnapshot, (symbol, "TQCB")).bids = [["99.8", 10], ["99.9", 3]]
    market.corporate.board = (now(), {(x, x): dict(turnover=D(v), turnover_at=now().isoformat(), trades=42)
                                      for x, v in [(CORP, 1000000), (OTHER, 999999)]})
    for symbol in (CORP, OTHER):
        rating = dict(agency="acra", level="AA-", value="AA-(RU)", published=TODAY.isoformat())
        market.corporate.ratings[symbol, INN] = now(), {"acra": rating}, None
    yield market
    market.close()


def corporate_result(market, **limits):
    with Session(market.engine) as s:
        return compare(s, market, Criteria(**{**INPUT, "budget": "10000", "corporate": {**LIMITS, **limits}}))


def test_inclusive_limits_after_accrued_and_commission(corporate_market):
    result = corporate_result(corporate_market)
    assert result["skipped"] == {"turnover": 1}
    row, = result["matches"]
    assert row["board"] == "TQCB" and row["total"] == D("1007.01")
    assert row["remaining"] == D("8992.99") and row["corporate"]["spread_pct"] == D("0.2")
    assert row["max_lots"] == 2 and row["limited_by"] == "issuer"
    result = corporate_result(corporate_market, issuer_cap="1007.01")
    assert result["matches"][0]["max_lots"] == 1
    result = corporate_result(corporate_market, issuer_cap="10000")
    assert result["matches"][0]["limited_by"] == "best_ask" and result["matches"][0]["max_lots"] == 5


@pytest.mark.parametrize("change,reason", [
    ({"max_spread_pct": "0.19999999"}, "spread"), ({"min_depth": 4}, "depth"),
    ({"minimum_rating": "AA"}, "below_rating"), ({"agency": "expert"}, "rating_missing"),
    ({"issuer_cap": "1007.00"}, "issuer_limit")
])
def test_one_failed_limit_rejects_issue(corporate_market, change, reason):
    result = corporate_result(corporate_market, **change)
    assert not result["matches"] and result["rejected"][0]["reason"] == reason


@pytest.mark.parametrize("bids,reason", [([], "no_bid"), ([["100.1", 10]], "invalid_book"),
                                          ([["99.9", 8], ["99.9", 4]], "invalid_book")])
def test_no_fallback_to_last_trade_or_crossed_bid(db, corporate_market, bids, reason):
    with Session(db) as s, s.begin():
        s.get(AskSnapshot, (CORP, "TQCB")).bids = bids
    result = corporate_result(corporate_market)
    assert not result["matches"] and result["rejected"][0]["reason"] == reason


def test_held_issue_of_same_inn_consumes_cap_and_ambiguous_values_block(db, corporate_market):
    def position(key, settlement):
        return Position(key=key, ticker=OTHER, board="TQCB", settlement=settlement, instrument_type="BOND",
                        exchange="MOEX", quantity=D(2), locked_sell=0, locked_buy=0,
                        locked_sell_value=0, locked_buy_value=0)

    with Session(db) as s, s.begin():
        s.add(position("p1", "T1"))
        snap = s.get(Snapshot, (OTHER, "TQCB"))
        snap.last_price_pct, snap.source_time = D("90"), now().isoformat()
    result = corporate_result(corporate_market, issuer_cap="2817.01")
    assert result["matches"][0]["corporate"]["exposure"] == D("1810.00")
    assert result["skipped"] == {"held": 1}
    assert corporate_result(corporate_market, issuer_cap="2817")["rejected"][0]["reason"] == "issuer_limit"
    with Session(db) as s, s.begin():
        s.add(position("p2", "T0"))
    assert corporate_result(corporate_market)["rejected"][0]["reason"] == "issuer_unknown"
    with Session(db) as s, s.begin():
        s.get(Instrument, (OTHER, "TQCB")).issuer_inn = None
    assert corporate_result(corporate_market)["error"] == "issuer_unknown"


def test_invalid_corporate_input_never_uses_defaults(api):
    for change in ({"issuer_cap": "0"}, {"minimum_rating": "ANY"}, {"min_depth": 1.1},
                   {"excluded_inns": ["123"]}, {"excluded_inns": [1234567890]},
                   {"min_turnover": 1}, {"agency": "any"}, {"max_spread_pct": "0"}, {"auto_buy": True}):
        assert api.post(PATH, json={**INPUT, "corporate": {**LIMITS, **change}}).status_code == 422


def test_issuer_exclusion_applies_to_all_issues_before_any_rating_request(corporate_market):
    corporate_market.corporate.ratings.clear()
    result = corporate_result(corporate_market, excluded_inns=[INN], min_turnover="0")
    assert result["available"] == 0 and result["skipped"] == {"issuer_excluded": 2}
    assert not result["matches"] and not corporate_market.pending


LINKED = "0987654321"
GROUP = dict(name="Первая", inns=[INN, LINKED], cap="1007.01")
LIBRARY = PATH + "/rules"
MULTI = PATH + "/compare"


def named(name, **changes):
    return dict(name=name, criteria={**INPUT, **changes})


def test_one_snapshot_per_issue_and_shared_expiry(api, monkeypatch):
    from app.bonds import selection
    read, calls = selection.load_quote, []

    def spy(*args):
        calls.append(args[2].secid)
        return read(*args)

    monkeypatch.setattr(selection, "load_quote", spy)
    rules = [named("A"), named("B", fee_pct="0", goal="maturity"), named("C", budget="0.01"),
             named("D", maturity_by=(TODAY + timedelta(days=366)).isoformat())]
    response = api.post(MULTI, json=dict(scenarios=rules))
    data = response.json()
    assert response.status_code == 200 and not data["execution_ready"] and data["count"] == 2
    assert calls == ["EARLY", "LATER"]
    stamps = {q["secid"]: q["book_at"] for q in data["quotes"]}
    assert datetime.fromisoformat(data["expires_at"]) == min(map(datetime.fromisoformat, stamps.values())) + timedelta(seconds=30)
    a, b, c, d = data["scenarios"]
    assert a["matches"][0]["secid"] == "LATER" and b["matches"][0]["secid"] == "EARLY"
    assert a["matches"][1]["total"] == "1006.01" and b["matches"][0]["total"] == "1005.00"
    assert all(m["book_at"] == stamps[m["secid"]] for result in (a, b, c, d)
               for m in result["matches"] + result["rejected"] if m.get("book_at"))
    assert not c["matches"] and [r["reason"] for r in c["rejected"]] == ["over_budget"] * 2
    assert d["rejected"][0]["reason"] == "horizon" and len(d["matches"]) == 1


def test_common_pending_and_partial_book_failure(api, db):
    with Session(db) as s, s.begin():
        s.delete(s.get(AskSnapshot, ("EARLY", BOARD)))
    body = dict(scenarios=[named("A"), named("B")])
    for _ in range(2):
        response = api.post(MULTI, json=body)
        assert response.status_code == 202 and response.json()["waiting"] == 1
        assert "scenarios" not in response.json()
    with Session(db) as s, s.begin():
        book = s.get(AskSnapshot, ("EARLY", BOARD))
        book.error, book.finished_at = "stale_book", now()
    data = api.post(MULTI, json=body).json()
    for result in data["scenarios"]:
        assert result["rejected"][0]["reason"] == "stale_book"
        assert [m["secid"] for m in result["matches"]] == ["LATER"]


def test_limits_intersect_and_apply_to_maximum_lots(corporate_market):
    second = dict(name="Вторая", inns=[INN, "3333333333"], cap="2000")
    result = corporate_result(corporate_market, groups=[second, GROUP])
    row, = result["matches"]
    assert row["limited_by"] == "group" and row["max_lots"] == 1
    assert all(g["after_lot"] == D("1007.01") for g in row["corporate"]["groups"])
    result = corporate_result(corporate_market, groups=[{**GROUP, "cap": "1007.00"}])
    assert not result["matches"] and result["rejected"][0]["reason"] == "group_limit"
    result = corporate_result(corporate_market, groups=[{**GROUP, "cap": "5000"}])
    assert result["matches"][0]["limited_by"] == "issuer"


def add_position(s, ticker, key, mode):
    s.add(Position(key=key, ticker=ticker, board="TQCB", settlement=mode, instrument_type="BOND",
                   exchange="MOEX", quantity=D(1), locked_sell=0, locked_buy=0,
                   locked_sell_value=0, locked_buy_value=0))
    snap = s.get(Snapshot, (ticker, "TQCB"))
    snap.last_price_pct, snap.source_time = D("90"), now().isoformat()


def test_excluded_related_position_consumes_limit_and_unknown_blocks_only_group(db, corporate_market):
    with Session(db) as s, s.begin():
        s.get(Instrument, (OTHER, "TQCB")).issuer_inn = LINKED
        add_position(s, OTHER, "related", "T1")
    group = dict(GROUP, cap="1912.01")
    result = corporate_result(corporate_market, groups=[group], excluded_inns=[LINKED])
    record = result["matches"][0]["corporate"]
    assert record["exposure"] == 0 and record["groups"][0]["exposure"] == D("905.00")
    assert record["groups"][0]["after_lot"] == D("1912.01")
    result = corporate_result(corporate_market, groups=[dict(group, cap="1912")], excluded_inns=[LINKED])
    assert result["rejected"][0]["reason"] == "group_limit"
    with Session(db) as s, s.begin():
        s.get(Position, "related").locked_buy = 1
    assert corporate_result(corporate_market, groups=[group])["rejected"][0]["reason"] == "group_unknown"
    assert len(corporate_result(corporate_market)["matches"]) == 1


def test_group_never_mixes_settlement_modes_across_issuers(db, corporate_market):
    third = "RU0000000003"
    with Session(db) as s, s.begin():
        s.get(Instrument, (OTHER, "TQCB")).issuer_inn = LINKED
        add_bond(s, third, 2, "98", board="TQCB", issuer_inn=INN, issuer_name="A", security_type="exchange_bond")
        s.flush()
        add_position(s, OTHER, "a", "T0")
        add_position(s, third, "b", "T1")
    result = corporate_result(corporate_market, groups=[dict(GROUP, cap="4000")])
    assert result["rejected"][0]["reason"] == "group_unknown"


def test_union_keeps_corporate_issues_filtered_by_one_scenario(corporate_market, db):
    from app.bonds.selection import run_comparison
    rules = [Criteria(**INPUT, corporate=dict(LIMITS, min_turnover="0", groups=[GROUP])),
             Criteria(**INPUT, corporate=dict(LIMITS, excluded_inns=[INN])), Criteria(**INPUT, corporate=LIMITS)]
    with Session(db) as s:
        data = run_comparison(s, corporate_market, rules, 0)
    a, b, c = data["scenarios"]
    assert data["count"] == 2 and len(a["matches"]) == 2
    assert [r["reason"] for r in b["rejected"]] == ["issuer_excluded"] * 2
    assert c["rejected"][0]["reason"] == "turnover"
    assert c["matches"][0]["book_at"] == a["matches"][0]["book_at"]


@pytest.mark.parametrize("groups", [
    [dict(GROUP, inns=[INN, INN])], [dict(GROUP, inns=[INN])], [dict(GROUP, inns=[INN, "bad"])],
    [dict(GROUP, cap="0")], [dict(GROUP, cap="1.001")], [dict(GROUP, name=" ")],
    [GROUP, dict(GROUP, name="первая")], [dict(GROUP, cap=1000.0)]
])
def test_invalid_groups(api, groups):
    assert api.post(PATH, json={**INPUT, "corporate": {**LIMITS, "groups": groups}}).status_code == 422


def test_batch_validation_and_access(api):
    for rules in [[], [named("A"), named("a")], [named(str(i)) for i in range(5)],
                  [named("A"), named("B", corporate=LIMITS)], [named("A", page=2)]]:
        assert api.post(MULTI, json=dict(scenarios=rules)).status_code == 422
    for route in [LIBRARY, PATH + "/issuers"]:
        assert api.get(route, headers={"x-portfolio-request": ""}).status_code == 401
    assert api.post(MULTI, json=dict(scenarios=[named("a")]), headers={"origin": "http://other.invalid"}).status_code == 403
    assert api.get(LIBRARY).json()["error"] == "account_changed"


def test_rules_roundtrip_concurrent_update_and_account_separation(api, db):
    with Session(db) as s, s.begin():
        s.add(FeeProfile(id=1, revision="a" * 32, account_tag="private-account", checked_at=now()))
    data = api.get(LIBRARY).json()
    assert data["rules"] == [] and data["revision"] is None
    rule = named("Personal", corporate=dict(LIMITS, groups=[GROUP]), fee_pct=None)
    body = dict(account_revision=data["account_revision"], revision=None, action="save", **rule)
    assert api.post(LIBRARY, json=body, headers={"origin": "http://foreign.invalid"}).status_code == 403
    assert api.post(LIBRARY, json={**body, "secret": "forbidden"}).status_code == 422
    response = api.post(LIBRARY, json=body)
    assert response.headers["cache-control"] == "no-store" and "private-account" not in response.text
    saved = response.json()
    assert saved["rules"][0]["criteria"]["corporate"]["groups"] == [GROUP]
    assert saved["rules"][0]["criteria"]["fee_pct"] is None and saved["revision"]
    assert api.get(LIBRARY).json() == saved
    assert api.post(LIBRARY, json=body).json()["error"] == "rules_changed"
    body.update(revision=saved["revision"], criteria=INPUT)
    updated = api.post(LIBRARY, json=body).json()
    assert len(updated["rules"]) == 1 and updated["revision"] != saved["revision"]
    remove = dict(action="delete", name=rule["name"], account_revision="a" * 32, revision=updated["revision"])
    with Session(db) as s, s.begin():
        account = s.get(FeeProfile, 1)
        account.revision, account.account_tag = "b" * 32, "other-account"
    assert api.get(LIBRARY).json()["rules"] == []
    assert api.post(LIBRARY, json=remove).json()["error"] == "account_changed"
    assert api.post(MULTI, json=dict(account_revision="a" * 32, scenarios=[named("A")])).json()["error"] == "account_changed"
    with Session(db) as s, s.begin():
        account = s.get(FeeProfile, 1)
        account.revision, account.account_tag = "c" * 32, "private-account"
    assert len(api.get(LIBRARY).json()["rules"]) == 1
    assert api.post(LIBRARY, json=dict(remove, account_revision="c" * 32)).json()["rules"] == []
    assert api.get(LIBRARY).json()["revision"] is None


@pytest.mark.parametrize("issuer_cap,group_cap,expected", [
    ("4000", "1500", "group_limit"), ("1500", "4000", "issuer_limit"), ("4000", "4000", None),
])
def test_single_reinvestment_plan_uses_shared_limits(db, corporate_market, issuer_cap, group_cap, expected):
    rule = Criteria(**{**INPUT, "budget": "4000", "corporate":
        dict(LIMITS, min_turnover="0", issuer_cap=issuer_cap, groups=[dict(GROUP, cap=group_cap)])})
    with Session(db) as s, s.begin():
        s.add(FeeProfile(id=1, revision="a"*32, account_tag="test", checked_at=now()))
        s.flush()
        strategy = SimpleNamespace(purchase_limit="1500")
        plan = propose(s, corporate_market, rule, strategy, {"available": D(3500), "cash": D(4000)}, "a"*32)
    assert plan["budget"] == 3500 and plan["remaining"] + plan["total"] == 3500
    assert len(plan["items"]) == (1 if expected else 2)
    assert plan["total"] == D("1007.01") * len(plan["items"])
    if expected:
        assert plan["skipped"][0]["reason"] == expected
    for item in plan["items"]:
        assert item["lots"] == 1 and item["annual_pct"] > 0
        assert all(g["after"] <= g["cap"] for g in item["impacts"])


def test_reinvestment_distinct_issuers_share_group_limit(db, corporate_market):
    cache = corporate_market.corporate
    cache.ratings[OTHER, LINKED] = cache.ratings[OTHER, INN]
    rule = Criteria(**INPUT, corporate=dict(LIMITS, min_turnover="0", groups=[dict(GROUP, cap="1800")]))
    with Session(db) as s, s.begin():
        s.get(Instrument, (OTHER, "TQCB")).issuer_inn = LINKED
        s.flush()
        plan = propose(s, corporate_market, rule, SimpleNamespace(purchase_limit="1700"),
                       {"available": D(5000), "cash": D(5000)}, None)
    assert plan["budget"] == 2000 and plan["outside"] == 3000
    assert plan["total"] == D("1007.01") and plan["skipped"][0]["reason"] == "group_limit"


def test_plan_scans_beyond_first_three_and_keeps_each_window_independent(db):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    strategy = SimpleNamespace(purchase_limit="1800")
    summary = {"available": D(1700), "cash": D(2300)}
    with Session(db) as s, s.begin():
        for i in range(12):
            add_bond(s, f"NEXT{i:02d}", 3, "60" if i == 5 else "99")
        s.flush()
        rule = Criteria(**INPUT)
        first = propose(s, market, rule, strategy, summary, None)
        assert first["count"] == first["page_size"] == 12 and first["universe"] == 14
        assert first["offset"] == 0 and first["items"][0]["secid"] == "NEXT05"
        assert first["items"][0]["units"] == 2 and first["total"] == D("1211.21")
        second = propose(s, market, rule, strategy, summary, None, 1)
        assert second["offset"] == 12 and second["count"] == 2 and second["budget"] == 1700
        assert second["items"][0]["secid"] in {"NEXT10", "NEXT11"}
        assert second["comparison"]["before"]["cash"] == 2300
        assert propose(s, market, rule, strategy, summary, None, 2) == {"reason": "page_changed"}
    market.close()
    view = first["comparison"]
    assert view["before"]["bonds"] == 0 and view["before"]["issues"] == 0
    assert view["after"]["cash"] == D("1088.79") and view["after"]["bonds"] == D("1210")
    assert view["after"]["total"] == D("2298.79") and view["fees"] == D("1.21")
    assert view["after"]["units"] == 2 and view["issuers"][0]["added"] == 1210
    assert sum(w["added"]["coupon"] for w in view["windows"]) == 200
    assert sum(w["after"]["redemption"] for w in view["windows"]) == 2000


def existing_bond(s):
    row = Position(key="held", ticker="EARLY", board=BOARD, exchange="MOEX", settlement="T1",
                   quantity=D(2), instrument_type="Bond", locked_buy=0, locked_sell=0,
                   locked_sell_value=0, locked_buy_value=0)
    s.add(row)
    snap = s.get(Snapshot, ("EARLY", BOARD))
    snap.last_price_pct = D(95)
    snap.source_time = now().isoformat()
    repayment = s.get(ScheduleEvent, ("EARLY", BOARD, "redemption"))
    repayment.amount = D(800)
    for code, days, amount in (("now", 0, "35"), ("partial", 40, "200")):
        s.add(ScheduleEvent(secid="EARLY", board=BOARD, kind="coupon" if days == 0 else "amortization",
                            event_key=code, event_date=(TODAY + timedelta(days=days)).isoformat(),
                            amount=D(amount), currency="RUB", raw={}))
    s.flush()
    return row


def test_before_after_held_and_new_bonds_cash_conservation_and_schedule(db):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    with Session(db) as s, s.begin():
        existing_bond(s)
        result = propose(s, market, Criteria(**INPUT), SimpleNamespace(purchase_limit="900"),
                         {"available": D(1700), "cash": D(3000)}, None)
        assert s.scalar(select(Position)).quantity == 2
    market.close()
    assert len(result["items"]) == 1 and result["items"][0]["secid"] == "LATER"
    view = result["comparison"]
    assert not view["warnings"]
    before, after = view["before"], view["after"]
    assert before["bonds"] == 1910 and before["total"] == 4910
    assert after["cash"] == D("2194.19") and after["bonds"] == 2715 and after["units"] == 3
    assert before["total"] - after["total"] == D("0.81")
    assert len(view["issuers"]) == 1 and view["issuers"][0]["after_pct"] == after["bond_share"]
    months = [m for w in view["windows"] for m in w["months"]]
    assert all(len(w["months"]) == 12 for w in view["windows"])
    assert months[0]["before"]["total"] == 0 and months[0]["month"] == TODAY.isoformat()[:7]
    assert sum(m["before"]["amortization"] for m in months) == 400
    assert sum(m["before"]["redemption"] for m in months) == 1600
    assert sum(m["before"]["coupon"] for m in months) == 200
    assert sum(m["added"]["coupon"] for m in months) == 100
    assert sum(m["after"]["total"] for m in months) == 3300
    for m in months:
        assert m["after"]["total"] == m["before"]["total"] + m["added"]["total"]
        assert sum(e["amount"] for e in m["events"]) == m["after"]["total"]


@pytest.mark.parametrize("fault", ["quote", "amount", "schedule", "nominal", "duplicate", "identity"])
def test_forecast_does_not_replace_unknown_holdings_or_receipts_with_zero(db, fault):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    with Session(db) as s, s.begin():
        existing_bond(s)
        if fault == "quote":
            s.get(Snapshot, ("EARLY", BOARD)).source_time = None
        elif fault == "amount":
            s.get(ScheduleEvent, ("EARLY", BOARD, "coupon")).amount = None
        elif fault == "schedule":
            s.get(SyncState, "schedule:EARLY:TQOB").result = "failed"
        elif fault == "nominal":
            s.get(Snapshot, ("EARLY", BOARD)).nominal = D("900")
        elif fault == "identity":
            s.get(ScheduleEvent, ("EARLY", BOARD, "coupon")).raw = {"ISIN": "conflict"}
        else:
            s.add(Position(key="held2", ticker="EARLY", board=BOARD, exchange="MOEX", settlement="T0",
                           quantity=D(1), instrument_type="Bond"))
        s.flush()
        result = propose(s, market, Criteria(**INPUT), SimpleNamespace(purchase_limit="900"),
                         {"available": D(1700), "cash": D(3000)}, None)
    market.close()
    view = result["comparison"]
    assert view["warnings"]
    if fault in ("quote", "duplicate"):
        assert view["after"]["total"] is None and view["issuers"][0]["after_pct"] is None
    months = [m for w in view["windows"] for m in w["months"]]
    assert sum(m["added"]["total"] for m in months) == 1100
    if fault == "quote":
        assert sum(m["after"]["total"] for m in months) == 3300
    elif fault == "amount":
        assert sum(m["after"]["coupon"] is None for m in months) == 1
        assert sum(m["after"]["redemption"] for m in months) == 2600
    elif fault == "nominal":
        assert all(m["after"]["redemption"] is None for m in months)
        assert sum(m["after"]["coupon"] for m in months) == 300
    else:
        assert all(m["after"]["total"] is None for m in months)


def test_batch_worker_limits_pace_and_releases_each_book(db, monkeypatch):
    from app.bonds.books import process_batch
    with Session(db) as s, s.begin():
        for i in range(14):
            s.add(AskSnapshot(secid=f"TEST{i}", board=BOARD, requested_at=now()))
    calls, pauses = [], []

    class Broker:
        def market_book(self, ticker, board, *, depth):
            calls.append(ticker)
            return {"book": {"bids": [], "asks": [{"price": D("101"), "quantity": 2}], "dateTime": now().isoformat()}}

    monkeypatch.setattr("app.bonds.books.sleep", pauses.append)
    process_batch(db, Broker())
    assert len(set(calls)) == 12 and pauses == [0.3] * 11
    process_batch(db, Broker())
    assert len(set(calls)) == 14


def scan_plan(s, market, *, goal="0", budget="1700", limit="1100", restart=False):
    policy = SimpleNamespace(purchase_limit=limit, monthly_target=goal, search_mode="all")
    return propose(s, market, Criteria(**{**INPUT, "budget": budget}), policy,
                   {"available": D(budget), "cash": D("5000")}, None, restart=restart)


def test_full_scan_uses_all_windows_and_one_budget_and_refreshes_prices(db):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    with Session(db) as s, s.begin():
        for i in range(23):
            add_bond(s, f"NEW{i:02d}", 3, "39" if i == 22 else "99")
        s.flush()
        first = scan_plan(s, market, limit="850")
        assert first["pending"] == "scan" and first["scan"]["checked"] == 12
        assert first["scan"]["universe"] == 25 and "items" not in first
        # The registry changes between polls. Never count the new issue or skip the old tail.
        add_bond(s, "AAA", 1, "10")
        s.get(Instrument, ("NEW11", BOARD)).active = False
        s.flush()
        assert scan_plan(s, market, limit="850")["scan"]["checked"] == 24
        assert scan_plan(s, market, limit="850")["pending"] == "final"
        s.get(AskSnapshot, ("NEW22", BOARD)).asks = [["41", 5]]
        s.flush()
        plan = scan_plan(s, market, limit="850")
        assert plan["count"] == plan["universe"] == 25 and plan["scan"]["passed"] == 24
        assert {r["secid"] for r in plan["items"]} == {"NEW22", "LATER"}
        assert plan["items"][0]["ask_pct"] == 41
        assert plan["total"] == D("1636.64") and plan["remaining"] == D("63.36")
        assert len({r["secid"] for r in plan["skipped"] + plan["items"]}) == 25
        assert next(r for r in plan["skipped"] if r["secid"] == "NEW11")["reason"] == "universe_changed"
        s.get(Instrument, ("NEW11", BOARD)).active = True
        s.flush()
        assert scan_plan(s, market, limit="850", restart=True)["scan"]["universe"] == 26
    market.close()


def test_final_price_above_issue_limit_frees_a_slot_for_the_next_bond(db):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    with Session(db) as s, s.begin():
        for i in range(12):
            add_bond(s, f"R{i:02d}", 3, "79")
        s.flush()
        assert scan_plan(s, market, limit="850")["pending"] == "scan"
        assert scan_plan(s, market, limit="850")["pending"] == "final"
        # Still fits the total budget, but a lot no longer fits the per-issue cap.
        s.get(AskSnapshot, ("LATER", BOARD)).asks = [["90", 5]]
        s.get(AskSnapshot, ("R11", BOARD)).asks = [["75", 5]]
        s.flush()
        assert scan_plan(s, market, limit="850")["pending"] == "final"
        result = scan_plan(s, market, limit="850")
        assert result["items"][0]["secid"] == "R11"
        assert result["scan"]["fresh"] == 12 and result["scan"]["replacements"] == 1
        assert {i["secid"] for i in result["skipped"] if i["reason"] == "purchase_limit"} == {"EARLY", "LATER"}
        assert all(i["secid"].startswith("R") and i["total"] <= 850 for i in result["items"])
        assert len(result["items"]) == 2
    market.close()


def test_finalists_fail_closed_and_are_replaced_without_old_quotes(db):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    with Session(db) as s, s.begin():
        for i in range(13):
            add_bond(s, f"L{i}", 4, "95")
        s.flush()
        assert scan_plan(s, market)["pending"] == "scan"
        assert scan_plan(s, market)["pending"] == "final"
        s.get(AskSnapshot, ("LATER", BOARD)).error = "stale_book"
        s.flush()
        replacement = scan_plan(s, market)
        assert replacement["pending"] == "final" and "items" not in replacement
        result = scan_plan(s, market)
        assert result["scan"]["fresh"] == 12 and result["scan"]["replacements"] == 1
        assert not any(i["secid"] == "LATER" for i in result["items"])
        assert any(i["secid"] == "LATER" and i["reason"] == "stale_book" for i in result["skipped"])
    market.close()


def extra_coupon(s, name, days, amount):
    date = (TODAY + timedelta(days=days)).isoformat()
    s.get(Snapshot, (name, BOARD)).next_coupon = date
    s.add(ScheduleEvent(secid=name, board=BOARD, kind="coupon", event_key="extra", event_date=date,
                        amount=D(amount) if amount else None, currency="RUB", raw={}))


def test_target_diversifies_coupons_instead_of_filling_highest_yield(db):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    with Session(db) as s, s.begin():
        # The high-yield issue already covers one month with a single lot.
        s.get(Instrument, ("EARLY", BOARD)).active = False
        add_bond(s, "OTHER_MONTH", 3, "90")
        s.flush()
        extra_coupon(s, "LATER", 45, "120")
        extra_coupon(s, "OTHER_MONTH", 90, "50")
        s.flush()
        kwargs = dict(limit="1900", budget="1800")
        assert scan_plan(s, market, **kwargs)["pending"] == "final"
        base = scan_plan(s, market, **kwargs)
        assert len(base["items"]) == 1 and base["items"][0]["lots"] == 2
        assert scan_plan(s, market, goal="50", **kwargs)["pending"] == "final"
        plan = scan_plan(s, market, goal="50", **kwargs)
        assert [i["lots"] for i in plan["items"]] == [1, 1]
        assert plan["total"] == D("1711.72")
        goal = plan["comparison"]["coupon_goal"]
        assert goal["covered_before"] == 0 and goal["covered_after"] == 2
        assert len(goal["months"]) == 12 and goal["months"][0]["month"] != TODAY.isoformat()[:7]
        assert goal["gap_before"] == 600 and goal["gap_after"] == 500
        assert sum(m["added"] for m in goal["months"]) == 170
    market.close()


def test_coupon_goal_excludes_capital_and_uses_existing_coupons(db):
    market = MarketService(db, Settings(database_url="sqlite://", market_auto_sync=False))
    with Session(db) as s, s.begin():
        existing_bond(s)
        extra_coupon(s, "EARLY", 40, "30")
        extra_coupon(s, "LATER", 40, "120")
        add_bond(s, "GAP", 3, "90")
        s.flush()
        extra_coupon(s, "GAP", 90, "50")
        s.flush()
        assert scan_plan(s, market, goal="50", budget="950")["pending"] == "final"
        result = scan_plan(s, market, goal="50", budget="950")
        assert result["items"][0]["secid"] == "GAP"
        goal = result["comparison"]["coupon_goal"]
        with_payment = next(m for m in goal["months"] if m["month"] == (TODAY + timedelta(days=40)).isoformat()[:7])
        assert with_payment["before"] == 60 and with_payment["gap"] == 0
        assert goal["covered_after"] == goal["covered_before"] + 1
        s.get(ScheduleEvent, ("EARLY", BOARD, "extra")).amount = None
        s.flush()
        blocked = scan_plan(s, market, goal="50", budget="950")
        assert blocked["reason"] == "coupon_data" and "items" not in blocked
        assert blocked["comparison"]["coupon_goal"]["gap_before"] is None
    market.close()


def test_goal_allocation_combines_lots_and_applies_group_limit_once(db, corporate_market):
    rule = Criteria(**{**INPUT, "budget": "4000", "corporate":
        dict(LIMITS, min_turnover="0", issuer_cap="4000", groups=[dict(GROUP, cap="3050")])})
    strategy = SimpleNamespace(search_mode="all", monthly_target="50", purchase_limit="2200")
    with Session(db) as s, s.begin():
        for i, symbol in enumerate((CORP, OTHER)):
            stamp = (TODAY + timedelta(days=45 + i * 44)).isoformat()
            s.get(Snapshot, (symbol, "TQCB")).next_coupon = stamp
            s.add(ScheduleEvent(secid=symbol, board="TQCB", kind="coupon", event_key="extra",
                                event_date=stamp, amount=D(50), currency="RUB", raw={}))
        s.flush()
        args = s, corporate_market, rule, strategy, {"available": D(4000), "cash": D(4000)}, None
        assert propose(*args)["pending"] == "final"
        plan = propose(*args)
        assert sorted(i["lots"] for i in plan["items"]) == [1, 2]
        assert len(plan["items"]) == len(set(i["isin"] for i in plan["items"]))
        assert plan["total"] <= 3050 and plan["items"][-1]["impacts"][-1]["after"] == plan["total"]
        assert all(i["total"] <= 2200 for i in plan["items"])
        assert plan["comparison"]["coupon_goal"]["covered_after"] >= 2
