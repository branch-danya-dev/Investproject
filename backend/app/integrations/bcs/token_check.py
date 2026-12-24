"""One-off credential check. No order client, worker, web listener or persistent secret."""
from codecs import BOM_UTF8
import hmac
import os
import re
import sys
from datetime import timedelta

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import make_engine
from app.integrations.bcs.client import AUTH, BASE, PORTFOLIO, LIMITS, BcsReadOnly, BrokerError
from app.market.sync import aware, now
from app.portfolio.fees import current_profile, account_tag
from app.portfolio.models import BrokerOrder, TradingGate

# An exact transport allowlist also covers accidental use of the inherited market/search APIs.
ALLOWED = frozenset({("POST", BASE + AUTH), ("GET", BASE + PORTFOLIO), ("GET", BASE + LIMITS)})
MAX_LENGTH = 16384


class ProbeTransport(httpx.BaseTransport):
    def __init__(self, transport=None):
        self.transport = transport if transport is not None else httpx.HTTPTransport(
            verify=True, trust_env=False, retries=0)
        self.sent = set()

    def handle_request(self, request):
        pair = request.method, str(request.url)
        if pair not in ALLOWED or pair in self.sent or request.headers.get("host") != "be.broker.ru":
            raise BrokerError("probe_denied")
        self.sent.add(pair)
        return self.transport.handle_request(request)

    def close(self):
        self.transport.close()


class Probe(BcsReadOnly):
    # Exchange the trading credential with its own OAuth client, then read only.
    _client_id = "trade-api-write"

    def __init__(self, token, *, transport=None):
        super().__init__(token, transport=ProbeTransport(transport))


def binding(engine, settings, *, removal=False):
    if settings.manual_trading or any(os.environ.get(name) for name in (
            "BCS_READ_ONLY_REFRESH_TOKEN", "BCS_VERIFIED_PERCENT_BOARDS", "BCS_TRADE_TOKEN_FILE")):
        return None
    with Session(engine) as session, session.begin():
        if engine.dialect.name == "postgresql":
            session.execute(text("SET TRANSACTION READ ONLY"))
        gate = session.get(TradingGate, 1)
        if gate and gate.heartbeat and now() - aware(gate.heartbeat) < timedelta(seconds=30):
            return None
        if session.scalar(select(BrokerOrder.review_id).where(BrokerOrder.ended_at.is_(None)).limit(1)):
            return None
        # Removal must remain possible if broker access has expired.
        if removal:
            return True
        profile = current_profile(session, settings)
        return (profile.account_tag, profile.revision) if profile else None


def check(engine, settings, stream=None, *, transport=None):
    before = binding(engine, settings)
    if not before:
        return "not_ready"
    if stream is None:
        return "ready_without_token"
    # Older Windows launchers may prefix their pipe with one UTF-8 preamble.
    # Allow CRLF and read one extra byte to detect truncation at the limit.
    raw = stream.read(len(BOM_UTF8) + MAX_LENGTH + 3).removeprefix(BOM_UTF8)
    token = raw[:-2] if raw.endswith(b"\r\n") else raw.removesuffix(b"\n")
    if len(token) > MAX_LENGTH or not re.fullmatch(rb"[A-Za-z0-9._~+/:=-]+", token):
        return "invalid_input"
    try:
        with Probe(token.decode("ascii"), transport=transport) as broker:
            broker.verify_authorization()
            actual = account_tag(broker.portfolio())
            if not actual or not hmac.compare_digest(actual, before[0]):
                return "account_mismatch"
            broker.limits()
    except BrokerError as exc:
        if exc.code in ("refresh_rejected", "unauthorized", "forbidden", "invalid_token_response"):
            return "access_denied"
        return "broker_unavailable"
    if before != binding(engine, settings):
        return "not_ready"
    return "match_read_only_check"


def main():
    args = sys.argv[1:]
    if args not in (["--check-only"], ["--can-remove"], ["--stdin"]) or (args == ["--stdin"] and sys.stdin.isatty()):
        print("invalid_input")
        return 2
    try:
        settings = Settings()
        engine = make_engine(settings)
        try:
            if args == ["--can-remove"]:
                code = "removal_allowed" if binding(engine, settings, removal=True) else "not_ready"
            else:
                code = check(engine, settings, sys.stdin.buffer if args == ["--stdin"] else None)
        finally:
            engine.dispose()
    except Exception:
        # Never include token fields, response bodies, account identifiers or connection details.
        code = "check_failed"
    print(code, flush=True)
    return 0 if code in ("ready_without_token", "match_read_only_check", "removal_allowed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
