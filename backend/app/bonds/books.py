"""The isolated BCS worker is the only process that can fetch an ask book."""
from datetime import datetime, timedelta
from decimal import Decimal
from time import monotonic, sleep

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.math import Ask, EstimateError
from app.integrations.bcs.client import BrokerError
from app.market.models import AskSnapshot
from app.market.sync import aware, now
from app.portfolio.models import Control

TTL = timedelta(seconds=30)
CLOCK_SKEW = timedelta(seconds=3)
DEPTH = 20
BOOK_BATCH = 12


def recent(timestamp, at):
    return timestamp is not None and -CLOCK_SKEW <= at - aware(timestamp) < TTL


def request_book(session, identity, at):
    """Caller holds a lock on the instrument to coalesce simultaneous requests."""
    control = session.get(Control, 1)
    if not control or control.state == "disabled":
        raise EstimateError("broker_disabled")
    row = session.get(AskSnapshot, identity)
    if row is None:
        session.add(AskSnapshot(secid=identity[0], board=identity[1], requested_at=at))
        return None
    if row.finished_at is None and recent(row.requested_at, at):
        return None
    if row.finished_at and at - aware(row.finished_at) < timedelta(seconds=5) and row.error:
        raise EstimateError(row.error)
    if row.asks and recent(row.source_time, at) and recent(row.finished_at, at):
        return row
    row.requested_at = at
    row.source_time = row.finished_at = row.error = row.asks = row.bids = None
    return None


def read_book(broker, row):
    data = broker.market_book(row.secid, row.board, depth=DEPTH)["book"]
    try:
        timestamp = datetime.fromisoformat(data["dateTime"].replace("Z", "+00:00"))
        if timestamp.utcoffset() is None or not recent(timestamp, now()):
            raise EstimateError("stale_book")
    except (KeyError, AttributeError, ValueError, TypeError):
        raise EstimateError("stale_book") from None
    asks = data["asks"]
    if not asks:
        raise EstimateError("empty_book")
    if len(asks) > DEPTH or (data["bids"] and
            max(level["price"] for level in data["bids"]) >= min(level["price"] for level in asks)):
        raise EstimateError("invalid_book")
    # Discard every other upstream field. Decimal prices are preserved as strings.
    row.asks = [[str(level["price"]), level["quantity"]] for level in asks]
    row.bids = [[str(level["price"]), level["quantity"]] for level in data["bids"]]
    row.source_time = timestamp


def process_book(engine, broker):
    """Commit each book separately. Stop draining on an upstream failure or empty queue."""
    with Session(engine) as session, session.begin():
        row = session.scalar(select(AskSnapshot).where(
            AskSnapshot.finished_at.is_(None), AskSnapshot.requested_at > now() - TTL
        ).order_by(AskSnapshot.requested_at).limit(1).with_for_update(skip_locked=True))
        if not row:
            return False
        proceed = True
        try:
            read_book(broker, row)
        except BrokerError:
            row.error = "book_unavailable"
            proceed = False
        except EstimateError as exc:
            row.error = str(exc)
        row.finished_at = now()
        return proceed


def process_batch(engine, broker, *, simulation_step=None):
    """Pace a single reader below the BCS quota, regularly yielding to account sync."""
    deadline = monotonic() + 8
    for index in range(BOOK_BATCH):
        if index:
            sleep(0.3)
        if monotonic() >= deadline:
            break
        # Both queues share the same request pacing and batch cap.
        progress = simulation_step() if simulation_step else None
        if progress is None:
            progress = process_book(engine, broker)
        if not progress:
            break


def ask_levels(row):
    # Automatic estimates currently support single-unit lots only.
    return [Ask(Decimal(price), size) for price, size in row.asks]
