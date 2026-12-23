"""Read-only MOEX corporate events. An issuer window never establishes a broker cutoff."""
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select

from app.bonds.payments import MOSCOW, day
from app.market.models import Instrument, ScheduleEvent, Snapshot, SyncState
from app.market.sync import aware, fresh, state_key

REMINDER_DAYS = 30


def current(state, ttl, at):
    return (fresh(state, ttl, at) and state.result in ("success", "incomplete")
            and aware(state.last_success) <= at)


def offer_window(raw, due, today):
    start, end = day(raw.get("OFFERDATESTART")), day(raw.get("OFFERDATEEND"))
    if (start and start > due) or (end and end > due) or (start and end and start > end):
        return None, None, "invalid", due
    if not start or not end:
        return start, end, "unknown", min(d for d in (start, end, due) if d and d >= today)
    if today < start:
        return start, end, "upcoming", start
    if today > end:
        return start, end, "closed", due
    if today == end:
        return start, end, "last_day", end
    return start, end, "open", end


def event(issue, kind, due, today, source, raw=None):
    item = dict(secid=issue.secid, board=issue.board, isin=issue.isin, name=issue.name,
                kind=kind, date=due.isoformat(), source=source)
    target = due
    active = False
    if kind == "offer":
        raw = raw or {}
        start, end, status, target = offer_window(raw, due, today)
        active = status in ("open", "last_day")
        label = raw.get("OFFERTYPE")
        item.update(offer_type=label if isinstance(label, str) else None,
                    window_start=start.isoformat() if start else None,
                    window_end=end.isoformat() if end else None, window_status=status,
                    broker_deadline=None, participation="unconfirmed")
    remaining = (target - today).days
    item.update(next_date=target.isoformat(), days_left=remaining,
                reminder=active or remaining <= REMINDER_DAYS)
    return item


def collect(session, settings, issue, at, today):
    key = issue.secid, issue.board
    spec = session.get(SyncState, state_key("spec", *key))
    stamp = session.get(SyncState, state_key("schedule", *key))
    snap = session.get(Snapshot, key) if current(spec, settings.spec_ttl_seconds, at) else None
    warnings = set()
    if not snap:
        warnings.add("refresh_spec")
    maturity = day(snap.maturity_date) if snap else None
    hint = day(snap.offer_date) if snap else None
    if hint and hint < today:
        hint = None

    # Empty sections retain old rows for audit. Only use sections confirmed on this sync.
    enabled = []
    if current(stamp, settings.schedule_ttl_seconds, at):
        for block, kinds in (("offers", ("offer",)), ("amortizations", ("amortization", "redemption"))):
            state = session.get(SyncState, state_key(block, *key))
            if (state and state.result == "success" and state.last_success and
                    aware(stamp.last_success) <= aware(state.last_success) <= at):
                enabled.extend(kinds)
            elif block == "offers":
                warnings.add("empty_offers")
            else:
                warnings.add("empty_principal")
    else:
        warnings.add("refresh_schedule")
    offers, principal = defaultdict(list), defaultdict(list)
    for row in session.scalars(select(ScheduleEvent).where(
            ScheduleEvent.secid == key[0], ScheduleEvent.board == key[1],
            ScheduleEvent.kind.in_(enabled))):
        due = day(row.event_date)
        if not due:
            warnings.add("undated")
            continue
        if due < today:
            continue
        if row.raw.get("ISIN") not in (issue.isin, None, ""):
            warnings.add("identity")
            continue
        (offers if row.kind == "offer" else principal)[due].append(row)

    items = []
    # MATDATE may coincide with the final instalment reported as amortization.
    final = {d for d, rows in principal.items() if any(r.kind == "redemption" for r in rows)}
    if maturity:
        final.add(maturity)
    if len(final) > 1 or (final and principal and max(principal) > min(final)):
        warnings.add("maturity_conflict")
    else:
        due = next(iter(final), None)
        if due and due >= today:
            items.append(event(issue, "redemption", due, today, "MATDATE" if maturity else "amortizations"))
        elif not due:
            warnings.add("unknown_maturity")
        for date, rows in principal.items():
            if len(rows) > 1:
                warnings.add("duplicate_principal")
            if date != due:
                items.append(event(issue, "amortization", date, today, "amortizations"))

    if hint and offers and hint != min(offers):
        warnings.add("offer_conflict")
    else:
        for date in sorted(set(offers) | ({hint} if hint else set())):
            if maturity and date > maturity:
                warnings.add("offer_conflict")
                continue
            rows = offers[date]
            if len(rows) > 1:
                warnings.add("duplicate_offer")
            raw = rows[0].raw if len(rows) == 1 else None
            items.append(event(issue, "offer", date, today, "offers" if rows else "OFFERDATE", raw))
    return items, sorted(warnings)


def event_order(item):
    return not item["reminder"], item["next_date"], item["date"], item["secid"], item["kind"]


def calendar(session, settings, keys, at):
    today = at.astimezone(MOSCOW).date()
    items, notices = [], []
    for key in sorted(set(keys)):
        issue = session.get(Instrument, key)
        if not issue:
            warnings = ["unknown_issue"]
        else:
            rows, warnings = collect(session, settings, issue, at, today)
            items.extend(rows)
        if warnings:
            notices.append(dict(secid=key[0], board=key[1], codes=warnings))
    items.sort(key=event_order)
    return dict(as_of=today.isoformat(), reminder_days=REMINDER_DAYS, events=items, notices=notices)


def portfolio_calendar(session, settings, positions, datasets, control, at):
    state = datasets.get("positions", {})
    last = aware(state.get("last_success"))
    if (not control or control.state != "idle" or state.get("result") != "success"
            or not state.get("complete") or not last or not timedelta(0) <= at - last <= timedelta(
                seconds=max(60, settings.portfolio_sync_seconds) + 60)):
        return None
    bonds = [p for p in positions if p["is_bond"] or p["board"] in ("TQOB", "TQCB")]
    keys = [(p["ticker"], p["board"]) for p in bonds if p["quantity"] and p["quantity"] > 0]
    result = calendar(session, settings, keys, at)
    for p in bonds:
        if p["quantity"] is None or p["quantity"] < 0:
            result["notices"].append(dict(secid=p["ticker"], board=p["board"], codes=["unknown_units"]))
    return result
