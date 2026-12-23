"""Read-only MOEX ISS adapter. Public data is not execution-grade."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import errno
import hashlib
import json
from pathlib import Path
import re
import socket
import ssl
from time import sleep

import httpx

BASE = "https://iss.moex.com"
BOARDS = {"TQOB", "TQCB"}
EVENT_TABLES = ("coupons", "amortizations", "offers")
ROOT_CA = Path(__file__).with_name("russian-trusted-root-ca.pem")
ROOT_CA_SHA256 = "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"


def moex_tls_context(trust_env: bool = False) -> ssl.SSLContext:
    """Trust the pinned public NCA root only in the MOEX HTTP client."""
    try:
        pem = ROOT_CA.read_text(encoding="ascii")
        der = ssl.PEM_cert_to_DER_cert(pem)
        if hashlib.sha256(der).hexdigest() != ROOT_CA_SHA256:
            raise ValueError("unexpected root certificate")
        context = httpx.create_ssl_context(trust_env=trust_env)
        # Load only the fingerprinted certificate, even if the PEM has trailing data.
        context.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(der))
        return context
    except (OSError, ValueError, UnicodeError):
        raise MarketError("moex_ca_configuration_error") from None


class MarketError(Exception):
    """Fixed diagnostic codes; never return upstream body."""
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def network_error_code(exc: httpx.RequestError) -> str:
    """Classify transport failures without exposing hosts, proxies or error text."""
    chain = []
    current = exc
    while current is not None and all(current is not item for item in chain):
        chain.append(current)
        current = current.__cause__ or current.__context__
    if any(isinstance(item, ssl.SSLCertVerificationError) for item in chain):
        return "moex_tls_certificate_error"
    if any(isinstance(item, ssl.SSLError) for item in chain):
        return "moex_tls_error"
    if any(isinstance(item, socket.gaierror) for item in chain):
        return "moex_dns_error"
    if isinstance(exc, httpx.ProxyError):
        return "moex_proxy_error"
    if isinstance(exc, httpx.ConnectTimeout):
        return "moex_connect_timeout"
    if isinstance(exc, httpx.ReadTimeout):
        return "moex_read_timeout"
    if isinstance(exc, httpx.TimeoutException):
        return "moex_timeout"
    if any(isinstance(item, ConnectionRefusedError) for item in chain):
        return "moex_connection_refused"
    if any(isinstance(item, OSError) and item.errno in
           (errno.ENETUNREACH, errno.EHOSTUNREACH) for item in chain):
        return "moex_route_unreachable"
    if any(isinstance(item, ConnectionResetError) for item in chain):
        return "moex_connection_reset"
    if isinstance(exc, httpx.ConnectError):
        # Some transport layers expose only a message. Match fixed markers,
        # never return the message itself.
        message = str(exc).lower()
        if "certificate_verify_failed" in message or "certificate verify failed" in message:
            return "moex_tls_certificate_error"
        if any(marker in message for marker in ("getaddrinfo", "name resolution",
                "name or service not known", "nodename nor servname")):
            return "moex_dns_error"
        return "moex_connect_error"
    if isinstance(exc, httpx.RemoteProtocolError):
        return "moex_protocol_error"
    if isinstance(exc, httpx.ReadError):
        return "moex_read_error"
    return "moex_network_error"


def validate_instrument(secid: str, board: str):
    if not isinstance(secid, str) or not re.fullmatch(r"[A-Z0-9]{1,36}", secid) or board not in BOARDS:
        raise MarketError("invalid_instrument")


def table(payload: dict, name: str) -> list[dict]:
    block = payload.get(name)
    if not isinstance(block, dict):
        raise MarketError("missing_table_" + name)
    cols, data = block.get("columns"), block.get("data")
    if (not isinstance(cols, list) or not cols or
            not all(isinstance(col, str) and col for col in cols) or not isinstance(data, list)):
        raise MarketError("invalid_table_" + name)
    cols = [col.upper() for col in cols]
    if len(set(cols)) != len(cols):
        raise MarketError("invalid_table_" + name)
    if not all(isinstance(row, list) and len(row) == len(cols) for row in data):
        raise MarketError("invalid_table_" + name)
    return [dict(zip(cols, row)) for row in data]


def number(value, field: str, *, positive=False):
    if value is None:
        return None
    if type(value) not in (int, Decimal):
        raise MarketError("invalid_number_" + field)
    result = Decimal(value)
    if not result.is_finite() or (positive and result <= 0):
        raise MarketError("invalid_number_" + field)
    return result


def json_safe(value):
    """Use decimal strings at the wire boundary; never round via float."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    return value


@dataclass(frozen=True)
class SchedulePageResult:
    rows: list[dict]
    pages: int
    stop: str

    @property
    def pagination_finished(self):
        return self.stop in ("empty_page", "cursor_end")


