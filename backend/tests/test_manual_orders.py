"""Entire execution suite runs on synthetic books, mock transport and isolated SQLite."""
from datetime import timedelta
from decimal import Decimal as D
import json
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.bcs.client import AUTH, BcsReadOnly, BrokerError
from app.integrations.bcs.orders import BcsTrading, LimitBuy, ORDERS, SEARCH, report
from app.market.sync import now
from app.portfolio.execution_worker import heartbeat, step
from app.portfolio.models import BrokerOrder, Cash, TradingGate
from app.portfolio.review_worker import process_review
from test_bond_selection import db
from test_order_reviews import PATH, prepare
from test_simulation import REV, SETTINGS, journal
from test_trade_confirmation import (ACCESS, CONFIRM, LOCK, SETUP, TAG, UNLOCK, Broker,
                                     bind_synthetic_account)

BASE = "/api/portfolio/trade/"
ORD = BASE + "orders"
ARM = BASE + "arm"
STOP = BASE + "stop"
CANCEL = BASE + "cancel"


class Exchange(Broker):
    def __init__(self, mode="full"):
        super().__init__(mode)
        self.writes = []
        self.reads = []
        self.current = ("open", 0, None)

    def require_empty_book_of_orders(self):
        if self.mode == "external":
            raise BrokerError("active_orders")

    def buy(self, buy):
        self.writes.append(buy)
        if self.mode == "timeout":
            raise BrokerError("network_error")
        if self.mode == "crash":
            raise SystemExit()
        return self.current

    def status(self, buy):
        self.reads.append(buy.client_id)
        if self.mode == "missing":
            raise BrokerError("unexpected_status")
        return self.current

    def cancel(self, buy, cancel_id):
        self.writes.append(cancel_id)
        if self.mode == "cancel_timeout":
            raise BrokerError("network_error")
        return ("cancelled", self.current[1], self.current[2])


def state(api):
    return api.get(ORD).json()


def latest(api):
    return state(api)["orders"][0]


def arm(api, db, monkeypatch):
    access = api.post(ACCESS, json=SETUP).json()
    monkeypatch.setattr(SETTINGS, "manual_trading", True)
    heartbeat(db, TAG, ["TQOB"], restart=True)
    data = dict(account_revision=REV, generation=access["generation"], epoch=state(api)["epoch"],
                action="enable_manual_buys")
    assert api.post(ARM, json=data).json() == {"recorded": True}
    assert api.post(ARM, json=data).json()["error"] == "stopped"
    return access["generation"]


@pytest.fixture
def buy(journal, db, monkeypatch):
    generation = arm(journal, db, monkeypatch)
    body = prepare(journal)
    assert journal.post(PATH, json=body).status_code == 200
    assert process_review(db, SETTINGS, Exchange())
    row, = journal.get(PATH).json()["reviews"]
    return dict(account_revision=REV, generation=generation, review_id=row["id"], terms=row["terms"],
                confirm=True, epoch=state(journal)["epoch"], action="send_limit_day_buy")


def send(api, buy):
    assert api.post(ORD, json=buy).json() == {"recorded": True}


def cancel_body(api, buy):
    return dict(account_revision=REV, generation=buy["generation"], client_id=latest(api)["client_id"],
                action="cancel_remainder")


def test_no_worker_no_permission_no_live_enrollment(journal, db, monkeypatch):
    data = dict(action="enable_manual_buys", account_revision=REV, generation="e"*32, epoch="a"*32)
    assert journal.post(ARM, json=data).status_code == 403
    monkeypatch.setattr(SETTINGS, "manual_trading", True)
    assert journal.post(ACCESS, json=SETUP).json()["error"] == "enroll_offline"
    assert journal.post(ARM, json=data).status_code == 403
    assert journal.post(STOP, headers={"Origin": "http://other.invalid"}).status_code == 403
    assert journal.post(STOP).json() == dict(stopped=True, outstanding=False)
    assert not state(journal)["online"]


