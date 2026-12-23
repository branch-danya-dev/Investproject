"""Import today's visible BCS calendar selection. No account data or broker HTTP."""
from collections import Counter
from datetime import date, datetime
import json
import re
import sys

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.bonds.events import event_order
from app.bonds.payments import MOSCOW, day
from app.config import Settings
from app.db import make_engine
from app.integrations.moex.client import MarketError
from app.market.sync import RateLimitedMoex, aware, now, sync_lock
from app.portfolio.models import OfferCalendar

MAX_BYTES = 16384
MAX_EVENTS = 60


def valid_isin(value):
    """Check the ISIN check digit before passing an identifier to public ISS."""
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value):
        return False
    digits = "".join(str(int(char, 36)) for char in value)
    total = 0
    for i, digit in enumerate(reversed(digits)):
        n = int(digit) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def parse_selection(raw, today):
    """Use only the ISIN, detail date and collection range from the same event."""
    if len(raw) > MAX_BYTES:
        raise ValueError
    data = json.loads(raw)
    if (not isinstance(data, dict) or set(data) != {"on", "events"} or
            data["on"] != today.isoformat() or not isinstance(data["events"], list)
            or not 1 <= len(data["events"]) <= MAX_EVENTS):
        raise ValueError
    events = {}
    for row in data["events"]:
        if not isinstance(row, list) or len(row) != 3 or not all(isinstance(s, str) for s in row):
            raise ValueError
        isin, offer, period = row
        if not (valid_isin(isin) and
                re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", offer) and
                re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{2}-[0-9]{2}\.[0-9]{2}\.[0-9]{2}", period)):
            raise ValueError
        due = datetime.strptime(offer, "%d.%m.%Y").date()
        start, end = (date(2000 + int(s[6:]), int(s[3:5]), int(s[:2])) for s in period.split("-"))
        key = isin, due
        if not start <= today <= end <= due or key in events:
            raise ValueError
        events[key] = dict(isin=isin, date=due.isoformat(), start=start.isoformat(), end=end.isoformat())
    return sorted(events.values(), key=lambda r: (r["end"], r["date"], r["isin"]))


def compare(event, rows):
    matches = [r for r in rows if r.get("OFFERDATE") == event["date"]]
    if not matches:
        return "missing"
    if len(matches) != 1 or matches[0].get("ISIN") != event["isin"]:
        return "ambiguous"
    start, end = (day(matches[0].get(k)) for k in ("OFFERDATESTART", "OFFERDATEEND"))
    if not start or not end or not start <= end <= day(event["date"]):
        return "incomplete"
    event["moex_start"], event["moex_end"] = start.isoformat(), end.isoformat()
    if event["start"] != event["moex_start"]:
        return "different_start"
    if event["end"] < event["moex_end"]:
        return "earlier"
    return "same" if event["end"] == event["moex_end"] else "later"


def sync_selection(engine, client, raw):
    at = now()
    today = at.astimezone(MOSCOW).date()
    events = parse_selection(raw, today)
    with sync_lock(engine) as acquired:
        if not acquired:
            raise MarketError("market_busy")
        schedules = {}
        for event in events:
            isin = event["isin"]
            if isin not in schedules:
                result = client.schedule(isin, "offers")
                if not result.pagination_finished:
                    raise MarketError("incomplete_schedule")
                schedules[isin] = result.rows
            event["comparison"] = compare(event, schedules[isin])
        if now().astimezone(MOSCOW).date() != today:
            raise ValueError
        with Session(engine) as session, session.begin():
            session.merge(OfferCalendar(id=1, checked_at=at, events=events))
    return dict(Counter(e["comparison"] for e in events))


def calendar_view(session, at, portfolio):
    snapshot = session.get(OfferCalendar, 1)
    if not snapshot or aware(snapshot.checked_at) > at:
        return None
    checked = aware(snapshot.checked_at).astimezone(MOSCOW)
    fresh = checked.date() == at.astimezone(MOSCOW).date()
    if fresh and portfolio:
        attach_windows(portfolio, snapshot.events)
    return dict(checked_at=checked.isoformat(), fresh=fresh, events=snapshot.events)


def attach_windows(portfolio, rows):
    """Match only verified events to current positions. Keep public MOEX data separate."""
    windows = {(r["isin"], r["date"]): r for r in rows}
    duplicates = {(n["secid"], n["board"]) for n in portfolio["notices"] if "duplicate_offer" in n["codes"]}
    for item in portfolio["events"]:
        if item["kind"] != "offer" or (item["secid"], item["board"]) in duplicates:
            continue
        row = windows.get((item["isin"], item["date"]))
        if not row:
            continue
        if (row["comparison"] not in ("earlier", "same", "later") or
                item["window_start"] != row["moex_start"] or item["window_end"] != row["moex_end"]):
            item["check_bcs"] = True
            continue
        item["bcs_window"] = row
        if row["end"] <= item["next_date"]:
            item["next_date"] = row["end"]
            item["days_left"] = (day(row["end"]) - day(portfolio["as_of"])).days
            item["reminder"] = True
    portfolio["events"].sort(key=event_order)


def main():
    settings = Settings()
    engine = make_engine(settings)
    try:
        with RateLimitedMoex(interval=settings.market_request_interval,
                             trust_env=settings.moex_trust_env) as client:
            counts = sync_selection(engine, client, sys.stdin.buffer.read(MAX_BYTES + 1))
        print(json.dumps(counts, sort_keys=True))
    except (ValueError, RecursionError, MarketError, SQLAlchemyError) as error:
        # Never echo the input, exception details, account data or credentials.
        code = error.code if isinstance(error, MarketError) else (
            "database_error" if isinstance(error, SQLAlchemyError) else "invalid_selection")
        print(json.dumps({"error": code}), file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
