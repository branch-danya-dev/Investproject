"""Synthetic-only approval tests. No BCS credentials or trading client."""
from datetime import timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import test_simulation
from app.integrations.bcs.client import BrokerError
from app.main import create_app
from app.market.sync import now
from app.portfolio import auth
from app.portfolio.confirmation_worker import process_confirmation
from app.portfolio.fees import account_tag
from app.portfolio.models import (Cash, LocalAuth, OrderConfirmation, OrderReview, TradeAccess,
                                  FeeProfile, Operation, Simulation)
from app.portfolio.review_worker import process_review
from app.portfolio.trade_auth import COOKIE
from app.portfolio.worker import check_line
from test_bond_selection import db, HEADERS, ORIGIN
from test_order_reviews import prepare, PATH, PLAN
from test_simulation import REV, Reader, SETTINGS, journal

ACCESS = "/api/portfolio/trade/access"
LOCK = "/api/portfolio/trade/lock"
CONFIRM = "/api/portfolio/trade/confirm"
PASSWORD = "synthetic-only-password"
SETUP = dict(action="setup", account_revision=REV, new_password=PASSWORD, repeat=PASSWORD)
UNLOCK = dict(action="unlock", account_revision=REV, password=PASSWORD)
IDENTITY = [dict(agreementId="fixture", account="fiction", subAccountId="test-only")]
TAG = account_tag(IDENTITY)


@pytest.fixture(autouse=True)
def bind_synthetic_account(monkeypatch):
    monkeypatch.setattr(test_simulation, "TAG", TAG)


class Broker(Reader):
    def portfolio(self):
        self.calls.append("account")
        return [] if self.mode == "other" else IDENTITY

    def limits(self):
        self.calls.append("funds")
        if self.mode == "unavailable":
            raise BrokerError("invalid_limits")
        balance = dict(currencyCode="SUR", exchange="MOEX", quantity=dict(type="T1", value=10000), locked=0)
        if self.mode == "locked":
            balance["locked"] = 9000
        if self.mode == "changed":
            balance["quantity"]["value"] = 9999
        if self.mode == "unknown":
            balance.pop("locked")
        return dict(moneyLimits=[balance], depoLimit=[])

    def market_book(self, *args, **kwargs):
        data = super().market_book(*args, **kwargs)
        if self.mode == "moved":
            data["book"]["asks"][0]["price"] = D("79.1")
        return data


def ready(api, db):
    access = api.post(ACCESS, json=SETUP).json()
    body = prepare(api)
    assert api.post(PATH, json=body).json()["reviews"][0]["terms"] is None
    assert process_review(db, SETTINGS, Reader())
    row, = api.get(PATH).json()["reviews"]
    assert row["status"] == "checked" and not row["confirmation"]
    return dict(account_revision=REV, generation=access["generation"], review_id=row["id"],
                terms=row["terms"], confirm=True)


def decision(api):
    return api.get(PATH).json()["reviews"][0]["confirmation"]


def test_private_enrollment_no_secret_echo_and_distinct_password(journal, db):
    assert not journal.get(ACCESS).json()["configured"]
    assert journal.post(ACCESS, headers={"origin": "http://other.invalid"}, json=SETUP).status_code == 403
    assert journal.post(ACCESS, headers={"X-Portfolio-Request": ""}, json=SETUP).status_code == 401
    for extra in (dict(unexpected=PASSWORD), dict(action=[]), dict(new_password=123)):
        response = journal.post(ACCESS, json=dict(SETUP, **extra))
        assert response.status_code == 400 and PASSWORD not in response.text
    assert journal.post(ACCESS, content=b"[" * 15000, headers={"content-type":"application/json"}).status_code == 413
    assert journal.post(ACCESS, json=dict(SETUP, repeat="different")).json()["error"] == "password_length"
    assert journal.post(ACCESS, json=dict(SETUP, new_password="test", repeat="test")).json()["error"] == "password_length"
    with Session(db) as s, s.begin():
        s.add(LocalAuth(id=1, password_hash=auth.password_hash(PASSWORD)))
    assert journal.post(ACCESS, json=SETUP).json()["error"] == "password_reused"
    longer = PASSWORD + " separate"
    result = journal.post(ACCESS, json=dict(SETUP, new_password=longer, repeat=longer))
    assert result.json()["unlocked"] and PASSWORD not in result.text
    assert all(v in result.headers["set-cookie"] for v in ("HttpOnly", "SameSite=strict", "Max-Age=300"))
    assert journal.post(ACCESS, json=SETUP).json()["error"] == "access_changed"
    with Session(db) as s:
        row = s.get(TradeAccess, TAG)
        assert PASSWORD not in row.password_hash and row.session_digest != result.cookies[COOKIE]
        assert auth.verify_password(longer, row.password_hash)


