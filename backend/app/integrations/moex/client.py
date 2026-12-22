"""Read-only MOEX ISS adapter. Public data is not execution-grade."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
from time import sleep

import httpx

BASE = "https://iss.moex.com"
BOARDS = {"TQOB", "TQCB"}
EVENT_TABLES = ("coupons", "amortizations", "offers")


class MarketError(Exception):
    """Fixed diagnostic codes; never return upstream body."""
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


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
    def __init__(self, *, transport=None, pause=sleep):
        self._http = httpx.Client(base_url=BASE, timeout=httpx.Timeout(6, connect=3),
                                  follow_redirects=False, trust_env=False, transport=transport)
        self._pause = pause

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._http.close()

    def _get(self, path, params):
        try:
            response = self._http.get(path, params={"iss.meta": "off", **params},
                                      headers={"Accept": "application/json"})
        except httpx.RequestError:
            raise MarketError("moex_network_error") from None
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
