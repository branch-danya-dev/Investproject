"""Only synthetic books, policies and accounts. No network or broker writes."""
from datetime import timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.books import process_batch
from app.main import create_app
from app.market.models import AskSnapshot, Snapshot
from app.market.sync import now
from app.portfolio.models import (Cash, FeeProfile, Operation, OrderReview, Position, ReinvestmentPolicy,
                                  SelectionLibrary, Simulation)
from app.portfolio.reinvestment_api import process, PlanningRequest
from app.portfolio.review_worker import process_review
from app.portfolio.worker import check_line
from test_bond_selection import db, HEADERS, ORIGIN, INPUT, LIMITS, corporate_market
from test_simulation import TAG, REV, SETTINGS, STRATEGY, journal, preview, Reader

PATH = "/api/portfolio/order-reviews"
PLAN = "/api/portfolio/reinvestment"
SAVE = dict(action="save", account_revision=REV, revision=None, library_revision="b" * 32,
            strategy=dict(STRATEGY, rule="test", opening="3300"))


def prepare(api):
    saved = api.post(PLAN, json=SAVE).json()
    request = dict(action="plan", account_revision=REV, revision=saved["revision"])
    plan = api.post(PLAN, json=request).json()["plan"]
    line = plan["items"][0]
    assert line["lots"] == 2 and line["secid"] == "LATER"
    return dict(action="prepare", review_id=line["review_id"], account_revision=REV)


def test_scoped_review_rechecks_visible_offer_once_without_reserving_money(journal, db):
    body = prepare(journal)
    before = journal.get(PLAN).json()
    assert journal.get(PATH).json()["reviews"] == []
    response = journal.post(PATH, json=body)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert TAG not in response.text and not response.json()["execution_ready"]
    assert response.json()["reviews"][0]["status"] == "pending"
    assert journal.post(PATH, json=body).json() == response.json()
    broker = Reader()
    process_batch(db, broker, simulation_step=lambda: check_line(db, SETTINGS, broker))
    assert broker.calls == ["LATER"]
    result = journal.get(PATH).json()
    row, = result["reviews"]
    assert row["status"] == "checked" and row["result"]["visible"] == 10
    assert D(row["item"]["total"]) == D("1611.61") and D(row["result"]["total"]) == D("1591.59")
    assert D(row["amount"]["accrued"]) == 10 and D(row["amount"]["fee"]) == D("1.61")
    assert journal.get(PLAN).json() == before and not result["execution_ready"]
    with Session(db) as s:
        assert not s.scalar(select(Position)) and not s.scalar(select(Simulation))
        assert s.get(Cash, "R").amount == 10000 and len(s.scalars(select(Operation)).all()) == 1
        assert s.get(AskSnapshot, ("LATER", "TQOB")).asks == [["80", 5]]
    with TestClient(create_app(SETTINGS, db), base_url=ORIGIN, headers=HEADERS) as restarted:
        assert restarted.get(PATH).json() == result
        assert restarted.post(PATH, json=body).json() == result
        closed = restarted.post(PATH, json=dict(body, action="dismiss")).json()
        assert closed["reviews"][0]["status"] == "dismissed"
        assert restarted.post(PATH, json=body).json() == closed


@pytest.mark.parametrize("mode,reason", [("thin", "insufficient_depth"), ("expensive", "above_limit"),
                                         ("stale", "stale_book"), ("down", "book_unavailable")])
def test_changed_book_blocks_review_without_substitution(db, journal, mode, reason):
    journal.post(PATH, json=prepare(journal))
    reader = Reader(mode)
    assert process_review(db, SETTINGS, reader) == (mode != "down")
    row, = journal.get(PATH).json()["reviews"]
    assert row["status"] == "blocked" and row["result"]["reason"] == reason
    assert row["item"]["lots"] == 2 and process_review(db, SETTINGS, reader) is None


def test_expiry_and_dismissal_prevent_late_read(journal, db):
    body = prepare(journal)
    journal.post(PATH, json=body)
    with Session(db) as s, s.begin():
        s.get(OrderReview, body["review_id"]).expires_at = now() - timedelta(seconds=1)
    reader = Reader()
    assert process_review(db, SETTINGS, reader) is None and not reader.calls
    assert journal.post(PATH, json=body).json()["reviews"][0]["status"] == "expired"


def test_recheck_during_book_read_and_dismissal_race(journal, db):
    body = prepare(journal)
    journal.post(PATH, json=body)

    class ClosingReader(Reader):
        def market_book(self, *args, **kwargs):
            journal.post(PATH, json=dict(body, action="dismiss"))
            return super().market_book(*args, **kwargs)

    assert process_review(db, SETTINGS, ClosingReader())
    row, = journal.get(PATH).json()["reviews"]
    assert row["status"] == "dismissed" and not row["result"] and not row["checked_at"]


@pytest.mark.parametrize("change,reason", [("cash", "plan_changed"), ("policy", "plan_changed"),
                                           ("library", "plan_changed"), ("terms", "terms_changed")])
