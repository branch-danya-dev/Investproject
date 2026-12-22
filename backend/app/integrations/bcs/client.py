"""BCS read-only connector. Private responses stay in the local process."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import json
from time import monotonic, sleep

import httpx

BASE = "https://be.broker.ru"
AUTH = "/trade-api-keycloak/realms/tradeapi/protocol/openid-connect/token"
PORTFOLIO = "/trade-api-bff-portfolio/api/v1/portfolio"
LIMITS = "/trade-api-bff-limit/api/v1/limits"
TRADES = "/trade-api-bff-trade-details/api/v1/trades/search"


class BrokerError(Exception):
    """Stable, sanitized error. Never includes broker payloads or credentials."""
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class TradeHistory:
    records: list[dict]
    reported_total: int
    complete_pages: bool


def _object(response: httpx.Response) -> dict:
    try:
        value = json.loads(response.content, parse_float=Decimal, parse_constant=lambda _: None)
    except (ValueError, UnicodeError):
        raise BrokerError("invalid_response") from None
    if not isinstance(value, dict):
        raise BrokerError("invalid_response")
    return value


class BcsReadOnly:
    def __init__(self, refresh_token: str, *, transport=None, clock=monotonic, pause=sleep):
        if not refresh_token.strip():
            raise BrokerError("token_required")
        self._refresh = refresh_token.strip()
        self._access = None
        self._expires = 0.0
        self._clock = clock
        self._pause = pause
        self._http = httpx.Client(base_url=BASE, timeout=httpx.Timeout(10, connect=5),
                                  follow_redirects=False, trust_env=False, transport=transport)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._access = None
        self._refresh = ""
        self._http.close()

    def _send(self, method, path, **kwargs):
        try:
            return self._http.request(method, path, **kwargs)
        except httpx.RequestError:
            raise BrokerError("network_error") from None

    @staticmethod
    def _check(response):
        if response.status_code == 200:
            return
        codes = {400: "bad_request", 401: "unauthorized", 403: "forbidden",
                 429: "rate_limited"}
        raise BrokerError(codes.get(response.status_code, "broker_unavailable" if
                                    response.status_code >= 500 else "unexpected_status"))

    def _authorize(self):
        if self._access and self._clock() < self._expires:
            return
        response = self._send("POST", AUTH, data={"client_id": "trade-api-read",
                              "grant_type": "refresh_token", "refresh_token": self._refresh})
        if response.status_code == 400:
            raise BrokerError("refresh_rejected")
        self._check(response)
        payload = _object(response)
        token, ttl = payload.get("access_token"), payload.get("expires_in")
        rotated = payload.get("refresh_token")
        if isinstance(rotated, str) and rotated:
            self._refresh = rotated
        if not isinstance(token, str) or not token or type(ttl) is not int or ttl <= 0:
            raise BrokerError("invalid_token_response")
        if payload.get("token_type", "").lower() != "bearer":
            raise BrokerError("invalid_token_response")
        self._access = token
        self._expires = self._clock() + max(0, ttl - 60)

    def _read(self, method, path, **kwargs):
        # Only documented read endpoints are permitted, even for POST search.
        if (method, path) not in {("GET", PORTFOLIO), ("GET", LIMITS), ("POST", TRADES)}:
            raise BrokerError("endpoint_not_allowed")
        refreshed = False
        for attempt in range(3):
            self._authorize()
            response = self._send(method, path, headers={"Authorization": "Bearer " + self._access,
                                  "Accept": "application/json"}, **kwargs)
            if response.status_code == 401 and not refreshed and attempt < 2:
                self._access = None
                refreshed = True
                continue
            if response.status_code == 429 and attempt < 2:
                value = response.headers.get("Retry-After", "")
                delay = int(value) if value.isascii() and value.isdigit() and len(value) <= 5 else 2 ** attempt
                if delay > 10:
                    raise BrokerError("rate_limited")
                self._pause(max(1, delay))
                continue
            self._check(response)
            return _object(response)
        raise BrokerError("broker_unavailable")

    def portfolio(self):
        data = self._read("GET", PORTFOLIO)
        if not data:
            raise BrokerError("invalid_response")
        # No guess about valuation fields until a real response is inspected.
        return data

    def limits(self):
        data = self._read("GET", LIMITS)
        for key in ("depoLimit", "moneyLimits"):
            if not isinstance(data.get(key), list) or not all(isinstance(row, dict) for row in data[key]):
                raise BrokerError("invalid_limits")
        return data

    def trades(self, start: datetime, end: datetime, *, max_pages=10):
        if start.tzinfo is None or end.tzinfo is None or start >= end or not 1 <= max_pages <= 10:
            raise BrokerError("invalid_period")
        def utc(dt):
            return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        records = []
        first_total = None
        first_pages = None
        for page in range(max_pages):
            if page:
                self._pause(0.35)
            data = self._read("POST", TRADES, params={"page": page, "size": 100,
                              "sort": "tradeDateTime,desc"}, json={"startDateTime": utc(start),
                              "endDateTime": utc(end)})
            rows, total, pages = data.get("records"), data.get("totalRecords"), data.get("totalPages")
            if (not isinstance(rows, list) or len(rows) > 100 or
                not all(isinstance(row, dict) for row in rows) or type(total) is not int or
                type(pages) is not int or total < 0 or pages < 0):
                raise BrokerError("invalid_history")
            if first_total is None:
                first_total, first_pages = total, pages
            if total != first_total or pages != first_pages:
                return TradeHistory(records, first_total, False)
            records.extend(rows)
            if page + 1 >= pages:
                return TradeHistory(records, total, len(records) == total and total < 1000)
            if not rows:
                break
        return TradeHistory(records, first_total or 0, False)


def recent_period(days: int):
    end = datetime.now(timezone.utc)
    return end - timedelta(days=days), end