def test_cannot_repurpose_local_confirmation_or_change_order(journal, db, buy):
    for key in ("lots", "price", "cancel_id"):
        assert journal.post(ORD, json=dict(buy, **{key: 1})).status_code == 422
    assert journal.post(ORD, json=dict(buy, confirm=False)).json()["error"] == "explicit_confirmation"
    assert journal.post(ORD, json=dict(buy, terms="b"*64)).json()["error"] == "review_changed"
    assert journal.post(ORD, json=dict(buy, generation="f"*32)).status_code == 403
    assert journal.post(ORD, json=dict(buy, epoch="f"*32)).json()["error"] == "stopped"
    assert journal.post(CONFIRM, json={k:v for k,v in buy.items() if k not in ("action","epoch")}).json()["pending"]
    assert journal.post(ORD, json=buy).json()["error"] == "decision_recorded"
    assert not state(journal)["orders"]


@pytest.mark.parametrize("mode,reason", [
    ("moved", "price_changed"), ("thin", "insufficient_depth"), ("external", "active_orders"),
    ("other", "account_changed"), ("unavailable", "confirmation_unavailable"), ("locked", "insufficient_funds"),
    ("changed", "limits_changed"), ("stale", "stale_book")])
def test_preflight_fails_closed(journal, db, buy, mode, reason):
    send(journal, buy)
    broker = Exchange(mode)
    step(db, SETTINGS, broker)
    assert not broker.writes
    assert latest(journal)["state"] == "blocked" and latest(journal)["reason"] == reason


@pytest.mark.parametrize("when", ["before", "during", "restart", "logout", "offline"])
def test_stop_prevents_late_send_and_stale_commands(journal, db, buy, when):
    send(journal, buy)
    broker = Exchange()
    if when == "before":
        assert journal.post(STOP).json()["stopped"]
    elif when == "during":
        broker.require_empty_book_of_orders = lambda: journal.post(STOP)
    elif when == "restart":
        heartbeat(db, TAG, ["TQOB"], restart=True)
    elif when == "offline":
        with Session(db) as session, session.begin():
            session.get(TradingGate, 1).heartbeat = now() - timedelta(minutes=1)
    else:
        journal.post(LOCK)
    step(db, SETTINGS, broker)
    assert not broker.writes and latest(journal)["state"] == "blocked"
    assert not state(journal)["armed"]
    assert not journal.post(ORD, json=buy).json().get("recorded")


def test_single_submit_partial_cancel_after_stop_and_no_duplicate(journal, db, buy):
    send(journal, buy)
    assert journal.post(ORD, json=buy).json()["error"] == "order_pending"
    assert journal.get(PATH).json()["reviews"][0]["real_order"]
    assert journal.post(PATH, json=dict(action="dismiss", review_id=buy["review_id"],
                                         account_revision=REV)).json()["error"] == "decision_recorded"
    broker = Exchange()
    step(db, SETTINGS, broker)
    assert latest(journal)["state"] == "open" and state(journal)["busy"]
    original = broker.writes[0]
    assert original.quantity == 2 and original.price == D(80) and original.board == "TQOB"
    broker.current = ("partial", 1, "79")
    step(db, SETTINGS, broker)
    assert latest(journal)["filled"] == 1
    assert journal.post(STOP).json() == dict(stopped=True, outstanding=True)
    cancel = cancel_body(journal, buy)
    assert journal.post(CANCEL, json=dict(cancel, client_id=str(uuid4()))).json()["error"] == "cannot_cancel"
    assert journal.post(CANCEL, json=cancel).json()["recorded"]
    assert journal.post(CANCEL, json=cancel).json()["error"] == "cannot_cancel"
    step(db, SETTINGS, broker)
    step(db, SETTINGS, broker)
    result = latest(journal)
    assert result["state"] == "cancelled" and result["filled"] == 1 and not result["active"]
    assert len(broker.writes) == 2 and broker.writes[1] != original.client_id
    with Session(db) as session:
        assert session.get(Cash, "R").amount == 10000
        assert session.scalar(select(BrokerOrder)).cancel_id == broker.writes[1]


