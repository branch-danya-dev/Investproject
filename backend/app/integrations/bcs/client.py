"""BCS read-only connector. Private responses stay in the local process."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import json
import re
from time import monotonic, sleep

import httpx

BASE = "https://be.broker.ru"
AUTH = "/trade-api-keycloak/realms/tradeapi/protocol/openid-connect/token"
PORTFOLIO = "/trade-api-bff-portfolio/api/v1/portfolio"
LIMITS = "/trade-api-bff-limit/api/v1/limits"
TRADES = "/trade-api-bff-trade-details/api/v1/trades/search"
# Public BCS docs confirm the read method; full prefix and wire model are
# corroborated by the third-party brokapi source, pending live verification.
OPERATIONS = "/trade-api-bff-nontrade-operations/api/v1/operations/search"
QUOTES = "/trade-api-market-data-connector/api/v1/quotes"
ORDER_BOOK = "/trade-api-market-data-connector/api/v1/order-book"


class BrokerError(Exception):
    """Stable, sanitized error. Never includes broker payloads or credentials."""
    def __init__(self, code: str, *, diagnostic: str = ""):
        self.code = code
        self.diagnostic = diagnostic
        super().__init__(code)


@dataclass(frozen=True)
class TradeHistory:
    records: list[dict]
    reported_total: int
    complete_pages: bool


@dataclass(frozen=True)
class OperationHistory:
    records: list[dict]
    pages_checked: int
    end_reason: str

    @property
    def reached_empty_page(self) -> bool:
        # A pagination observation, not proof of complete account history.
        return self.end_reason == "empty_page"


def _response_meta(response: httpx.Response) -> str:
    # Only controlled labels and counts; never echo headers or response bodies.
    media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    kind = ("json" if media == "application/json" or media.endswith("+json") else
            "html" if media == "text/html" else "text" if media == "text/plain" else
            "missing" if not media else "other")
    return f"HTTP={response.status_code}; content={kind}; bytes={len(response.content)}"


def _shape(value) -> str:
    if isinstance(value, dict):
        return f"object(fields={len(value)})"
    if isinstance(value, list):
        return f"array(items={len(value)})"
    if value is None:
        return "null"
    if isinstance(value, str):
        return "string"
    return "scalar"


def _decode(response: httpx.Response):
    try:
        value = json.loads(response.content, parse_float=Decimal, parse_constant=lambda _: None)
    except (ValueError, UnicodeError):
        raise BrokerError("invalid_response", diagnostic=_response_meta(response) + "; shape=non_json") from None
    return value


def _object(response: httpx.Response) -> dict:
    value = _decode(response)
    if not isinstance(value, dict):
        raise BrokerError("invalid_response", diagnostic=_response_meta(response) + "; shape=" + _shape(value))
    return value


def _portfolio_rows(response: httpx.Response) -> list[dict]:
    value = _decode(response)
    if not isinstance(value, list) or not all(isinstance(row, dict) and row for row in value):
        raise BrokerError("invalid_response", diagnostic=_response_meta(response) + "; expected=array_of_objects; shape=" + _shape(value))
    return value


def _auth_rejection(response: httpx.Response) -> str:
    # Keycloak may include secrets or identifiers in its message. Map only known
    # descriptions to fixed labels; do not print arbitrary error_description.
    meta = _response_meta(response)
    try:
        body = _object(response)
    except BrokerError as exc:
        return exc.diagnostic
    error = body.get("error")
    description = body.get("error_description")
    reason = "unclassified"
    if isinstance(description, str):
        normalized = description.strip().lower()
        reason = {
            "invalid refresh token": "invalid_refresh_token",
            "token is not active": "token_not_active",
            "session not active": "session_not_active",
            "invalid token": "invalid_token",
            "token expired": "token_expired",
            "refresh token expired": "token_expired",
            "invalid token issuer": "invalid_issuer",
            "invalid token audience": "invalid_audience",
            "invalid token type": "invalid_token_type",
            "token client and authorized client don't match": "client_mismatch",
            "maximum allowed refresh token reuse exceeded": "refresh_reuse_exceeded",
        }.get(normalized, "unclassified")
    known_errors = ("invalid_grant", "invalid_client", "invalid_request", "unauthorized_client")
    safe_error = error if isinstance(error, str) and error in known_errors else "other"
    return f"{meta}; oauth_error={safe_error}; reason={reason}"


class BcsReadOnly:
    _client_id = "trade-api-read"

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
                                    response.status_code >= 500 else "unexpected_status"),
                          diagnostic=_response_meta(response))

    def _authorize(self):
        if self._access and self._clock() < self._expires:
            return
        response = self._send("POST", AUTH, data={"client_id": self._client_id,
                              "grant_type": "refresh_token", "refresh_token": self._refresh})
        if response.status_code == 400:
            raise BrokerError("refresh_rejected", diagnostic=_auth_rejection(response))
        self._check(response)
        payload = _object(response)
        token, ttl = payload.get("access_token"), payload.get("expires_in")
        token_type = payload.get("token_type")
        if not isinstance(token, str) or not token or not token.isascii() or any(ch.isspace() for ch in token):
            raise BrokerError("invalid_token_response", diagnostic="field=access_token")
        if type(ttl) not in (int, Decimal) or not 0 < ttl <= 86400:
            raise BrokerError("invalid_token_response", diagnostic="field=expires_in")
        if not isinstance(token_type, str) or token_type.lower() != "bearer":
            raise BrokerError("invalid_token_response", diagnostic="field=token_type")
        rotated = payload.get("refresh_token")
        if isinstance(rotated, str) and rotated:
            self._refresh = rotated
        self._access = token
        self._expires = self._clock() + max(0, float(ttl) - 60)

    def verify_authorization(self):
        """Exchange the token independently, without revealing it."""
        self._authorize()

    def _read(self, method, path, **kwargs):
        # Only explicitly allowed read endpoints, including POST searches.
        if (method, path) not in {("GET", PORTFOLIO), ("GET", LIMITS), ("POST", TRADES), ("POST", OPERATIONS), ("POST", QUOTES), ("GET", ORDER_BOOK)}:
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
            return _portfolio_rows(response) if path == PORTFOLIO else _object(response)
        raise BrokerError("broker_unavailable")

    def portfolio(self) -> list[dict]:
        # Real BCS response: array of entries, not a single object.
        # Do not infer the meaning of individual rows, currencies or balances yet.
        return self._read("GET", PORTFOLIO)

    def limits(self):
        data = self._read("GET", LIMITS)
        for key in ("depoLimit", "moneyLimits"):
            if not isinstance(data.get(key), list) or not all(isinstance(row, dict) for row in data[key]):
                raise BrokerError("invalid_limits", diagnostic=f"field={key}; shape=" + _shape(data.get(key)))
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
                raise BrokerError("invalid_history", diagnostic="records=" + _shape(rows) + "; totalRecords=" + _shape(total) + "; totalPages=" + _shape(pages))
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


    def operations(self, start: datetime, end: datetime, *, max_pages=10, page_size=50):
        """Read-only diagnostic; never interpret returned records as settled cash."""
        if (start.utcoffset() is None or end.utcoffset() is None or start >= end or
                type(max_pages) is not int or not 1 <= max_pages <= 10 or
                type(page_size) is not int or not 1 <= page_size <= 100):
            raise BrokerError("invalid_period")

        def utc(dt):
            return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

        body = {"startDateTime": utc(start), "endDateTime": utc(end)}
        records: list[dict] = []
        previous_pages: list[list[dict]] = []
        seen_ids: set[str] = set()
        for page in range(max_pages):
            if page:
                self._pause(0.4)
            data = self._read("POST", OPERATIONS, params={"page": page, "size": page_size}, json=body)
            rows = data.get("records")
            reported_size = data.get("pageSize")
            if (not isinstance(rows, list) or len(rows) > page_size or
                    not all(isinstance(row, dict) and row for row in rows) or
                    (reported_size is not None and
                     (type(reported_size) is not int or not 0 <= reported_size <= 100))):
                raise BrokerError("invalid_operations",
                    diagnostic="records=" + _shape(rows) + "; pageSize=" + _shape(reported_size))
            if not rows:
                return OperationHistory(records, page + 1, "empty_page")
            # Do not silently drop duplicate rows or trust an ignored page parameter.
            ids = [row["id"] for row in rows if isinstance(row.get("id"), str) and row["id"]]
            if rows in previous_pages or len(set(ids)) != len(ids) or seen_ids.intersection(ids):
                return OperationHistory(records, page + 1, "repeated_or_overlapping_page")
            previous_pages.append(rows)
            seen_ids.update(ids)
            records.extend(rows)
            # Even a short page is followed by a bounded check for the empty page.
            # The broker's pageSize field has not yet been verified on a real account.
        return OperationHistory(records, max_pages, "page_limit")


    @staticmethod
    def _market_identity(ticker, board):
        if (not isinstance(ticker, str) or not re.fullmatch(r"[A-Z0-9]{1,36}", ticker)
                or board not in ("TQOB", "TQCB")):
            raise BrokerError("invalid_market_instrument")

    def market_quote(self, ticker, board):
        self._market_identity(ticker, board)
        data = self._read("POST", QUOTES, json={"instruments": [{"ticker": ticker, "classCode": board}]})
        rows = data.get("records")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise BrokerError("invalid_quotes")
        if not rows:
            return None
        if len(rows) != 1 or (rows[0].get("ticker"), rows[0].get("classCode")) != (ticker, board):
            raise BrokerError("quote_identity_mismatch")
        return {"source": "BCS", "received_at": datetime.now(timezone.utc).isoformat(),
                "execution_ready": False, "quote": rows[0]}

    def market_book(self, ticker, board, *, depth=5):
        self._market_identity(ticker, board)
        if type(depth) is not int or not 1 <= depth <= 20:
            raise BrokerError("invalid_depth")
        data = self._read("GET", ORDER_BOOK, params={"ticker": ticker, "classCode": board, "depth": depth})
        if (data.get("ticker"), data.get("classCode")) != (ticker, board):
            raise BrokerError("book_identity_mismatch")
        for side in ("bids", "asks"):
            levels = data.get(side)
            if not isinstance(levels, list) or len(levels) > depth:
                raise BrokerError("invalid_book", diagnostic="side=" + side)
            for level in levels:
                if not isinstance(level, dict):
                    raise BrokerError("invalid_book", diagnostic="side=" + side)
                price, quantity = level.get("price"), level.get("quantity")
                if (type(price) not in (int, Decimal) or not Decimal(price).is_finite()
                        or price <= 0 or type(quantity) is not int or quantity <= 0):
                    raise BrokerError("invalid_book_level", diagnostic="side=" + side)
        # A closed session can have an empty book. Do not equate transport
        # success with a tradable quote or infer price units from field names.
        return {"source": "BCS", "received_at": datetime.now(timezone.utc).isoformat(),
                "execution_ready": False, "book": data}


def recent_period(days: int):
    end = datetime.now(timezone.utc)
    return end - timedelta(days=days), end