class MoexClient:
    def __init__(self, *, transport=None, pause=sleep, trust_env=False):
        try:
            self._http = httpx.Client(base_url=BASE, timeout=httpx.Timeout(10, connect=5),
                                      follow_redirects=False, verify=moex_tls_context(trust_env),
                                      trust_env=trust_env, transport=transport)
        except (ValueError, OSError, ImportError):
            # E.g. malformed proxy configuration or missing custom CA bundle.
            raise MarketError("moex_environment_configuration_error") from None
        self._pause = pause

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._http.close()

    def _get(self, path, params):
        try:
            response = self._http.get(path, params={"iss.meta": "off", **params},
                                      headers={"Accept": "application/json"})
        except httpx.RequestError as exc:
            raise MarketError(network_error_code(exc)) from None
        if response.status_code != 200:
            raise MarketError("moex_http_" + str(response.status_code))
        if len(response.content) > 8_000_000:
            raise MarketError("moex_response_too_large")
        try:
            data = json.loads(response.content, parse_float=Decimal, parse_constant=lambda _: None)
        except (ValueError, UnicodeError):
            raise MarketError("moex_invalid_json") from None
        if not isinstance(data, dict):
            raise MarketError("moex_invalid_json")
        return data

    def probe(self):
        """Independent public ISS request; no broker token is involved."""
        payload = self._get("/iss/index.json", {"iss.only": "engines"})
        if not table(payload, "engines"):
            raise MarketError("moex_empty_index")

    def last_bond_trade(self, ticker, board):
        """Read the face and the last trade from the same board-specific ISS document."""
        validate_instrument(ticker, board)
        path = f"/iss/engines/stock/markets/bonds/boards/{board}/securities/{ticker}.json"
        data = self._get(path, {"iss.only": "securities,marketdata",
                                "securities.columns": "SECID,BOARDID,FACEVALUE,FACEVALUEONSETTLEDATE,"
                                                      "LOTSIZE,FACEUNIT,CURRENCYID,MINSTEP,ACCRUEDINT",
                                "marketdata.columns": "SECID,BOARDID,LAST,QTY,VALUE,YIELD,SYSTIME"})
        security, trade = table(data, "securities"), table(data, "marketdata")
        for rows in (security, trade):
            if len(rows) != 1 or (rows[0].get("SECID"), rows[0].get("BOARDID")) != (ticker, board):
                raise MarketError("trade_identity_unverified")
        return security[0], trade[0]

    def corporate_board(self):
        payload = self._get("/iss/engines/stock/markets/bonds/boards/TQCB/securities.json",
                            {"iss.only": "securities,marketdata",
                             "securities.columns": "SECID,BOARDID,ISIN,STATUS,FACEUNIT,CURRENCYID,LOTSIZE,"
                                                   "BONDSUBTYPE,OFFERDATE,PUTOPTIONDATE,CALLOPTIONDATE",
                             "marketdata.columns": "SECID,BOARDID,TRADINGSTATUS,SYSTIME,NUMTRADES,VALTODAY_RUR"})
        return table(payload, "securities"), table(payload, "marketdata")

    def registry(self, *, max_pages=200):
        """Read paginated security identities and authoritative board membership.

        Board securities endpoints currently return whole lists and ignore start.
        The global securities endpoint supports start/limit but its board filter
        does not establish membership. Reconcile both responses.
        """
        identities = {}
        for _ in range(max_pages):
            payload = self._get('/iss/securities.json', {
                'engine': 'stock', 'market': 'bonds', 'iss.only': 'securities',
                'start': len(identities), 'limit': 100})
            rows = table(payload, 'securities')
            if not rows:
                break
            for row in rows:
                secid = row.get('SECID')
                if not isinstance(secid, str) or not re.fullmatch(r'[A-Z0-9]{1,36}', secid) or secid in identities:
                    raise MarketError('invalid_registry_page')
                identities[secid] = row
        else:
            raise MarketError('registry_page_limit')
        if not identities:
            raise MarketError('empty_registry')
        result = {}
        for board in sorted(BOARDS):
            payload = self._get(f'/iss/engines/stock/markets/bonds/boards/{board}/securities.json',
                                {'iss.only': 'securities'})
            rows = table(payload, 'securities')
            if not rows:
                raise MarketError('empty_registry_board')
            seen = set()
            entries = []
            incomplete = False
            for row in rows:
                secid, isin = row.get('SECID'), row.get('ISIN')
                if row.get('BOARDID') != board or not isinstance(secid, str) or secid in seen:
                    raise MarketError('invalid_registry_board')
                seen.add(secid)
                identity = identities.get(secid, {})
                if (not re.fullmatch(r'[A-Z0-9]{1,36}', secid) or not isinstance(isin, str)
                        or not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}[0-9]', isin)):
                    incomplete = True
                    continue
                if identity.get('ISIN') != isin:
                    incomplete = True
                    identity = {}
                status = row.get('STATUS')
                active = True if status == 'A' else False if identity.get('IS_TRADED') == 0 else None
                entries.append({'secid': secid, 'board': board, 'isin': isin,
                                'name': row.get('SECNAME') or row.get('SHORTNAME') or secid,
                                'bond_type': row.get('BONDTYPE'), 'registry_maturity': row.get('MATDATE'),
                                'registry_currency': row.get('FACEUNIT'),
                                'issuer_inn': identity.get('EMITENT_INN'),
                                'issuer_name': identity.get('EMITENT_TITLE'),
                                'security_type': identity.get('TYPE'),
                                'active': active})
            result[board] = (entries, incomplete)
        return result

    def bond(self, secid: str, board: str) -> dict:
        validate_instrument(secid, board)
        path = f"/iss/engines/stock/markets/bonds/boards/{board}/securities/{secid}.json"
        data = self._get(path, {"iss.only": "securities,marketdata"})
        rows = table(data, "securities")
        if not rows:
            raise MarketError("instrument_not_found")
        if len(rows) != 1 or rows[0].get("SECID") != secid or rows[0].get("BOARDID") != board:
            raise MarketError("instrument_identity_mismatch")
        row = rows[0]
        isin = row.get("ISIN")
        if not isinstance(isin, str) or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin):
            raise MarketError("missing_isin")
        lot = row.get("LOTSIZE")
        if type(lot) is not int or lot < 1:
            raise MarketError("invalid_lot")
        nominal = number(row.get("FACEVALUE"), "FACEVALUE", positive=True)
        if nominal is None:
            raise MarketError("missing_nominal")
        currency = row.get("FACEUNIT")
        if not isinstance(currency, str) or not currency:
            raise MarketError("missing_face_currency")
        market = table(data, "marketdata")
        if len(market) > 1 or (market and
                (market[0].get("SECID"), market[0].get("BOARDID")) != (secid, board)):
            raise MarketError("market_identity_mismatch")
        quote = market[0] if market else {}
        return {
            "source": "MOEX_ISS_PUBLIC", "received_at": datetime.now(timezone.utc).isoformat(),
            "execution_ready": False, "market_data_delayed": True,
            "secid": secid, "board": board, "isin": isin,
            "name": row.get("SHORTNAME"), "nominal": nominal, "face_currency": currency,
            "settlement_currency": row.get("CURRENCYID"), "lot_size": lot,
            "nominal_on_settlement": number(row.get("FACEVALUEONSETTLEDATE"), "FACEVALUEONSETTLEDATE"),
            "accrued_interest": number(row.get("ACCRUEDINT"), "ACCRUEDINT"),
            "min_price_step": number(row.get("MINSTEP"), "MINSTEP", positive=True),
            "coupon_amount": number(row.get("COUPONVALUE"), "COUPONVALUE"),
            "coupon_percent": number(row.get("COUPONPERCENT"), "COUPONPERCENT"),
            "next_coupon": row.get("NEXTCOUPON"), "maturity_date": row.get("MATDATE"),
            "settlement_date": row.get("SETTLEDATE"), "offer_date": row.get("OFFERDATE"),
            "yield_calculation_date": row.get("BUYBACKDATE"),
            "last_price_pct": number(quote.get("LAST"), "LAST"),
            "exchange_yield_pct": number(quote.get("YIELD"), "YIELD"),
            "trading_status": quote.get("TRADINGSTATUS"),
            "market_update_time": quote.get("UPDATETIME"),
            "market_system_time": quote.get("SYSTIME"),
            "market_row_available": bool(market),
        }

    def schedule(self, secid: str, block: str, *, max_pages=30) -> SchedulePageResult:
        # SECID is public. Do not send account data or credentials to ISS.
        if (not isinstance(secid, str) or not re.fullmatch(r"[A-Z0-9]{1,36}", secid)
                or block not in EVENT_TABLES or type(max_pages) is not int or not 1 <= max_pages <= 30):
            raise MarketError("invalid_schedule_request")
        path = f"/iss/securities/{secid}/bondization.json"
        records, previous = [], []
        expected_total = None
        cursor_mode = None
        for page in range(max_pages):
            if page:
                self._pause(0.25)
            start = len(records)
            payload = self._get(path, {"iss.only": f"{block},{block}.cursor", "start": start, "limit": 20})
            rows = table(payload, block)
            has_cursor = block + ".cursor" in payload
            if cursor_mode is None:
                cursor_mode = has_cursor
            elif cursor_mode != has_cursor:
                return SchedulePageResult(records, page + 1, "cursor_changed")
            if has_cursor:
                cursors = table(payload, block + ".cursor")
                if len(cursors) != 1:
                    raise MarketError("invalid_schedule_cursor")
                index, total, size = (cursors[0].get(key) for key in ("INDEX", "TOTAL", "PAGESIZE"))
                if (any(type(x) is not int for x in (index, total, size)) or
                        index != start or total < start or size < 0 or len(rows) > size or
                        start + len(rows) > total):
                    raise MarketError("invalid_schedule_cursor")
                if expected_total is not None and total != expected_total:
                    return SchedulePageResult(records, page + 1, "cursor_changed")
                expected_total = total
            if not rows:
                stop = "empty_page" if expected_total in (None, start) else "premature_empty_page"
                return SchedulePageResult(records, page + 1, stop)
            if rows in previous or any(row in records for row in rows):
                return SchedulePageResult(records, page + 1, "overlapping_page")
            previous.append(rows)
            records.extend(rows)
            if expected_total is not None and len(records) == expected_total:
                return SchedulePageResult(records, page + 1, "cursor_end")
        return SchedulePageResult(records, max_pages, "page_limit")