@pytest.mark.parametrize("mode", ["timeout", "crash"])
def test_lost_response_or_process_only_get_after_restart(journal, db, buy, mode):
    send(journal, buy)
    broker = Exchange(mode)
    if mode == "crash":
        with pytest.raises(SystemExit):
            step(db, SETTINGS, broker)
    else:
        step(db, SETTINGS, broker)
    assert latest(journal)["state"] == "unknown"
    heartbeat(db, TAG, ["TQOB"], restart=True)
    broker.mode = "missing"
    step(db, SETTINGS, broker)
    assert state(journal)["busy"] and not state(journal)["armed"]
    broker.mode, broker.current = "full", ("filled", 2, "79.01")
    step(db, SETTINGS, broker)
    assert latest(journal)["state"] == "filled"
    assert broker.reads == [broker.writes[0].client_id]*2 and len(broker.writes) == 1


@pytest.mark.parametrize("case", ["filled", "expired", "timeout"])
def test_cancel_rechecks_status_and_never_replays(journal, db, buy, case):
    send(journal, buy)
    broker = Exchange()
    step(db, SETTINGS, broker)
    assert journal.post(CANCEL, json=cancel_body(journal, buy)).json()["recorded"]
    if case == "filled":
        broker.current = ("filled", 2, "79")
    if case == "expired":
        journal.post(LOCK)
    if case == "timeout":
        broker.mode = "cancel_timeout"
    step(db, SETTINGS, broker)
    step(db, SETTINGS, broker)
    assert len(broker.writes) == (2 if case == "timeout" else 1)
    if case == "timeout":
        assert latest(journal)["reason"] == "cancel_uncertain"
        assert not latest(journal)["can_cancel"]


def sample(buy):
    return dict(clientOrderId=buy.client_id, data=[dict(orderStatus="0", orderType="2", side="1",
        ticker=buy.ticker, classCode=buy.board, price=buy.price, timeInForce=1, orderQuantity=2,
        executedQuantity=0, remainedQuantity=2)])


def test_wire_contract_decimal_and_single_attempt():
    buy = LimitBuy(str(uuid4()), "TEST", "TQOB", 2, D("79.12345678"))
    calls = []

    def handle(req):
        calls.append(req.url.path)
        if req.url.path == AUTH:
            assert b"client_id=trade-api-write" in req.content
            return httpx.Response(200, json=dict(access_token="fake", expires_in=600, token_type="Bearer"))
        if req.url.path == SEARCH:
            assert json.loads(req.content) == dict(orderStatus=[3])
            return httpx.Response(200, json=dict(records=[], totalPages=0, totalRecords=0))
        if req.url.path == ORDERS:
            assert req.method == "GET" and dict(req.url.params) == dict(orderId=buy.client_id, orderIdType="1")
            return httpx.Response(404)
        if req.url.path == ORDERS + "/sync":
            assert json.loads(req.content, parse_float=D) == dict(clientOrderId=buy.client_id, side="1",
                orderType="2", timeInForce="1", orderQuantity=2, ticker="TEST", classCode="TQOB", price=buy.price)
            return httpx.Response(429)
        assert req.url.path == ORDERS + "/cancel/sync"
        assert json.loads(req.content) == dict(orderId=buy.client_id, orderIdType="1", clientOrderId=cancel_id)
        return httpx.Response(401)

    cancel_id = str(uuid4())
    transport = httpx.MockTransport(handle)
    with BcsTrading("fiction", transport=transport) as broker:
        broker.verify_authorization()
        broker.require_empty_book_of_orders()
        with pytest.raises(BrokerError):
            broker.buy(buy)
        with pytest.raises(BrokerError):
            broker.status(buy)
        with pytest.raises(BrokerError):
            broker.cancel(buy, cancel_id)
    with BcsReadOnly("fiction", transport=transport) as reader:
        with pytest.raises(BrokerError):
            reader._read("POST", ORDERS + "/sync")
    assert calls == [AUTH, SEARCH, ORDERS + "/sync", ORDERS, ORDERS + "/cancel/sync"]


