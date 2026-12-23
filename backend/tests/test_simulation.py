"""Paper journal using a real M9 preview and synthetic market/portfolio fixtures only."""
from datetime import timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.books import process_batch
from app.bonds.math import Ask, Terms
from app.config import Settings
from app.integrations.bcs.client import BrokerError
from app.main import create_app
from app.market.models import AskSnapshot, Snapshot
from app.market.sync import now
from app.portfolio.models import (Cash, Dataset, FeeProfile, Operation, Position, ReinvestmentPolicy,
                                  SelectionLibrary, Simulation, Trade)
from app.portfolio.simulation_worker import match_line, process_simulation
from test_bond_selection import db, INPUT, HEADERS, ORIGIN
from test_reinvestment import STRATEGY

PATH = "/api/portfolio/simulations"
TAG = "private-account-tag"
REV = "a" * 32
START = now() - timedelta(days=30)
SETTINGS = Settings(database_url="sqlite://", portfolio_access="local", market_auto_sync=False,
                    portfolio_history_start=START.isoformat())


@pytest.fixture
def journal(db):
    at = now()
    with Session(db) as s, s.begin():
        s.add(FeeProfile(id=1, revision=REV, account_tag=TAG, checked_at=at))
        for key in ("cash", "other_assets", "trades", "operations"):
            ds = Dataset(key=key, result="success", last_success=at, complete=True)
            if key in ("trades", "operations"):
                ds.coverage_start = START.isoformat()
                ds.coverage_end = at.isoformat()
            s.add(ds)
        s.add(Cash(key="R", amount=D(10000), locked=D(0), currency="SUR", exchange="MOEX", settlement="T1"))
        s.add(Operation(key="deposit", account_tag=TAG, date=(START + timedelta(days=1)).isoformat(),
                        kind="PayIn", status="Approved", amount=D(10000), currency="RUB"))
        s.add(SelectionLibrary(account_tag=TAG, revision="b" * 32,
                               rules=[dict(name="test", criteria=dict(INPUT, budget="3300"))]))
    with TestClient(create_app(SETTINGS, db), base_url=ORIGIN, headers=HEADERS) as api:
        yield api


def preview(api):
    response = api.post("/api/portfolio/reinvestment", json=dict(
        action="preview", account_revision=REV, revision=None, library_revision="b" * 32,
        strategy=dict(STRATEGY, rule="test", opening="3300")))
    plan = response.json()["plan"]
    assert [row["lots"] for row in plan["items"]] == [2, 1]
    return dict(account_revision=REV, plan_id=plan["simulation_id"])


class Reader:
    def __init__(self, mode="full"):
        self.mode = mode
        self.calls = []

    def market_book(self, ticker, board, *, depth):
        self.calls.append(ticker)
        if self.mode == "down":
            raise BrokerError("broker_unavailable")
        at = now() - timedelta(seconds=40 if self.mode == "stale" else 0)
        price = D(105 if self.mode == "expensive" else 79)
        return {"book": {"bids": [], "asks": [{"price": price, "quantity": 1 if self.mode == "thin" else 10}],
                         "dateTime": at.isoformat()}}


def test_paper_fills_persist_without_mutating_cash_positions_policy_or_quotes(journal, db, monkeypatch):
    command = preview(journal)
    assert preview(journal) == command
    assert journal.get(PATH).json()["runs"] == []
    result = journal.post(PATH, json=command)
    assert result.headers["cache-control"] == "no-store" and TAG not in result.text
    assert not result.json()["execution_ready"] and result.json()["runs"][0]["status"] == "pending"
    assert journal.post(PATH, json=command).json() == result.json()
    broker = Reader()
    monkeypatch.setattr("app.bonds.books.sleep", lambda _: None)
    process_batch(db, broker, simulation_step=lambda: process_simulation(db, SETTINGS, broker))
    assert broker.calls == ["LATER", "EARLY"]
    with TestClient(create_app(SETTINGS, db), base_url=ORIGIN, headers=HEADERS) as other:
        data = other.get(PATH).json()
        assert other.post(PATH, json=command).json() == data
    assert len(data["runs"]) == 1
    run = data["runs"][0]
    assert run["status"] == "filled" and run["filled"] == run["planned"] == 3
    assert D(run["spent"]) == D("2387.39") < D(run["total"])
    assert D(run["remaining"]) + D(run["spent"]) == D(run["budget"])
    assert D(run["items"][0]["result"]["accrued"]) == 10
    assert D(run["items"][0]["result"]["fee"]) == D("1.59")
    with Session(db) as s:
        assert s.get(Cash, "R").amount == 10000 and s.get(Cash, "R").locked == 0
        assert s.get(AskSnapshot, ("LATER", "TQOB")).asks == [["80", 5]]
        assert list(s.scalars(select(Operation.key))) == ["deposit"]
        for table in (Position, Trade, ReinvestmentPolicy):
            assert not s.scalar(select(table))