def test_separate_auth_required_and_one_decision_per_exact_draft(db, journal):
    body = ready(journal, db)
    before = journal.get(PLAN).json()
    with TestClient(create_app(SETTINGS, db), base_url=ORIGIN, headers=HEADERS) as other:
        assert not other.get(ACCESS).json()["unlocked"]
        assert other.post(CONFIRM, json=body).status_code == 403
    for extra in (dict(price=2), dict(lots=3), dict(confirm="yes"), dict(action="send")):
        assert journal.post(CONFIRM, json=dict(body, **extra)).status_code == 422
    assert journal.post(CONFIRM, json=dict(body, confirm=False)).json()["error"] == "explicit_confirmation"
    assert journal.post(CONFIRM, json=dict(body, terms="e"*64)).json()["error"] == "review_changed"
    assert journal.post(CONFIRM, json=dict(body, generation="e"*32)).status_code == 403
    assert journal.post(CONFIRM, json=body, headers={"origin": "null"}).status_code == 403
    assert decision(journal) is None
    assert journal.post(CONFIRM, json=body).json() == dict(pending=True, execution_ready=False)
    assert journal.post(CONFIRM, json=body).json()["error"] == "decision_recorded"
    assert decision(journal)["status"] == "pending"
    broker = Broker()
    assert check_line(db, SETTINGS, broker)
    assert broker.calls == ["account", "funds", "LATER"]
    assert process_confirmation(db, SETTINGS, broker) is None
    approved = decision(journal)
    assert approved["status"] == "confirmed" and D(approved["result"]["available"]) == 3300
    assert D(approved["result"]["total"]) == D("1591.59")
    assert journal.post(CONFIRM, json=body).json()["error"] == "decision_recorded"
    assert journal.get(PLAN).json() == before and not journal.get(PATH).json()["execution_ready"]
    with Session(db) as s:
        assert s.get(Cash,"R").amount == 10000 and not s.scalar(select(Simulation))
        assert len(s.scalars(select(Operation)).all()) == len(s.scalars(select(OrderConfirmation)).all()) == 1
    with TestClient(create_app(SETTINGS, db), base_url=ORIGIN, headers=HEADERS) as restarted:
        assert decision(restarted) == approved
        assert restarted.post(CONFIRM, json=body).status_code == 403


@pytest.mark.parametrize("mode,reason", [
    ("moved", "price_changed"), ("expensive", "above_limit"), ("thin", "insufficient_depth"),
    ("other", "account_changed"), ("locked", "insufficient_funds"), ("changed", "limits_changed"),
    ("unknown", "limits_changed"), ("stale", "stale_book"), ("unavailable", "confirmation_unavailable")])
def test_changes_after_click_never_confirm(db, journal, mode, reason):
    body = ready(journal, db)
    assert journal.post(CONFIRM, json=body).json()["pending"]
    reader = Broker(mode)
    process_confirmation(db, SETTINGS, reader)
    rejected = decision(journal)
    assert rejected["status"] == "blocked" and rejected["result"]["reason"] == reason
    assert not rejected["result"]["confirmed"]
    assert journal.post(CONFIRM, json=body).json()["error"] == "decision_recorded"
    assert process_confirmation(db, SETTINGS, reader) is None


def test_revoke_during_read_and_rotated_password(journal, db):
    body = ready(journal, db)
    journal.post(CONFIRM, json=body)

    class Closing(Broker):
        def limits(self):
            assert not journal.post(LOCK).json()["unlocked"]
            return super().limits()

    assert process_confirmation(db, SETTINGS, Closing())
    assert decision(journal)["result"]["reason"] == "approval_expired"
    assert not journal.get(ACCESS).json()["unlocked"]
    new = PASSWORD + " updated"
    change = dict(UNLOCK, action="change", new_password=new, repeat=new)
    assert journal.post(ACCESS, json=dict(change, password="wrong")).json()["error"] == "wrong_password"
    assert journal.post(ACCESS, json=change).json()["unlocked"]
    assert journal.post(CONFIRM, json=body).status_code == 403
    journal.post(LOCK)
    assert journal.post(ACCESS, json=UNLOCK).json()["error"] == "wrong_password"
    assert journal.post(ACCESS, json=dict(UNLOCK, password=new)).json()["unlocked"]


def test_rate_limit_does_not_lock_portfolio(journal, db):
    body = ready(journal, db)
    for _ in range(5):
        journal.post(ACCESS, json=dict(UNLOCK, password="incorrect"))
    assert journal.post(ACCESS, json=UNLOCK).json()["error"] == "access_limited"
    assert journal.post(CONFIRM, json=body).status_code == 403
    assert journal.get(PLAN).status_code == 200 and not journal.get(ACCESS).json()["unlocked"]
    with Session(db) as s, s.begin():
        s.get(TradeAccess, TAG).locked_until = now() - timedelta(seconds=1)
    assert journal.post(ACCESS, json=UNLOCK).json()["unlocked"]


