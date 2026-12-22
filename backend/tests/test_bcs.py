from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import parse_qs

import httpx
import pytest

from app.integrations.bcs.client import (AUTH, LIMITS, PORTFOLIO, TRADES,
                                        BcsReadOnly, BrokerError)


def auth():
    return httpx.Response(200, json={"access_token": "access-secret", "expires_in": 3600,
                                    "token_type": "bearer", "refresh_token": "rotated-secret"})


def test_read_only_flow_and_decimal():
    paths = []
    def handler(req):
        paths.append(req.url.path)
        assert req.url.host == "be.broker.ru"
        if req.url.path == AUTH:
            assert req.method == "POST"
            assert parse_qs(req.content.decode()) == {"client_id": ["trade-api-read"],
                "grant_type": ["refresh_token"], "refresh_token": ["seed-secret"]}
            return auth()
        assert req.headers["Authorization"] == "Bearer access-secret"
        assert req.method == "GET"
        if req.url.path == PORTFOLIO:
            return httpx.Response(200, content=b'[{"value":100.01}]')
        return httpx.Response(200, json={"depoLimit": [], "moneyLimits": []})
    with BcsReadOnly("seed-secret", transport=httpx.MockTransport(handler)) as b:
        assert b.portfolio()[0]["value"] == Decimal("100.01")
        assert b.limits()["moneyLimits"] == []
    assert paths == [AUTH, PORTFOLIO, LIMITS]


def test_401_refresh_uses_rotated_token():
    count = 0
    def handler(req):
        nonlocal count
        if req.url.path == AUTH:
            count += 1
            if count == 2:
                assert parse_qs(req.content.decode())["refresh_token"] == ["rotated-secret"]
            return auth()
        return httpx.Response(401 if count == 1 else 200, json=[{"value": 1}])
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as b:
        assert b.portfolio() == [{"value": 1}]
    assert count == 2


def test_expiry_refresh():
    now = [0]
    calls = []
    def handler(req):
        calls.append(req.url.path)
        return auth() if req.url.path == AUTH else httpx.Response(200, json=[{"value": 1}])
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler), clock=lambda: now[0]) as b:
        b.portfolio()
        now[0] = 3600
        b.portfolio()
    assert calls.count(AUTH) == 2


def test_rate_limit_bounded():
    delays = []
    def handler(req):
        return auth() if req.url.path == AUTH else httpx.Response(429)
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler), pause=delays.append) as b:
        with pytest.raises(BrokerError, match="rate_limited"):
            b.portfolio()
    assert delays == [1, 2]


@pytest.mark.parametrize("status,code", [(403, "forbidden"), (500, "broker_unavailable"),
                                         (302, "unexpected_status")])
def test_errors_and_redirects(status, code):
    def handler(req):
        return auth() if req.url.path == AUTH else httpx.Response(status, json={"secret": "never print"},
            headers={"Location": "https://example.com/"})
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as b:
        with pytest.raises(BrokerError, match=code) as exc:
            b.portfolio()
        assert "secret" not in str(exc.value)


def test_rejected_refresh():
    with BcsReadOnly("seed", transport=httpx.MockTransport(lambda _: httpx.Response(400))) as b:
        with pytest.raises(BrokerError, match="refresh_rejected"):
            b.portfolio()


def test_no_trade_endpoint():
    with BcsReadOnly("seed", transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request"))) as b:
        with pytest.raises(BrokerError, match="endpoint_not_allowed"):
            b._read("POST", "/orders")


def test_invalid_limits_not_empty():
    def handler(req):
        return auth() if req.url.path == AUTH else httpx.Response(200, json={"depoLimit": []})
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as b:
        with pytest.raises(BrokerError, match="invalid_limits"):
            b.limits()


def test_history_pagination():
    def handler(req):
        if req.url.path == AUTH:
            return auth()
        assert req.url.path == TRADES and req.method == "POST"
        page = int(req.url.params["page"])
        return httpx.Response(200, json={"records": [{"tradeNum": 1 + page}], "totalRecords": 2, "totalPages": 2})
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler), pause=lambda _: None) as b:
        history = b.trades(datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 2, tzinfo=timezone.utc))
        assert history.complete_pages and len(history.records) == 2


def test_history_cap_marked_incomplete():
    def handler(req):
        return auth() if req.url.path == AUTH else httpx.Response(200, json={"records": [{"tradeNum": 1}],
            "totalRecords": 1000, "totalPages": 10})
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as b:
        result = b.trades(datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 2, tzinfo=timezone.utc), max_pages=1)
        assert not result.complete_pages


def test_network_error_sanitized():
    def handler(req):
        raise httpx.ConnectError("private secret", request=req)
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as b:
        with pytest.raises(BrokerError, match="network_error") as exc:
            b.portfolio()
        assert "secret" not in str(exc.value)


@pytest.mark.parametrize("body,expected", [
    ({"error":"invalid_grant","error_description":"Invalid refresh token"}, "reason=invalid_refresh_token"),
    ({"error":"private-id","error_description":"private-secret"}, "reason=unclassified"),
])
def test_auth_diagnostics_no_secret(body, expected):
    with BcsReadOnly("seed", transport=httpx.MockTransport(lambda _: httpx.Response(400, json=body))) as b:
        with pytest.raises(BrokerError) as exc:
            b.verify_authorization()
        assert "HTTP=400" in exc.value.diagnostic
        assert expected in exc.value.diagnostic
        assert "private" not in exc.value.diagnostic


@pytest.mark.parametrize("response,shape", [
    (httpx.Response(200, text="<html>private-secret</html>", headers={"Content-Type":"text/html"}), "shape=non_json"),
    (httpx.Response(200, json=[42]), "shape=array(items=1)"),
    (httpx.Response(200, json={}), "shape=object(fields=0)"),
    (httpx.Response(200, json=[{}]), "shape=array(items=1)"),
    (httpx.Response(200, json={"private-secret": 1}), "shape=object(fields=1)"),
])
def test_portfolio_diagnostic(response, shape):
    def handler(req):
        return auth() if req.url.path == AUTH else response
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as b:
        b.verify_authorization()
        with pytest.raises(BrokerError, match="invalid_response") as exc:
            b.portfolio()
        assert shape in exc.value.diagnostic
        assert "private" not in exc.value.diagnostic


def test_invalid_token_type_sanitized():
    with BcsReadOnly("seed", transport=httpx.MockTransport(lambda _: httpx.Response(
            200, json={"access_token":"secret","expires_in":3600,"token_type":None}))) as b:
        with pytest.raises(BrokerError, match="invalid_token_response") as exc:
            b.verify_authorization()
        assert exc.value.diagnostic == "field=token_type"


def test_numeric_expiry():
    with BcsReadOnly("seed", transport=httpx.MockTransport(lambda _: httpx.Response(
            200, content=b'{"access_token":"secret","expires_in":3600.0,"token_type":"Bearer"}'))) as b:
        b.verify_authorization()


@pytest.mark.parametrize("rows", [[], [{"value": 100}, {"value": 200}, {"value": 300}, {"value": 400}]])
def test_portfolio_array_contract(rows):
    def handler(req):
        return auth() if req.url.path == AUTH else httpx.Response(200, json=rows)
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as b:
        assert b.portfolio() == rows


def test_limits_still_requires_object():
    def handler(req):
        return auth() if req.url.path == AUTH else httpx.Response(200, json=[])
    with BcsReadOnly("seed", transport=httpx.MockTransport(handler)) as b:
        with pytest.raises(BrokerError, match="invalid_response"):
            b.limits()