@pytest.mark.parametrize("mode,reason", [("thin", "insufficient_depth"), ("down", "book_unavailable"),
                                         ("stale", "stale_book"), ("expensive", "above_limit")])
def test_one_fresh_observation_per_line_and_no_retry_on_failure(journal, db, mode, reason):
    journal.post(PATH, json=preview(journal))
    reader = Reader(mode)
    process_simulation(db, SETTINGS, reader)
    interim = journal.get(PATH).json()["runs"][0]
    assert interim["status"] == "pending" and interim["items"][0]["result"]["reason"] == reason
    process_simulation(db, SETTINGS, reader)
    assert process_simulation(db, SETTINGS, reader) is None
    run = journal.get(PATH).json()["runs"][0]
    assert reader.calls == ["LATER", "EARLY"]
    if mode == "thin":
        assert run["status"] == "partial" and run["filled"] == 2
        assert run["items"][0]["result"]["lots"] == 1
    else:
        assert run["status"] == "skipped" and run["filled"] == 0 and D(run["spent"]) == 0


def test_reject_external_orders_and_changed_inputs(journal, db):
    cmd = preview(journal)
    assert journal.get(PATH, headers={"X-Portfolio-Request": ""}).status_code == 401
    assert journal.post(PATH, json=cmd, headers={"origin": "http://other.invalid"}).status_code == 403
    for extra in (dict(lots=10), dict(price="0"), dict(secid="FAKE"), dict(execute=True)):
        assert journal.post(PATH, json=dict(cmd, **extra)).status_code == 422
    for changes, error in [(dict(plan_id="f" * 64), "plan_expired"),
                           (dict(account_revision="c" * 32), "account_changed")]:
        assert journal.post(PATH, json=dict(cmd, **changes)).json()["error"] == error
    with Session(db) as s, s.begin():
        s.get(Cash, "R").locked = D(100)
    assert journal.post(PATH, json=cmd).json()["error"] == "plan_changed"
    with Session(db) as s, s.begin():
        s.get(Cash, "R").locked = D(0)
        s.get(SelectionLibrary, TAG).revision = "f" * 32
    assert journal.post(PATH, json=cmd).json()["error"] == "plan_changed"
    assert journal.get(PATH).json()["runs"] == []


def test_expired_ticket_and_expired_queue_never_read_book(journal, db, monkeypatch):
    cmd = preview(journal)
    with monkeypatch.context() as m:
        m.setattr("app.portfolio.simulation.now", lambda: now() + timedelta(minutes=1))
        assert journal.post(PATH, json=cmd).json()["error"] == "plan_expired"
    journal.post(PATH, json=cmd)
    with Session(db) as s, s.begin():
        s.get(Simulation, cmd["plan_id"]).expires_at = now() - timedelta(seconds=1)
    assert journal.get(PATH).json()["runs"][0]["status"] == "skipped"
    reader = Reader()
    process_simulation(db, SETTINGS, reader)
    assert not reader.calls
    assert all(row["result"]["reason"] == "expired" for row in journal.get(PATH).json()["runs"][0]["items"])


def test_switched_account_never_sees_or_processes_previous_journal(journal, db):
    cmd = preview(journal)
    journal.post(PATH, json=cmd)
    with Session(db) as s, s.begin():
        profile = s.get(FeeProfile, 1)
        profile.revision, profile.account_tag = "e" * 32, "other-account"
    assert journal.get(PATH).json()["runs"] == []
    assert journal.post(PATH, json=dict(cmd, account_revision="e" * 32)).json()["error"] == "plan_expired"
    reader = Reader()
    process_simulation(db, SETTINGS, reader)
    assert not reader.calls
    with Session(db) as s:
        assert s.get(Simulation, cmd["plan_id"]).results[0]["reason"] == "account_changed"


def test_changed_terms_stop_one_line_only(journal, db):
    journal.post(PATH, json=preview(journal))
    with Session(db) as s, s.begin():
        s.get(Snapshot, ("LATER", "TQOB")).accrued_interest = D(12)
    reader = Reader()
    for _ in range(2):
        process_simulation(db, SETTINGS, reader)
    run = journal.get(PATH).json()["runs"][0]
    assert run["items"][0]["result"]["reason"] == "terms_changed"
    assert run["status"] == "partial" and run["filled"] == 1


def test_visible_depth_is_capped_by_price_and_line_ceiling():
    terms = Terms(D(1000), D(5), 1, D("0.01"))
    asks = [Ask(D(81), 10), Ask(D(80), 2), Ask(D(79), 1)]
    line = dict(ask_pct="80", total="3500.00", lots=4)
    fill = match_line(line, terms, asks, D("0.1"))
    assert fill["lots"] == 3 and fill["reason"] == "insufficient_depth"
    assert [level["price_pct"] for level in fill["levels"]] == [79, 80]
    assert fill["total"] == D("2407.41")
    fill = match_line(dict(line, total="1599.99"), terms, asks, D("0.1"))
    assert fill["lots"] == 1 and fill["reason"] == "line_budget"