@pytest.mark.parametrize("case", ["session", "draft", "account", "balance", "dismissed"])
def test_changed_context_before_click(journal, db, case):
    body = ready(journal, db)
    with Session(db) as s, s.begin():
        if case == "session":
            s.get(TradeAccess, TAG).expires_at = now() - timedelta(seconds=1)
        elif case == "draft":
            s.get(OrderReview, body["review_id"]).expires_at = now() - timedelta(seconds=1)
        elif case == "account":
            s.get(FeeProfile, 1).revision = "f"*32
        elif case == "balance":
            s.get(Cash,"R").locked = D(1000)
        else:
            s.get(OrderReview, body["review_id"]).dismissed_at = now()
    response = journal.post(CONFIRM, json=body)
    assert response.status_code == 403 or "error" in response.json()
    assert decision(journal) is None
    assert not process_confirmation(db, SETTINGS, Broker())


def test_two_fresh_snapshots_share_the_plan_budget(db, journal, monkeypatch):
    from app.market.models import AskSnapshot
    from test_order_reviews import SAVE

    monkeypatch.setitem(SAVE["strategy"], "opening", "1700")
    first = ready(journal, db)
    with Session(db) as s, s.begin():
        book = s.get(AskSnapshot, ("LATER", "TQOB"))
        book.source_time = book.finished_at = now()
    command = dict(action="plan", account_revision=REV, revision=journal.get(PLAN).json()["revision"])
    line, = journal.post(PLAN, json=command).json()["plan"]["items"]
    journal.post(PATH, json=dict(action="prepare", review_id=line["review_id"], account_revision=REV))
    assert process_review(db, SETTINGS, Reader())
    other, original = journal.get(PATH).json()["reviews"]
    second = dict(first, review_id=other["id"], terms=other["terms"])
    assert journal.post(CONFIRM, json=dict(second, terms=original["terms"])).json()["error"] == "review_changed"
    assert journal.post(CONFIRM, json=first).json()["pending"]
    assert journal.post(CONFIRM, json=second).json()["error"] == "shared_budget"
    assert process_confirmation(db, SETTINGS, Broker())
    assert journal.post(CONFIRM, json=second).json()["error"] == "shared_budget"


def test_expiry_during_final_recheck(db, journal, monkeypatch):
    body = ready(journal, db)
    assert journal.post(CONFIRM, json=body).json()["pending"]

    class SlowBroker(Broker):
        def market_book(self, *args, **kwargs):
            result = super().market_book(*args, **kwargs)
            monkeypatch.setattr("app.portfolio.confirmation_worker.now", lambda: now() + timedelta(seconds=40))
            return result

    assert process_confirmation(db, SETTINGS, SlowBroker())
    assert decision(journal)["result"]["reason"] == "expired"


def test_changed_positions_do_not_write_the_live_snapshot(db, journal):
    body = ready(journal, db)
    journal.post(CONFIRM, json=body)

    class MovedBroker(Broker):
        def limits(self):
            data = super().limits()
            data["depoLimit"] = [dict(ticker="OTHER", classCode="TQOB", exchange="MOEX",
                instrumentType="BOND", quantity=dict(type="T1", value=1))]
            return data

    assert process_confirmation(db, SETTINGS, MovedBroker())
    assert decision(journal)["result"]["reason"] == "limits_changed"
    assert journal.get(PLAN).json()["summary"]["available"] == "3300.00"


def test_viewer_session_logout_revokes_pending_approval(db, journal):
    with Session(db) as s, s.begin():
        s.add(LocalAuth(id=1, password_hash=auth.password_hash(PASSWORD+" viewer")))
    settings = SETTINGS.model_copy(update={"portfolio_access":"password"})
    with TestClient(create_app(settings, db), base_url=ORIGIN, headers=HEADERS) as client:
        assert client.post(ACCESS, json=SETUP).status_code == 401
        assert client.post("/api/portfolio/login",json={"password": PASSWORD+" viewer"}).status_code == 200
        body = ready(client, db)
        assert client.post(CONFIRM, json=body).json()["pending"]
        client.post("/api/portfolio/logout")
        reader = Broker()
        assert process_confirmation(db, settings, reader) and not reader.calls
        assert client.post("/api/portfolio/login",json={"password": PASSWORD+" viewer"}).status_code == 200
        assert not client.get(ACCESS).json()["unlocked"]
        assert decision(client)["result"]["reason"] == "approval_expired"
