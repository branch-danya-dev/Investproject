"""Synthetic MOEX calendar and BCS holdings. No participation or cash inferred."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.bonds.events import calendar, offer_window, portfolio_calendar
from app.config import Settings
from app.market.models import Base, Instrument, Issue, ScheduleEvent, Snapshot, SyncState

AT = datetime(2026, 12, 31, 21, 0, tzinfo=timezone.utc)  # 01.01.2027, 00:00 Moscow
KEY = ("TEST", "TQCB")
CONFIG = Settings(database_url="sqlite://")
WINDOW = {"OFFERDATESTART": "2027-01-03", "OFFERDATEEND": "2027-01-08", "OFFERTYPE": "Оферта"}


@pytest.mark.parametrize("today,status,next_day", [
    ("2027-01-01", "upcoming", "2027-01-03"),
    ("2027-01-03", "open", "2027-01-08"),
    ("2027-01-08", "last_day", "2027-01-08"),
    ("2027-01-09", "closed", "2027-01-11"),
])
def test_window_inclusive_moscow_dates(today, status, next_day):
    values = offer_window(WINDOW, date(2027, 1, 11), date.fromisoformat(today))
    assert values[2:] == (status, date.fromisoformat(next_day))


@pytest.mark.parametrize("start,end,status", [
    (None, None, "unknown"), ("0000-00-00", "2027-01-04", "unknown"),
    ("2027-01-12", "2027-01-13", "invalid"), ("2027-01-06", "2027-01-03", "invalid"),
    ("2027-01-02", "2027-01-15", "invalid"), ("2027-02-31", None, "unknown"),
])
def test_bad_windows_never_create_a_deadline(start, end, status):
    raw = {"OFFERDATESTART": start, "OFFERDATEEND": end}
    values = offer_window(raw, date(2027, 1, 11), date(2027, 1, 1))
    assert values[2] == status
    if status == "invalid":
        assert values[:2] == (None, None)


def event(key, kind, when, **raw):
    return ScheduleEvent(secid=KEY[0], board=KEY[1], event_key=key, kind=kind, event_date=when, raw=raw)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Issue(isin="TESTISIN", name="Test"))
        session.add(Instrument(secid=KEY[0], board=KEY[1], isin="TESTISIN", name="Test", seen_at=AT))
        session.add(Snapshot(secid=KEY[0], board=KEY[1], maturity_date="2027-05-01", source="MOEX"))
        for key in ("spec", "schedule", "offers", "amortizations"):
            session.add(SyncState(key=key + ":TEST:TQCB", last_success=AT, source="MOEX", result="success"))
        session.add_all([event("offer", "offer", "2027-01-11", **WINDOW),
                         event("last", "amortization", "2027-05-01"),
                         event("old", "offer", "2026-12-31"),
                         event("today", "amortization", "2027-01-01"),
                         event("no", "offer", None)])
        session.commit()
        yield session
    engine.dispose()


def schedule(db):
    return calendar(db, CONFIG, [KEY], AT)


def test_current_and_past_dates_final_amortization_and_no_consent(db):
    db.get(Snapshot, KEY).offer_date = "2027-01-11"
    result = schedule(db)
    assert result["as_of"] == "2027-01-01"
    assert [row["kind"] for row in result["events"]] == ["amortization", "offer", "redemption"]
    first, offer, last = result["events"]
    assert first["days_left"] == 0 and first["reminder"]
    assert offer["date"] == "2027-01-11" and offer["next_date"] == "2027-01-03"
    assert offer["window_end"] == "2027-01-08" and offer["days_left"] == 2
    assert offer["broker_deadline"] is None and offer["participation"] == "unconfirmed"
    assert "amount" not in offer and last["reminder"] is False
    assert result["notices"][0]["codes"] == ["undated"]
    assert schedule(db) == result


def test_reminders_for_long_active_window_and_thirty_day_boundary(db):
    row = db.get(ScheduleEvent, (*KEY, "offer"))
    row.event_date = "2027-04-04"
    row.raw = {"OFFERDATESTART": "2026-12-30", "OFFERDATEEND": "2027-04-01"}
    db.add_all([event("30", "amortization", "2027-01-31"), event("31", "amortization", "2027-02-01")])
    data = schedule(db)
    assert [r["date"] for r in data["events"] if r["reminder"]] == ["2027-01-01", "2027-01-31", "2027-04-04"]


@pytest.mark.parametrize("failure", ["retained", "failure", "expired", "future", "legacy"])
def test_stale_offer_window_cannot_attach_to_a_current_spec(db, failure):
    stamp = db.get(SyncState, "schedule:TEST:TQCB")
    block = db.get(SyncState, "offers:TEST:TQCB")
    if failure == "retained":
        block.result = stamp.result = "incomplete"
    elif failure == "failure":
        stamp.result = "failed"
    elif failure == "expired":
        stamp.last_success -= timedelta(days=2)
    elif failure == "future":
        stamp.last_success += timedelta(seconds=1)
    else:
        db.delete(block)
    assert not any(e["kind"] == "offer" for e in schedule(db)["events"])
    db.get(Snapshot, KEY).offer_date = "2027-01-11"
    offer = next(e for e in schedule(db)["events"] if e["kind"] == "offer")
    assert offer["window_status"] == "unknown" and offer["source"] == "OFFERDATE"
    assert offer["window_end"] is None and offer["broker_deadline"] is None


def test_conflicting_dates_and_different_isin(db):
    db.get(Snapshot, KEY).offer_date = "2027-01-12"
    db.add(event("conflict", "redemption", "2027-04-01"))
    db.add(event("other", "offer", "2027-01-09", ISIN="OTHER"))
    data = schedule(db)
    assert data["events"] == []
    assert set(data["notices"][0]["codes"]) >= {"maturity_conflict", "identity", "offer_conflict"}


def test_duplicate_offer_gets_one_reminder_and_no_speculative_window(db):
    db.add(event("two", "offer", "2027-01-11", OFFERDATESTART="2027-01-02"))
    rows = [e for e in schedule(db)["events"] if e["kind"] == "offer"]
    assert len(rows) == 1 and rows[0]["window_start"] is None


def test_account_reminders_require_positions_and_are_independent_of_cash(db):
    position = dict(ticker="TEST", board="TQCB", quantity=Decimal(2), is_bond=True)
    state = dict(last_success=AT, result="success", complete=True)
    control = SimpleNamespace(state="idle")

    def read(rows):
        return portfolio_calendar(db, CONFIG, rows, {"positions": state}, control, AT)

    data = read([{**position, "settlement": "T0"}, {**position, "settlement": "T1"}])
    assert data == schedule(db)
    assert not read([{**position, "quantity": Decimal(0)}])["events"]
    assert read([{**position, "quantity": None}])["notices"][0]["codes"] == ["unknown_units"]
    control.state = "running"
    assert read([position]) is None
    control.state = "idle"
    state["last_success"] -= timedelta(minutes=60)
    assert read([position]) is None