def test_rechecks_after_enqueue(journal, db, change, reason):
    body = prepare(journal)
    journal.post(PATH, json=body)
    with Session(db) as s, s.begin():
        if change == "cash":
            s.get(Cash, "R").locked = D(1)
        elif change == "policy":
            s.get(ReinvestmentPolicy, TAG).enabled = False
        elif change == "library":
            s.get(SelectionLibrary, TAG).revision = "f"*32
        else:
            s.get(Snapshot, ("LATER", "TQOB")).accrued_interest = D("5.01")
    assert process_review(db, SETTINGS, Reader())
    row, = journal.get(PATH).json()["reviews"]
    assert row["status"] == "blocked" and row["result"]["reason"] == reason


def test_preview_simulation_account_switch_and_forbidden_actions(journal, db):
    assert journal.get(PATH, headers={"X-Portfolio-Request": ""}).status_code == 401
    original = preview(journal)
    fake = dict(action="prepare", account_revision=REV, review_id=original["plan_id"])
    assert journal.post(PATH, json=fake).json()["error"] == "plan_expired"
    assert journal.post(PATH, json=fake, headers={"origin": "http://other.invalid"}).status_code == 403
    for extra in (dict(price="99"), dict(lots=42), dict(action="submit"), dict(action="approve"),
                  dict(action="cancel"), dict(token="invalid"), dict(side="sell")):
        assert journal.post(PATH, json=dict(fake, **extra)).status_code == 422
    body = prepare(journal)
    sample = journal.post(PLAN, json=dict(SAVE, action="preview", revision=journal.get(PLAN).json()["revision"]))
    assert all("review_id" not in line for line in sample.json()["plan"]["items"])
    journal.post(PATH, json=body)
    with Session(db) as s, s.begin():
        profile = s.get(FeeProfile, 1)
        profile.account_tag, profile.revision = "another-account", "c" * 32
    assert journal.get(PATH).json()["reviews"] == []
    assert journal.post(PATH, json=body).json()["error"] == "account_changed"
    assert journal.post(PATH, json=dict(body, account_revision="c"*32)).json()["error"] == "plan_expired"
    reader = Reader()
    assert process_review(db, SETTINGS, reader) and not reader.calls


def test_expiry_during_read_rejects_an_otherwise_valid_book(journal, db, monkeypatch):
    body = prepare(journal)
    journal.post(PATH, json=body)

    class LateReader(Reader):
        def market_book(self, *args, **kwargs):
            book = super().market_book(*args, **kwargs)
            monkeypatch.setattr("app.portfolio.review_worker.now", lambda: now() + timedelta(seconds=40))
            return book

    assert process_review(db, SETTINGS, LateReader())
    row, = journal.get(PATH).json()["reviews"]
    assert row["status"] == "blocked" and row["result"] == {"reason": "expired"}


def test_dismiss_before_processing_and_reject_unknown_snapshot(journal, db):
    body = prepare(journal)
    assert journal.post(PATH, json=dict(body, review_id="0"*64)).json()["error"] == "plan_expired"
    assert journal.post(PATH, json=body).json()["reviews"][0]["status"] == "pending"
    dismissed = dict(body, action="dismiss")
    response = journal.post(PATH, json=dismissed).json()
    assert response["reviews"][0]["status"] == "dismissed"
    assert journal.post(PATH, json=dismissed).json() == response
    reader = Reader()
    assert process_review(db, SETTINGS, reader) is None and not reader.calls


def test_changed_balance_before_click_creates_no_draft(journal, db):
    body = prepare(journal)
    with Session(db) as s, s.begin():
        s.get(Cash, "R").locked = D(2000)
    assert journal.post(PATH, json=body).json()["error"] == "plan_changed"
    assert journal.get(PATH).json()["reviews"] == []


def test_corporate_review_rechecks_spread_on_independent_book(corporate_market, db, journal):
    from app.portfolio.order_reviews import change, ReviewCommand
    corporate_market.settings = SETTINGS

    with Session(db) as s, s.begin():
        s.get(SelectionLibrary, TAG).rules = [dict(name="test", criteria=dict(INPUT, corporate=LIMITS))]
    with Session(db) as s, s.begin():
        revision = process(s, corporate_market, PlanningRequest(**SAVE))["revision"]
    with Session(db) as s, s.begin():
        plan = process(s, corporate_market, PlanningRequest(action="plan", account_revision=REV, revision=revision))
        line, = plan["plan"]["items"]
        body = ReviewCommand(action="prepare", account_revision=REV, review_id=line["review_id"])
        assert change(s, corporate_market, s.get(FeeProfile, 1), body, now()) is None

    class WideReader(Reader):
        def market_book(self, *args, **kwargs):
            book = super().market_book(*args, **kwargs)
            book["book"]["bids"] = [dict(price=D("75"), quantity=8)]
            return book

    assert process_review(db, SETTINGS, WideReader())
    assert journal.get(PATH).json()["reviews"][0]["result"]["reason"] == "spread"
