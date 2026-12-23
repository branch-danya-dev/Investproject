"""Compare historical public observations. This diagnostic never grants trading permission."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
import json
import os
from time import sleep

from app.config import Settings
from app.integrations.bcs.client import BcsReadOnly, BrokerError
from app.integrations.moex.client import MarketError, MoexClient, json_safe

SAMPLES = (("SU26238RMFS4", "TQOB"), ("RU000A10C8C0", "TQCB"), ("RU000A10ASC6", "TQCB"))
MOSCOW = timezone(timedelta(hours=3))
CENT = Decimal("0.01")


def positive(value):
    if (type(value) not in (int, Decimal) or not Decimal(value).is_finite()
            or not 0 < value < 10**16 or Decimal(value).as_tuple().exponent < -16):
        raise ValueError("number")
    return Decimal(value)


def observed(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("zone")
    return stamp.astimezone(MOSCOW)


def compare(ticker, board, security, trade, quote, book):
    if (board not in ("TQOB", "TQCB") or
            any((row.get("SECID"), row.get("BOARDID")) != (ticker, board) for row in (security, trade))
            or any((row.get("ticker"), row.get("classCode")) != (ticker, board) for row in (quote, book))):
        return "identity"
    if (security.get("FACEUNIT") not in ("SUR", "RUB") or security.get("CURRENCYID") not in ("SUR", "RUB")
            or type(security.get("LOTSIZE")) is not int or security["LOTSIZE"] != 1):
        return "unsupported_terms"
    stamp = datetime.strptime(trade["SYSTIME"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=MOSCOW)
    quote_time, book_time = observed(quote["dateTime"]), observed(book["dateTime"])
    times = (stamp, quote_time, book_time)
    # A comparison of archived units, never an assertion of freshness or tradability.
    if len({t.date() for t in times}) != 1 or max(times) - min(times) > timedelta(minutes=3):
        return "different_observations"
    face = positive(security["FACEVALUEONSETTLEDATE"])
    if positive(security["FACEVALUE"]) != face:
        return "face_change"
    last, qty, value = (positive(trade[key]) for key in ("LAST", "QTY", "VALUE"))
    if qty != int(qty) or value != value.quantize(CENT):
        return "invalid_trade"
    tick = positive(security["MINSTEP"])
    bid, ask = positive(book["bids"][0]["price"]), positive(book["asks"][0]["price"])
    if (bid >= ask or any(n % tick for n in (last, bid, ask)) or
            positive(quote["bid"]) != bid or positive(quote["offer"]) != ask):
        return "book_mismatch"
    if positive(quote["last"]) != last:
        return "different_last"
    # VALUE is clean turnover. Test competing units and round only after multiplying by QTY.
    unit = face * last / 100
    if (unit * qty).quantize(CENT, rounding=ROUND_HALF_UP) != value:
        return "turnover_mismatch"
    if (last * qty).quantize(CENT, rounding=ROUND_HALF_UP) == value:
        return "ambiguous_scale"
    return dict(observation="percent_supported", face_rub=face, last_pct=last, quantity=int(qty),
                clean_unit_rub=unit, turnover_rub=value, bid_pct=bid, ask_pct=ask,
                iss_at=stamp.isoformat(), quote_at=quote_time.isoformat(), book_at=book_time.isoformat())


def check(moex, broker, ticker, board):
    result = dict(ticker=ticker, board=board, order_price="unverified", execution_ready=False)
    try:
        security, trade = moex.last_bond_trade(ticker, board)
        if trade.get("LAST") is None:
            return dict(result, observation="no_last_trade")
        quote = broker.market_quote(ticker, board)
        if not quote:
            return dict(result, observation="no_quote")
        book = broker.market_book(ticker, board, depth=1)
        with localcontext() as ctx:
            ctx.prec = 100
            match = compare(ticker, board, security, trade, quote["quote"], book["book"])
        return dict(result, **match) if isinstance(match, dict) else dict(result, observation=match)
    except MarketError:
        return dict(result, observation="iss_unavailable")
    except BrokerError:
        return dict(result, observation="bcs_unavailable")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, OverflowError):
        return dict(result, observation="incomplete_observation")


def main():
    seen = set()
    try:
        with MoexClient(trust_env=Settings().moex_trust_env) as moex, BcsReadOnly(
                os.environ.get("BCS_READ_ONLY_REFRESH_TOKEN", "")) as broker:
            for i, (ticker, board) in enumerate(SAMPLES):
                if i:
                    sleep(0.6)
                result = check(moex, broker, ticker, board)
                print(json.dumps(json_safe(result)))
                if result["observation"] == "percent_supported":
                    seen.add(board)
    except (MarketError, BrokerError):
        print("Market data access unavailable")
        return 2
    return 0 if seen == {"TQOB", "TQCB"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
