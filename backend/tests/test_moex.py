from decimal import Decimal
import json
import errno
import socket
import ssl

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.integrations.moex.client import MoexClient, MarketError, table, json_safe
from app.main import create_app

SECID = "SU26238RMFS4"
BOARD = "TQOB"


def block(columns, rows):
    return {"columns": columns, "data": rows}


def snapshot():
    return {
        "securities": block(["FACEVALUE", "SECID", "BOARDID", "ISIN", "LOTSIZE",
            "FACEUNIT", "ACCRUEDINT", "MINSTEP", "COUPONVALUE", "CURRENCYID", "SHORTNAME",
            "FACEVALUEONSETTLEDATE"], [[700, SECID, BOARD, SECID, 1, "SUR", 8.13, 0.01,
                                      None, "SUR", "Synthetic", 650]]),
        "marketdata": block(["SECID", "BOARDID", "LAST", "YIELD", "UPDATETIME"],
                            [[SECID, BOARD, 98.42, 14.11, "12:00:00"]]),
    }


def test_bond_identity_units_and_decimal():
    def handler(req):
        assert req.method == "GET" and req.url.host == "iss.moex.com"
        assert req.url.path.endswith("/TQOB/securities/SU26238RMFS4.json")
        assert req.url.params["iss.only"] == "securities,marketdata"
        assert "Authorization" not in req.headers
        return httpx.Response(200, json=snapshot())
    with MoexClient(transport=httpx.MockTransport(handler)) as client:
        value = client.bond(SECID, BOARD)
    assert value["nominal"] == Decimal("700")
    assert value["nominal_on_settlement"] == Decimal("650")
    assert value["accrued_interest"] == Decimal("8.13")
    assert value["last_price_pct"] == Decimal("98.42")
    assert value["coupon_amount"] is None
    assert value["face_currency"] == "SUR"
    assert not value["execution_ready"] and value["market_data_delayed"]
    assert json_safe(value)["accrued_interest"] == "8.13"


def test_empty_market_not_zero():
    payload = snapshot()
    payload["marketdata"]["data"] = []
    with MoexClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
        value = client.bond(SECID, BOARD)
    assert value["last_price_pct"] is None and not value["market_row_available"]


@pytest.mark.parametrize("changes,code", [
    ({"BOARDID":"TQCB"}, "instrument_identity_mismatch"),
    ({"LOTSIZE":0}, "invalid_lot"),
    ({"ISIN":None}, "missing_isin"),
    ({"FACEVALUE":None}, "missing_nominal"),
    ({"FACEVALUE":-1}, "invalid_number_FACEVALUE"),
    ({"ACCRUEDINT":"8"}, "invalid_number_ACCRUEDINT"),
    ({"FACEUNIT":None}, "missing_face_currency"),
])
def test_bad_bond(changes, code):
    payload = snapshot()
    sec = payload["securities"]
    for key, value in changes.items():
        sec["data"][0][sec["columns"].index(key)] = value
    with MoexClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
        with pytest.raises(MarketError, match=code):
            client.bond(SECID, BOARD)