def test_report_rejects_foreign_or_inconsistent_fills():
    buy = LimitBuy(str(uuid4()), "TEST", "TQOB", 2, D("79"))
    data = sample(buy)
    assert report(data, buy) == ("open", 0, None)
    for patch in (dict(ticker="OTHER"), dict(side="2"), dict(price=80), dict(orderStatus="2"),
                  dict(orderStatus="5"), dict(executedQuantity=True), dict(orderQuantity=3)):
        with pytest.raises(BrokerError):
            report(dict(data, data=[dict(data["data"][0], **patch)]), buy)
    for patch in (dict(originalClientOrderId=str(uuid4())), dict(data=[]), dict(data=data["data"]*2)):
        with pytest.raises(BrokerError):
            report(dict(data, **patch), buy, lookup=True)
    with pytest.raises(BrokerError):
        LimitBuy(str(uuid4()), "TEST", "TQOB", 2, D("79.123456789"))


def test_stop_after_durable_claim_prevents_network_write(journal, db, buy, monkeypatch):
    from app.portfolio import execution_worker
    send(journal, buy)
    broker = Exchange()
    handoff = execution_worker.handoff

    def stop_then_check(*args):
        journal.post(STOP)
        return handoff(*args)

    monkeypatch.setattr(execution_worker, "handoff", stop_then_check)
    step(db, SETTINGS, broker)
    assert not broker.writes and latest(journal)["state"] == "blocked"


def test_access_closed_or_wrong_account_cannot_cancel(journal, db, buy):
    send(journal, buy)
    broker = Exchange()
    step(db, SETTINGS, broker)
    body = cancel_body(journal, buy)
    journal.post(LOCK)
    assert journal.post(CANCEL, json=body).status_code == 403
    new = journal.post(ACCESS, json=UNLOCK).json()
    assert not state(journal)["armed"]
    assert journal.post(CANCEL, json=dict(body, generation=new["generation"])).json()["recorded"]
    broker.mode = "other"
    step(db, SETTINGS, broker)
    assert len(broker.writes) == 1 and not broker.reads and state(journal)["busy"]


def test_old_review_not_sendable_after_rearming(journal, db, buy):
    journal.post(STOP)
    data = dict(account_revision=REV, generation=buy["generation"], epoch=state(journal)["epoch"],
                action="enable_manual_buys")
    assert journal.post(ARM, json=data).json()["recorded"]
    assert journal.post(ORD, json=dict(buy, epoch=state(journal)["epoch"])).json()["error"] == "prepare_again"


def test_bad_active_order_search_response_is_not_empty():
    for value in (dict(totalRecords=1, totalPages=1, records=[{}]),
                  dict(totalRecords=False, totalPages=0, records=[]), dict(records=[])):
        def handle(req):
            return httpx.Response(200, json=dict(access_token="fake", expires_in=600, token_type="Bearer")
                                  if req.url.path == AUTH else value)
        with BcsTrading("fiction", transport=httpx.MockTransport(handle)) as broker:
            broker.verify_authorization()
            with pytest.raises(BrokerError, match="active_orders"):
                broker.require_empty_book_of_orders()


def test_http_lifecycle_with_distinct_creation_lookup_and_cancel_ids():
    buy = LimitBuy(str(uuid4()), "TEST", "TQOB", 2, D(79))
    cancellation = str(uuid4())

    def handle(req):
        if req.url.path == AUTH:
            return httpx.Response(200, json=dict(access_token="fake", expires_in=600, token_type="Bearer"))
        data = sample(buy)
        row = data["data"][0]
        row["price"] = 79
        if req.url.path == ORDERS:
            data.update(clientOrderId=str(uuid4()), originalClientOrderId=buy.client_id)
            row.update(orderStatus="1", executedQuantity=1, remainedQuantity=1, averagePrice=78)
        elif req.url.path == ORDERS + "/cancel/sync":
            data.update(clientOrderId=cancellation, originalClientOrderId=buy.client_id)
            row.update(orderStatus="4", executedQuantity=1, remainedQuantity=0, averagePrice=78)
        return httpx.Response(200, json=data)

    with BcsTrading("fiction", transport=httpx.MockTransport(handle)) as broker:
        broker.verify_authorization()
        assert broker.buy(buy) == ("open", 0, None)
        assert broker.status(buy) == ("partial", 1, "78")
        assert broker.cancel(buy, cancellation) == ("cancelled", 1, "78")
