"""Short-lived public inputs for TQCB selection. Only the single market worker writes."""
from datetime import datetime, timedelta
from decimal import Decimal
from time import sleep

import httpx

from app.bonds.payments import MOSCOW, RUB
from app.integrations import cbr_ratings as cbr
from app.integrations.moex.client import MarketError
from app.market.sync import now

BOARD = "TQCB"
BOARD_TTL = timedelta(minutes=10)
RATING_TTL = timedelta(hours=6)
BACKOFF = timedelta(minutes=15)


def current(stamp, at, ttl):
    return (stamp.astimezone(MOSCOW).date() == at.astimezone(MOSCOW).date()
            and timedelta(0) <= at - stamp < ttl)


def parse_board(securities, trades, at):
    def index(rows):
        result = {}
        for row in rows:
            symbol = row.get("SECID")
            if row.get("BOARDID") != BOARD or not symbol or symbol in result:
                raise MarketError("invalid_turnover")
            result[symbol] = row
        if not result:
            raise MarketError("missing_turnover")
        return result

    quotes = index(trades)
    results = {}
    seen_current = False
    for symbol, row in index(securities).items():
        quote = quotes.get(symbol, {})
        try:
            stamp = datetime.strptime(quote["SYSTIME"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=MOSCOW)
        except (ValueError, KeyError, TypeError):
            continue
        if not current(stamp, at, timedelta(minutes=50)):
            continue
        seen_current = True
        turnover, count = quote.get("VALTODAY_RUR"), quote.get("NUMTRADES")
        if (row.get("STATUS") != "A" or quote.get("TRADINGSTATUS") != "T" or
                row.get("FACEUNIT") not in RUB or row.get("CURRENCYID") not in RUB or
                row.get("LOTSIZE") != 1 or row.get("BONDSUBTYPE") != "До погашения" or
                any(k not in row or row[k] for k in ("OFFERDATE", "PUTOPTIONDATE", "CALLOPTIONDATE")) or
                type(turnover) not in (int, Decimal) or not Decimal(turnover).is_finite() or turnover <= 0 or
                type(count) is not int or count < 1):
            continue
        results[(symbol, row.get("ISIN"))] = dict(turnover=Decimal(turnover), trades=count,
                                                  turnover_at=stamp.isoformat())
    if not seen_current:
        raise MarketError("stale_turnover")
    return results


class CorporateData:
    def __init__(self):
        self.board = None
        self.ratings = {}
        self.pause_until = None

    def refresh_board(self, factory):
        try:
            with factory() as client:
                data = parse_board(*client.corporate_board(), now())
        except MarketError:
            data = None
        self.board = (now(), data)

    def turnover(self, market, at):
        cached = self.board
        if cached and current(cached[0], at, BOARD_TTL if cached[1] is not None else timedelta(minutes=1)):
            return cached[1], None if cached[1] is not None else dict(error="turnover_unavailable")
        market.submit("corporate:turnover", lambda: self.refresh_board(market.sync.client_factory))
        return None, dict(pending="turnover", count=1, waiting=1)

    def cached(self, key, at):
        entry = self.ratings.get(key)
        if entry and current(entry[0], at, BACKOFF if entry[2] else RATING_TTL):
            return entry
        if self.pause_until and at < self.pause_until:
            return at, {}, "rating_manual"
        return None

    def refresh_ratings(self, keys):
        with cbr.public_client() as client:
            for index, key in enumerate(keys):
                if self.cached(key, now()):
                    continue
                if index:
                    sleep(1.5)
                stamp = now()
                try:
                    data = cbr.lookup(client, *key, stamp.astimezone(MOSCOW).date())
                except (cbr.RatingError, httpx.HTTPError, ValueError) as exc:
                    code = str(exc) if isinstance(exc, cbr.RatingError) else "rating_unavailable"
                    self.ratings[key] = (stamp, {}, code)
                    if code == "rating_manual":
                        self.pause_until = now() + BACKOFF
                        return
                else:
                    self.ratings[key] = (stamp, data, None)

    def group_ratings(self, market, group, at):
        keys = [(issue.isin, issue.issuer_inn) for issue in group]
        entries = {key: self.cached(key, at) for key in keys}
        missing = [key for key, entry in entries.items() if not entry]
        if missing:
            # At most one batch, even when several tabs poll different groups.
            market.submit("corporate:ratings", lambda: self.refresh_ratings(missing))
            return None, dict(pending="ratings", waiting=len(missing), count=len(keys))
        return entries, None