def test_invalid_instrument_does_not_send_request():
    with MoexClient(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request"))) as client:
        with pytest.raises(MarketError, match="invalid_instrument"):
            client.bond("../secret", BOARD)
        with pytest.raises(MarketError, match="invalid_instrument"):
            client.bond(SECID, "TQBR")


@pytest.mark.parametrize("value", [
    {"columns":["A","a"],"data":[[1,2]]},
    {"columns":["A","B"],"data":[[1]]},
    {"columns":[],"data":[]}, {"columns":["A"],"data":None}
])
def test_bad_tables(value):
    with pytest.raises(MarketError, match="invalid_table"):
        table({"securities":value}, "securities")


def test_schedule_preserves_unknown_coupon_and_paginates():
    offsets = []
    def handler(req):
        assert req.url.path == f"/iss/securities/{SECID}/bondization.json"
        start = int(req.url.params["start"])
        offsets.append(start)
        rows = [["2027-01-01", None], ["2027-07-01", 41.25]] if start == 0 else []
        return httpx.Response(200, json={"coupons":block(["coupondate","value"], rows)})
    with MoexClient(transport=httpx.MockTransport(handler), pause=lambda _: None) as client:
        result = client.schedule(SECID, "coupons")
    assert result.pagination_finished and result.stop == "empty_page"
    assert offsets == [0,2]
    assert result.rows[0]["VALUE"] is None and result.rows[1]["VALUE"] == Decimal("41.25")


def test_schedule_cursor_end():
    def handler(req):
        return httpx.Response(200, json={
            "amortizations":block(["amortdate","value"], [["2027-01-01", 200]]),
            "amortizations.cursor":block(["INDEX","TOTAL","PAGESIZE"], [[0,1,20]])})
    with MoexClient(transport=httpx.MockTransport(handler)) as client:
        result = client.schedule(SECID, "amortizations")
    assert result.pagination_finished and result.stop == "cursor_end" and result.pages == 1


def test_repeated_schedule_page_not_complete():
    def handler(req):
        return httpx.Response(200, json={"offers":block(["offerdate"], [["2027-01-01"]])})
    with MoexClient(transport=httpx.MockTransport(handler), pause=lambda _: None) as client:
        result = client.schedule(SECID, "offers")
    assert result.stop == "overlapping_page" and not result.pagination_finished


def test_schedule_cap_not_complete():
    def handler(req):
        return httpx.Response(200, json={"coupons":block(["value"], [[int(req.url.params["start"])]])})
    with MoexClient(transport=httpx.MockTransport(handler), pause=lambda _: None) as client:
        result = client.schedule(SECID, "coupons", max_pages=2)
    assert result.stop == "page_limit" and not result.pagination_finished


def test_bad_cursor_offset():
    def handler(req):
        return httpx.Response(200, json={"coupons":block(["value"], [[1]]),
             "coupons.cursor":block(["INDEX","TOTAL","PAGESIZE"], [[1,2,20]])})
    with MoexClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MarketError, match="invalid_schedule_cursor"):
            client.schedule(SECID, "coupons")


@pytest.mark.parametrize("status", [302, 403, 429, 500])
def test_upstream_status_sanitized(status):
    def handler(req):
        return httpx.Response(status, text="private", headers={"Location":"https://example.com"})
    with MoexClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MarketError, match=f"moex_http_{status}") as err:
            client.bond(SECID, BOARD)
    assert "private" not in str(err.value)


def test_api_returns_decimal_string_and_trading_disabled(tmp_path, monkeypatch):
    def factory(**kwargs):
        return MoexClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=snapshot())))
    monkeypatch.setattr("app.main.MoexClient", factory)
    with TestClient(create_app(Settings(database_url=f"sqlite:///{tmp_path / 'test.sqlite'}"))) as client:
        response = client.get(f"/api/market/bonds/{SECID}?board={BOARD}")
        assert response.status_code == 200 and response.json()["accrued_interest"] == "8.13"
        assert response.json()["execution_ready"] is False
        assert client.get(f"/api/market/bonds/{SECID}?board=TQBR").status_code == 400
        assert client.post("/api/orders").status_code == 404


def test_api_upstream_failure(tmp_path, monkeypatch):
    def factory(**kwargs):
        return MoexClient(transport=httpx.MockTransport(lambda _: httpx.Response(500, text="private")))
    monkeypatch.setattr("app.main.MoexClient", factory)
    with TestClient(create_app(Settings(database_url=f"sqlite:///{tmp_path / 'test.sqlite'}"))) as client:
        response = client.get(f"/api/market/bonds/{SECID}")
    assert response.status_code == 502 and response.json() == {"error":"moex_http_500"}


