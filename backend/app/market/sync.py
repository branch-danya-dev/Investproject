"""Serialized, bounded public ISS synchronization. No broker credentials enter storage."""
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import threading
from time import sleep

from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.integrations.moex.client import MoexClient, MarketError, EVENT_TABLES, json_safe, validate_instrument
from app.market.models import Issue, Instrument, Snapshot, ScheduleEvent, QuoteSample, SyncState

SOURCE = "MOEX_ISS_PUBLIC"
LOCK_ID = 732190032
_local_lock = threading.Lock()


def now():
    return datetime.now(timezone.utc)


def aware(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def fresh(state, ttl, at=None):
    return bool(state and state.last_success and aware(state.last_success) + timedelta(seconds=max(0, ttl)) > (at or now()))


@contextmanager
def sync_lock(engine):
    """A session-level PostgreSQL lock spans network reads and atomic writes."""
    if engine.dialect.name == "postgresql":
        with engine.connect() as conn:
            acquired = conn.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": LOCK_ID}).scalar_one()
            conn.commit()
            try:
                yield acquired
            finally:
                if acquired:
                    conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID})
                    conn.commit()
    else:
        acquired = _local_lock.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                _local_lock.release()


class RateLimitedMoex(MoexClient):
    def __init__(self, *, interval, **kwargs):
        super().__init__(**kwargs)
        self.interval = max(0.1, interval)

    def _get(self, path, params):
        try:
            return super()._get(path, params)
        finally:
            # The database lock remains held through this pause across workers.
            sleep(self.interval)


def state_key(kind, secid=None, board=None):
    return f"{kind}:{secid}:{board}" if secid else f"{kind}:{board}" if board else kind


def needs_payment_refresh(session, secid, board):
    # Older M3 snapshots only have a combined flag, often caused by empty offers.
    schedule = session.get(SyncState, state_key("schedule", secid, board))
    return bool(schedule and schedule.result in ("success", "incomplete") and
                (not session.get(SyncState, state_key("offers", secid, board)) or
                 not session.get(SyncState, state_key("coupons", secid, board))))


