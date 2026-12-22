from decimal import Decimal
import json

import httpx
import pytest

from app.integrations.bcs.client import AUTH, QUOTES, ORDER_BOOK, BcsReadOnly, BrokerError

TICKER = "SU26238RMFS4"
BOARD = "TQOB"


def auth():
    return httpx.Response(200, json={"access_token":"synthetic", "expires_in":3600,
                                    "token_type":"Bearer"})


def test_market_quote_and_book_requests():
    def handler(req):
        if req.url.path == AUTH:
            return auth()
        assert req.headers["Authorization"] == "Bearer synthetic"
        if req.url.path == QUOTES:
            assert req.method == "POST"
            assert json.loads(req.content) == {"instruments":[{"ticker":TICKER,"classCode":BOARD}]}
            return httpx.Response(200, json={"records":[{"ticker":TICKER,"classCode":BOARD,"last":98.42}]})
        assert req.url.path == ORDER_BOOK and req.method == "GET"
        assert dict(req.url.params) == {"ticker":TICKER,"classCode":BOARD,"depth":"5"}
        return httpx.Response(200, json={"ticker":TICKER,"classCode":BOARD,
             "bids":[{"price":98.4,"quantity":1}],"asks":[{"price":98.5,"quantity":2}]})
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as client:
        quote = client.market_quote(TICKER, BOARD)
        book = client.market_book(TICKER, BOARD)
    assert quote["quote"]["last"] == Decimal("98.42") and not quote["execution_ready"]
    assert book["book"]["bids"][0]["price"] == Decimal("98.4") and not book["execution_ready"]


def test_empty_quotes_and_book():
    def handler(req):
        if req.url.path == AUTH:
            return auth()
        if req.url.path == QUOTES:
            return httpx.Response(200, json={"records":[]})
        return httpx.Response(200, json={"ticker":TICKER,"classCode":BOARD,"bids":[],"asks":[]})
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as client:
        assert client.market_quote(TICKER, BOARD) is None
        assert not client.market_book(TICKER, BOARD)["book"]["bids"]


@pytest.mark.parametrize("level", [{"price":0,"quantity":1}, {"price":98,"quantity":0},
                                   {"price":"98","quantity":1}, {"price":98,"quantity":True}])
def test_bad_book_level(level):
    def handler(req):
        return auth() if req.url.path == AUTH else httpx.Response(200, json={
            "ticker":TICKER,"classCode":BOARD,"bids":[level],"asks":[]})
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BrokerError, match="invalid_book_level"):
            client.market_book(TICKER, BOARD)


def test_quote_wrong_identity():
    def handler(req):
        return auth() if req.url.path == AUTH else httpx.Response(200, json={
            "records":[{"ticker":"OTHER","classCode":BOARD}]})
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BrokerError, match="quote_identity_mismatch"):
            client.market_quote(TICKER, BOARD)


def test_invalid_market_request_no_network():
    with BcsReadOnly("seed", transport=httpx.MockTransport(lambda _: pytest.fail("network"))) as client:
        with pytest.raises(BrokerError, match="invalid_depth"):
            client.market_book(TICKER, BOARD, depth=21)
        with pytest.raises(BrokerError, match="invalid_market_instrument"):
            client.market_quote("https://example.com", BOARD)
