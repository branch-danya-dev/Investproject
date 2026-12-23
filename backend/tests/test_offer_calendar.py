"""Synthetic BCS calendar rows and ISS responses only."""
from datetime import datetime, timedelta, timezone
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.integrations.moex.client import MarketError, SchedulePageResult
from app.market.models import Base
from app.portfolio import offer_calendar as bcs

AT = datetime(2026, 12, 31, 21, 0, tzinfo=timezone.utc)
ISIN = "XX0000000002"
FIRST = [ISIN, "19.01.2027", "30.12.26-05.01.27"]
SECOND = [ISIN, "25.01.2027", "31.12.26-01.01.27"]
ROW = dict(ISIN=ISIN, OFFERDATE="2027-01-19", OFFERDATESTART="2026-12-30", OFFERDATEEND="2027-01-05")


def selection(*events, **kwargs):
    return json.dumps({"on": "2027-01-01", "events": list(events), **kwargs}).encode()


class PublicClient:
    def __init__(self):
        self.calls = []
        self.stop = "cursor_end"

    def schedule(self, isin, block):
        self.calls.append((isin, block))
        return SchedulePageResult([ROW, dict(ROW, OFFERDATE="2027-01-25", OFFERDATESTART="2026-12-31",
                                             OFFERDATEEND="2027-01-14")], 1, self.stop)


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(bcs, "now", lambda: AT)
    yield engine
    engine.dispose()


@pytest.mark.parametrize("bad", [
    b"broken", selection(), selection(FIRST, FIRST), selection(FIRST, on="2026-12-31"),
    selection(FIRST, secret="private"), selection([*FIRST, "accepted"]), selection(["private", *FIRST[1:]]),
    selection(["XX0000000001", *FIRST[1:]]), selection([ISIN, "31.02.2027", FIRST[2]]),
    selection([ISIN, "02.01.2027", FIRST[2]]),
    selection([ISIN, FIRST[1], "03.01.27-04.01.27"]), selection([ISIN, FIRST[1], "30.12.26-31.12.26"]),
    selection([ISIN, FIRST[1], "05.01.27-01.01.27"]), b" " * (bcs.MAX_BYTES + 1),
])
def test_bad_input_never_reaches_network(db, bad):
    client = PublicClient()
    with pytest.raises(ValueError):
        bcs.sync_selection(db, client, bad)
    assert not client.calls


@pytest.mark.parametrize("rows,expected", [
    ([], "missing"), ([ROW, ROW], "ambiguous"), ([dict(ROW, ISIN="XX0000000001")], "ambiguous"),
    ([dict(ROW, OFFERDATEEND=None)], "incomplete"), ([dict(ROW, OFFERDATESTART="2026-12-29")], "different_start"),
    ([dict(ROW, OFFERDATEEND="2027-01-04")], "later"),
])
def test_cannot_infer_a_cutoff(rows, expected):
    event = bcs.parse_selection(selection(FIRST), AT.astimezone(bcs.MOSCOW).date())[0]
    assert bcs.compare(event, rows) == expected
    assert "broker_deadline" not in event and "participation" not in event


def test_one_query_per_issue_idempotent_and_preserves_previous_selection(db):
    client = PublicClient()
    for _ in range(2):
        client.calls.clear()
        assert bcs.sync_selection(db, client, selection(FIRST, SECOND)) == {"same": 1, "earlier": 1}
        assert client.calls == [(ISIN, "offers")]
    client.stop = "cursor_changed"
    with pytest.raises(MarketError):
        bcs.sync_selection(db, client, selection(FIRST))
    with Session(db) as session:
        data = bcs.calendar_view(session, AT, None)
        assert data["fresh"] and len(data["events"]) == 2
        assert data["events"][0]["end"] == "2027-01-01"
        assert data["events"][0]["moex_end"] == "2027-01-14"
        assert bcs.calendar_view(session, AT - timedelta(seconds=1), None) is None


def example():
    return dict(as_of="2027-01-01", notices=[], events=[
        dict(kind="redemption", date="2027-01-03", next_date="2027-01-03", reminder=True, secid="BOND"),
        dict(isin=ISIN, secid="BOND", board="TQCB", kind="offer", date="2027-01-25",
             window_start="2026-12-31", window_end="2027-01-14", next_date="2027-01-14",
             days_left=13, reminder=True, broker_deadline=None, participation="unconfirmed")])


def test_reminder_uses_earlier_date_and_keeps_participation_unknown(db):
    bcs.sync_selection(db, PublicClient(), selection(FIRST, SECOND))
    portfolio = example()
    with Session(db) as session:
        bcs.calendar_view(session, AT, portfolio)
    offer = portfolio["events"][0]
    assert offer["kind"] == "offer" and offer["days_left"] == 0
    assert offer["next_date"] == "2027-01-01" and offer["window_end"] == "2027-01-14"
    assert offer["bcs_window"]["date"] == "2027-01-25"
    assert offer["broker_deadline"] is None and offer["participation"] == "unconfirmed"


@pytest.mark.parametrize("case", ["stale", "other_date", "other_isin", "duplicate", "changed"])
def test_do_not_target_unverified_windows(db, case):
    bcs.sync_selection(db, PublicClient(), selection(FIRST, SECOND))
    portfolio = example()
    offer = portfolio["events"][1]
    at = AT
    if case == "stale":
        at += timedelta(days=1)
    if case == "other_date":
        offer["date"] = "2027-01-24"
    if case == "other_isin":
        offer["isin"] = "XX0000000001"
    if case == "duplicate":
        portfolio["notices"] = [dict(secid="BOND", board="TQCB", codes=["duplicate_offer"])]
    if case == "changed":
        offer["window_end"] = "2027-01-13"
    with Session(db) as session:
        assert bcs.calendar_view(session, at, portfolio)["fresh"] == (case != "stale")
    assert "bcs_window" not in offer and offer["next_date"] == "2027-01-14"
    assert bool(offer.get("check_bcs")) == (case == "changed")