@pytest.mark.parametrize("exception,code", [
    (httpx.ConnectTimeout("private"), "moex_connect_timeout"),
    (httpx.ReadTimeout("private"), "moex_read_timeout"),
    (httpx.ProxyError("private"), "moex_proxy_error"),
    (httpx.RemoteProtocolError("private"), "moex_protocol_error"),
    (httpx.ConnectError("private"), "moex_connect_error"),
    (httpx.ConnectError("CERTIFICATE_VERIFY_FAILED private"), "moex_tls_certificate_error"),
    (httpx.ConnectError("Temporary failure in name resolution private"), "moex_dns_error"),
])
def test_network_errors_are_distinguished(exception, code):
    def handler(req):
        raise exception
    with MoexClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MarketError, match=code) as err:
            client.bond(SECID, BOARD)
    assert "private" not in str(err.value)


@pytest.mark.parametrize("cause,code", [
    (socket.gaierror(-2, "private"), "moex_dns_error"),
    (ssl.SSLCertVerificationError("private"), "moex_tls_certificate_error"),
    (ssl.SSLError("private"), "moex_tls_error"),
    (ConnectionRefusedError(errno.ECONNREFUSED, "private"), "moex_connection_refused"),
    (ConnectionResetError(errno.ECONNRESET, "private"), "moex_connection_reset"),
    (OSError(errno.ENETUNREACH, "private"), "moex_route_unreachable"),
])
def test_wrapped_network_errors(cause, code):
    def handler(req):
        raise httpx.ConnectError("private") from cause
    with MoexClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MarketError, match=code) as err:
            client.probe()
    assert "private" not in str(err.value)


def test_public_probe_uses_official_index():
    def handler(req):
        assert req.url.host == "iss.moex.com"
        assert req.url.path == "/iss/index.json"
        assert req.url.params["iss.only"] == "engines"
        assert "Authorization" not in req.headers
        return httpx.Response(200, json={"engines":block(["name"], [["stock"]])})
    with MoexClient(transport=httpx.MockTransport(handler)) as client:
        client.probe()


def test_api_network_failure(tmp_path, monkeypatch):
    def handler(req):
        raise httpx.ConnectTimeout("private")
    def factory(**kwargs):
        assert kwargs["trust_env"] is True
        return MoexClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("app.main.MoexClient", factory)
    with TestClient(create_app(Settings(database_url=f"sqlite:///{tmp_path / 'test.sqlite'}",
                                        moex_trust_env=True))) as client:
        response = client.get(f"/api/market/bonds/{SECID}")
    assert response.status_code == 502
    assert response.json() == {"error":"moex_connect_timeout"}


def test_moex_default_direct_tls_and_opt_in(monkeypatch):
    options = []
    class FakeClient:
        def __init__(self, **kwargs):
            options.append(kwargs)
        def close(self):
            pass
    monkeypatch.setattr("app.integrations.moex.client.httpx.Client", FakeClient)
    with MoexClient():
        pass
    with MoexClient(trust_env=True):
        pass
    assert [entry["trust_env"] for entry in options] == [False, True]
    assert all(isinstance(entry["verify"], ssl.SSLContext)
               and entry["verify"].verify_mode == ssl.CERT_REQUIRED
               and entry["verify"].check_hostname
               and not entry["follow_redirects"] for entry in options)


def test_moex_rejects_modified_root(monkeypatch, tmp_path):
    root = tmp_path / "root.pem"
    root.write_text("-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n", encoding="ascii")
    monkeypatch.setattr("app.integrations.moex.client.ROOT_CA", root)
    with pytest.raises(MarketError, match="moex_ca_configuration_error"):
        MoexClient()


def test_bad_proxy_config_is_sanitized(monkeypatch):
    def fail(**kwargs):
        raise ValueError("private proxy configuration")
    monkeypatch.setattr("app.integrations.moex.client.httpx.Client", fail)
    with pytest.raises(MarketError, match="moex_environment_configuration_error") as err:
        MoexClient(trust_env=True)
    assert "private" not in str(err.value)
