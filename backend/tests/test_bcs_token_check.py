"""Token validation has an isolated transport, no real token and no network in these tests."""
from codecs import BOM_UTF8
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.config import Settings
from app.integrations.bcs import token_check
from app.integrations.bcs.client import AUTH, BASE, PORTFOLIO, LIMITS, BrokerError
from app.integrations.bcs.orders import ORDERS, SEARCH
from app.integrations.bcs.token_check import Probe, ProbeTransport, check
from app.market.models import Base
from app.market.sync import now
from app.portfolio.fees import account_tag
from app.portfolio.models import Control, FeeProfile, TradingGate

CONFIG = Settings(database_url="sqlite://")
IDENTITY = [dict(agreementId="fixture", account="imaginary", subAccountId="fixture")]
FAKE = b"synthetic-token"
AUTH_OK = dict(token_type="Bearer", access_token="synthetic-access", refresh_token="rotated", expires_in=600)


@pytest.fixture
def database(monkeypatch):
    for name in ("BCS_READ_ONLY_REFRESH_TOKEN","BCS_VERIFIED_PERCENT_BOARDS","BCS_TRADE_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        session.add(Control(id=1, state="idle"))
        session.add(FeeProfile(id=1, account_tag=account_tag(IDENTITY), revision="a"*32, checked_at=now()))
    yield engine
    engine.dispose()


@pytest.mark.parametrize("pipe", [FAKE, FAKE + b"\r\n", BOM_UTF8 + FAKE, BOM_UTF8 + FAKE + b"\r\n"])
def test_only_auth_portfolio_limits_no_writes_or_secret_output(database, capsys, pipe):
    requests, sql = [], []
    event.listen(database, "before_cursor_execute", lambda c, cu, query, *_: sql.append(query))

    def handle(req):
        requests.append((req.method, req.url.path))
        if req.url.path == AUTH:
            assert parse_qs(req.content.decode()) == {
                "client_id":["trade-api-write"], "grant_type":["refresh_token"], "refresh_token":[FAKE.decode()]}
            return httpx.Response(200, json=AUTH_OK)
        assert req.headers["authorization"] == "Bearer synthetic-access"
        if req.url.path == PORTFOLIO:
            return httpx.Response(200, json=IDENTITY)
        return httpx.Response(200, json={"moneyLimits":[], "depoLimit":[]})

    assert check(database, CONFIG, transport=httpx.MockTransport(handle)) == "ready_without_token"
    assert not requests
    result = check(database, CONFIG, BytesIO(pipe), transport=httpx.MockTransport(handle))
    assert result == "match_read_only_check"
    assert requests == [("POST", AUTH), ("GET", PORTFOLIO), ("GET", LIMITS)]
    assert sql and all(statement.startswith("SELECT ") for statement in sql)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("method,url", [
    ("POST", BASE+ORDERS+"/sync"), ("POST", BASE+ORDERS+"/cancel/sync"), ("GET", BASE+ORDERS),
    ("POST", BASE+SEARCH), ("GET", BASE+PORTFOLIO+"?x=1"), ("POST", BASE+PORTFOLIO),
    ("GET", BASE+AUTH), ("POST", "https://not-bcs.invalid"+AUTH), ("GET", "http://be.broker.ru"+LIMITS),
])
def test_transport_rejects_all_other_requests(method, url):
    def never(req):
        pytest.fail("Unexpected upstream request")
    with ProbeTransport(httpx.MockTransport(never)) as transport:
        with pytest.raises(BrokerError, match="probe_denied"):
            transport.handle_request(httpx.Request(method, url))
    with Probe("fake", transport=httpx.MockTransport(never)) as probe:
        assert not hasattr(probe, "buy") and not hasattr(probe, "cancel")


@pytest.mark.parametrize("value", [
    b"", b" ", FAKE+b"\nx", b"a"*16385, b"\xff", FAKE+b"  ", BOM_UTF8,
    BOM_UTF8*2 + FAKE, FAKE + BOM_UTF8, FAKE + BOM_UTF8 + FAKE,
    BOM_UTF8 + b"a"*16385, BOM_UTF8 + b"a"*16384 + b"\r\nx", FAKE + b"\r", FAKE + b"\n\n",
])
def test_invalid_input_never_leaves_process(database, value):
    assert check(database, CONFIG, BytesIO(value), transport=httpx.MockTransport(
        lambda req: pytest.fail("No network allowed"))) == "invalid_input"


@pytest.mark.parametrize("failure", ["different", "multiple", "timeout", "redirect", "denied", "bad_limits", "changed"])
def test_fail_closed_and_redacted(database, failure, capsys):
    paths = []

    def handle(req):
        paths.append(req.url.path)
        if req.url.path == AUTH:
            if failure == "timeout":
                raise httpx.ReadTimeout("fake-token-secret")
            if failure == "denied":
                return httpx.Response(400, json={"error_description":"fake-token-secret"})
            if failure == "redirect":
                return httpx.Response(307, headers={"Location":BASE+ORDERS+"/sync"})
            return httpx.Response(200, json=AUTH_OK)
        if req.url.path == PORTFOLIO:
            other = [dict(IDENTITY[0], account="other")]
            return httpx.Response(200, json=other if failure=="different" else
                                   IDENTITY+other if failure=="multiple" else IDENTITY)
        if failure == "changed":
            with Session(database) as s, s.begin():
                s.get(FeeProfile, 1).revision = "f"*32
        return httpx.Response(200, json={} if failure=="bad_limits" else dict(moneyLimits=[], depoLimit=[]))

    outcome = check(database, CONFIG, BytesIO(FAKE), transport=httpx.MockTransport(handle))
    assert outcome in ("broker_unavailable", "account_mismatch", "not_ready", "access_denied")
    assert paths == [AUTH, PORTFOLIO, LIMITS][:len(paths)]
    if failure in ("multiple", "different"):
        assert outcome == "account_mismatch" and LIMITS not in paths
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("condition", ["stale", "trading", "worker", "read_token"])
def test_refuse_unsafe_context_before_reading_input(database, condition, monkeypatch):
    settings = CONFIG.model_copy(update={"manual_trading":condition=="trading"})
    with Session(database) as session, session.begin():
        if condition=="stale":
            session.get(FeeProfile,1).checked_at = now() - timedelta(days=1)
        if condition=="worker":
            session.add(TradingGate(id=1, epoch="a"*32, heartbeat=now(), boards=[]))
    if condition=="read_token":
        monkeypatch.setenv("BCS_READ_ONLY_REFRESH_TOKEN","synthetic")
    stream = BytesIO(FAKE)
    assert check(database, settings, stream) == "not_ready" and stream.tell() == 0


def test_cli_disallows_secret_arguments_and_hides_internal_errors(monkeypatch, capsys):
    monkeypatch.setattr(token_check, "sys", SimpleNamespace(argv=["check", "--token", "do-not-output"]))
    assert token_check.main() == 2 and capsys.readouterr().out == "invalid_input\n"

    def broken(settings):
        raise ValueError("private message")
    monkeypatch.setattr(token_check, "make_engine", broken)
    monkeypatch.setattr(token_check.sys, "argv", ["check","--check-only"])
    assert token_check.main() == 1 and capsys.readouterr().out == "check_failed\n"


@pytest.mark.parametrize("condition", ["stale", "worker", "mixed", "order"])
def test_local_removal_guard_needs_no_live_profile_or_credentials(database, condition, monkeypatch, capsys):
    with Session(database) as s, s.begin():
        s.get(FeeProfile, 1).checked_at = now() - timedelta(days=1)
        if condition == "worker":
            s.add(TradingGate(id=1, epoch="b"*32, heartbeat=now(), boards=[]))
    if condition == "mixed":
        monkeypatch.setenv("BCS_TRADE_TOKEN_FILE", "unexpected")
    if condition == "order":
        # A nonempty active-order lookup must veto removal.
        monkeypatch.setattr(Session, "scalar", lambda *args: "open")
    monkeypatch.setattr(token_check, "sys", SimpleNamespace(argv=["check", "--can-remove"]))
    monkeypatch.setattr(token_check, "Settings", lambda: CONFIG)
    monkeypatch.setattr(token_check, "make_engine", lambda settings: database)
    monkeypatch.setattr(token_check, "Probe", lambda *args: pytest.fail("No network"))
    assert token_check.main() == (0 if condition == "stale" else 1)
    assert capsys.readouterr().out == ("removal_allowed\n" if condition == "stale" else "not_ready\n")