def quote_source_time(bond):
    # ISS UPDATETIME is a Moscow wall-clock time, SYSTIME supplies the date.
    day, clock = bond.get("market_system_time"), bond.get("market_update_time")
    if not isinstance(day, str) or not isinstance(clock, str):
        return None
    try:
        value = datetime.strptime(day[:10] + " " + clock, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return value.replace(tzinfo=timezone(timedelta(hours=3))).isoformat()


def record(session, key, *, error=None, incomplete=False, source_time=None):
    state = session.get(SyncState, key)
    if state is None:
        state = SyncState(key=key, source=SOURCE, result="pending", incomplete=False)
        session.add(state)
    state.last_attempt = now()
    state.result = "failed" if error else "incomplete" if incomplete else "success"
    state.error = error
    if not error:
        state.last_success = state.last_attempt
        state.source_time = source_time
        state.incomplete = incomplete


def store_registry(session, boards):
    issues = {i.isin: i for i in session.scalars(select(Issue))}
    instruments = {(i.secid, i.board): i for i in session.scalars(select(Instrument))}
    timestamp = now()
    for entries, _ in boards.values():
        for entry in entries:
            secid, board, isin = (entry[k] for k in ("secid", "board", "isin"))
            validate_instrument(secid, board)
            current = instruments.get((secid, board))
            if current and current.isin != isin:
                raise MarketError("registry_identity_changed")
            if isin not in issues:
                issues[isin] = Issue(isin=isin, name=entry["name"])
                session.add(issues[isin])
            else:
                issues[isin].name = entry["name"]
    session.flush()
    for board, (entries, incomplete) in boards.items():
        seen = set()
        for entry in entries:
            secid = entry["secid"]
            seen.add(secid)
            current = instruments.get((secid, board))
            if current is None:
                current = Instrument(secid=secid, board=board, isin=entry["isin"])
                session.add(current)
                instruments[(secid, board)] = current
            current.name = entry["name"]
            current.active = entry["active"]
            for key, limit in (("bond_type", 256), ("registry_currency", 12), ("registry_maturity", 10),
                               ("issuer_inn", 10), ("issuer_name", 1024), ("security_type", 48)):
                value = entry.get(key)
                setattr(current, key, value if isinstance(value, str) and len(value) <= limit else None)
            current.seen_at = timestamp
        if not incomplete:
            for (secid, mode), current in instruments.items():
                if mode == board and secid not in seen:
                    current.active = False
        record(session, state_key("registry", board=board), incomplete=incomplete)


def event_rows(secid, board, schedules):
    rows = []
    seen = set()
    for block, result in schedules.items():
        if not result.pagination_finished:
            raise MarketError("schedule_incomplete")
        for raw in result.rows:
            if raw.get("SECID") not in (None, secid):
                raise MarketError("schedule_identity_mismatch")
            kind = ("coupon" if block == "coupons" else "offer" if block == "offers"
                    else "redemption" if str(raw.get("DATA_SOURCE", "")).lower() == "maturity" else "amortization")
            field = {"coupon": "COUPONDATE", "offer": "OFFERDATE",
                     "redemption": "AMORTDATE", "amortization": "AMORTDATE"}[kind]
            date = raw.get(field)
            if date in (None, "", "0000-00-00"):
                date = None
            else:
                try:
                    datetime.strptime(date, "%Y-%m-%d")
                except (TypeError, ValueError):
                    raise MarketError("invalid_schedule_date") from None
            amount = raw.get("VALUE")
            try:
                amount = Decimal(str(amount)) if amount is not None else None
                if amount is not None and not amount.is_finite():
                    raise ValueError()
            except (InvalidOperation, ValueError):
                raise MarketError("invalid_schedule_amount") from None
            canonical = json.dumps([kind, json_safe(raw)], sort_keys=True, ensure_ascii=False)
            key = hashlib.sha256(canonical.encode()).hexdigest()
            if key in seen:
                raise MarketError("duplicate_schedule_event")
            seen.add(key)
            rows.append(ScheduleEvent(secid=secid, board=board, event_key=key, kind=kind,
                        event_date=date, amount=amount, currency=raw.get("FACEUNIT"), raw=json_safe(raw)))
    return rows


class Synchronizer:
    def __init__(self, engine, settings, client_factory=None):
        self.engine = engine
        self.settings = settings
        self.client_factory = client_factory or (lambda: RateLimitedMoex(
            interval=settings.market_request_interval, trust_env=settings.moex_trust_env))

    def ttl(self, kind):
        return max(0, getattr(self.settings, {"registry": "registry_ttl_seconds", "spec": "spec_ttl_seconds",
                   "quote": "quote_ttl_seconds", "schedule": "schedule_ttl_seconds"}[kind]))

    def due(self, session, key, kind, force=False):
        state = session.get(SyncState, key)
        return force or bool(state and state.result == "failed") or not fresh(state, self.ttl(kind))

    def _failure(self, keys, code):
        with Session(self.engine) as session, session.begin():
            for key in keys:
                record(session, key, error=code)

    def registry(self, *, force=False):
        keys = [state_key("registry", board=b) for b in ("TQOB", "TQCB")]
        with sync_lock(self.engine) as acquired:
            if not acquired:
                return "busy"
            with Session(self.engine) as session:
                if not any(self.due(session, k, "registry", force) for k in keys):
                    return "cached"
            try:
                with self.client_factory() as client:
                    boards = client.registry()
                with Session(self.engine) as session, session.begin():
                    store_registry(session, boards)
                return "success"
            except (MarketError, SQLAlchemyError) as exc:
                self._failure(keys, exc.code if isinstance(exc, MarketError) else "storage_error")
                return "failed"

    def instrument(self, secid, board, *, force=False):
        validate_instrument(secid, board)
        keys = {kind: state_key(kind, secid, board) for kind in ("spec", "quote", "schedule")}
        with sync_lock(self.engine) as acquired:
            if not acquired:
                return "busy"
            with Session(self.engine) as session:
                due = {kind for kind, key in keys.items() if self.due(session, key, kind, force)}
                if needs_payment_refresh(session, secid, board):
                    due.add("schedule")
                exists = session.get(Instrument, (secid, board)) is not None
            if not due:
                return "cached"
            if not exists:
                return "not_found"
            try:
                client = self.client_factory()
            except MarketError as exc:
                self._failure(list(keys.values()), exc.code)
                return "failed"
            with client:
                if due.intersection(("spec", "quote")):
                    try:
                        bond = client.bond(secid, board)
                        with Session(self.engine) as session, session.begin():
                            inst = session.get(Instrument, (secid, board))
                            if inst.isin != bond["isin"]:
                                raise MarketError("instrument_identity_mismatch")
                            snap = session.get(Snapshot, (secid, board))
                            if snap is None:
                                snap = Snapshot(secid=secid, board=board, source=SOURCE)
                                session.add(snap)
                            if "spec" in due:
                                for field in ("nominal", "nominal_on_settlement", "face_currency", "settlement_currency",
                                              "accrued_interest", "lot_size", "min_price_step", "coupon_percent",
                                              "coupon_amount", "next_coupon", "maturity_date", "settlement_date",
                                              "offer_date"):
                                    setattr(snap, field, bond.get(field))
                                record(session, keys["spec"])
                            if "quote" in due:
                                snap.trading_status = bond.get("trading_status")
                                if bond["market_row_available"] and (
                                    bond["last_price_pct"] is not None or bond["exchange_yield_pct"] is not None):
                                    snap.last_price_pct = bond["last_price_pct"]
                                    snap.exchange_yield_pct = bond["exchange_yield_pct"]
                                    snap.source_time = quote_source_time(bond)
                                    fingerprint = hashlib.sha256(json.dumps(json_safe([
                                        snap.last_price_pct, snap.exchange_yield_pct, snap.source_time
                                    ]), ensure_ascii=False).encode()).hexdigest()
                                    if (snap.last_price_pct is not None or snap.exchange_yield_pct is not None) and not session.get(
                                            QuoteSample, (secid, board, fingerprint)):
                                        session.add(QuoteSample(secid=secid, board=board, fingerprint=fingerprint,
                                            price=snap.last_price_pct, yield_pct=snap.exchange_yield_pct, source=SOURCE,
                                            source_time=snap.source_time, received_at=now()))
                                    record(session, keys["quote"], source_time=snap.source_time,
                                           incomplete=snap.last_price_pct is None)
                                else:
                                    record(session, keys["quote"], error="empty_marketdata")
                    except (MarketError, SQLAlchemyError) as exc:
                        self._failure([keys[k] for k in due.intersection(("spec", "quote"))],
                                      exc.code if isinstance(exc, MarketError) else "storage_error")
                if "schedule" in due:
                    try:
                        schedules = {block: client.schedule(secid, block) for block in EVENT_TABLES}
                        rows = event_rows(secid, board, schedules)
                        with Session(self.engine) as session, session.begin():
                            removal = delete(ScheduleEvent).where(ScheduleEvent.secid == secid,
                                                                    ScheduleEvent.board == board)
                            # Empty blocks do not prove that previously observed events disappeared.
                            keep = []
                            if not schedules["offers"].rows: keep.append("offer")
                            if not schedules["coupons"].rows: keep.append("coupon")
                            if not schedules["amortizations"].rows: keep.extend(("amortization", "redemption"))
                            if keep:
                                removal = removal.where(ScheduleEvent.kind.not_in(keep))
                            session.execute(removal)
                            session.add_all(rows)
                            record(session, keys["schedule"], incomplete=any(not r.rows for r in schedules.values()))
                            # Retained rows from old, now empty blocks are historical only.
                            for block in EVENT_TABLES:
                                record(session, state_key(block, secid, board), incomplete=not schedules[block].rows)
                    except (MarketError, SQLAlchemyError) as exc:
                        self._failure([keys["schedule"]], exc.code if isinstance(exc, MarketError) else "storage_error")
        return "attempted"
