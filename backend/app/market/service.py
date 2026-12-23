from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import threading

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.bonds.events import calendar
from app.market.corporate import CorporateData
from app.market.models import Instrument, Snapshot, ScheduleEvent, SyncState
from app.market.sync import Synchronizer, aware, fresh, needs_payment_refresh, now, state_key
from app.logging_config import get_logger


class MarketService:
    """One bounded worker per process. Database locks also serialize other processes."""
    def __init__(self, engine, settings):
        self.engine = engine
        self.settings = settings
        self.sync = Synchronizer(engine, settings)
        self.corporate = CorporateData()
        # Privately scoped by the confirmed account. Access under the portfolio control lock.
        self.bond_scans = {}
        self.simulation_plans = {}
        self.review_lines = {}
        self.virtual_scans = {}
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="market-sync")
        self.guard = threading.Lock()
        self.pending = set()
        self.stop = threading.Event()
        self.timer = None

    def submit(self, key, fn):
        with self.guard:
            if self.stop.is_set() or key in self.pending or len(self.pending) >= 128:
                return False
            self.pending.add(key)
            self.pool.submit(self._run, key, fn)
            return True

    def _run(self, key, fn):
        try:
            fn()
        except Exception as exc:
            get_logger().warning("market_worker_failed", extra={"error_type": type(exc).__name__})
        finally:
            with self.guard:
                self.pending.discard(key)

    def start(self):
        def loop():
            while not self.stop.is_set():
                self.submit("registry", self.sync.registry)
                self.stop.wait(60)
        self.timer = threading.Thread(target=loop, daemon=True, name="registry-timer")
        self.timer.start()

    def close(self):
        self.stop.set()
        if self.timer:
            self.timer.join(timeout=2)
        self.pool.shutdown(wait=True, cancel_futures=True)

    def search(self, query, limit=50):
        with Session(self.engine) as s:
            q = select(Instrument)
            if query:
                q = q.where(Instrument.secid.icontains(query, autoescape=True) |
                            Instrument.isin.icontains(query, autoescape=True) |
                            Instrument.name.icontains(query, autoescape=True))
            return [{"secid": i.secid, "board": i.board, "isin": i.isin,
                     "name": i.name, "active": i.active}
                    for i in s.scalars(q.order_by(Instrument.name, Instrument.secid).limit(limit))]

    def registry_status(self):
        with Session(self.engine) as s:
            counts = dict(s.execute(select(Instrument.board, func.count()).group_by(Instrument.board)).all())
            boards = {}
            for board in ("TQOB", "TQCB"):
                st = s.get(SyncState, state_key("registry", board=board))
                boards[board] = {"count": counts.get(board, 0), "result": st.result if st else "pending",
                    "fresh": fresh(st, self.sync.ttl("registry")) and st.result != "failed",
                    "last_success": aware(st.last_success).isoformat() if st and st.last_success else None,
                    "incomplete": st.incomplete if st else True}
            return boards

    def card(self, secid, board):
        with Session(self.engine) as s:
            i = s.get(Instrument, (secid, board))
            if i is None:
                return None
            snap = s.get(Snapshot, (secid, board))
            data = {"secid": secid, "board": board, "isin": i.isin, "name": i.name,
                    "active": i.active, "execution_ready": False, "market_data_delayed": True,
                    "source": "MOEX_ISS_PUBLIC"}
            fields = ("nominal", "nominal_on_settlement", "face_currency", "settlement_currency",
                      "accrued_interest", "lot_size", "min_price_step", "last_price_pct",
                      "exchange_yield_pct", "coupon_percent", "coupon_amount", "next_coupon", "maturity_date",
                      "settlement_date", "trading_status")
            data.update({field: getattr(snap, field) if snap else None for field in fields})
            quality = {}
            for kind in ("spec", "quote", "schedule"):
                state = s.get(SyncState, state_key(kind, secid, board))
                source_stale = None
                if state and state.source_time:
                    try:
                        source_at = datetime.fromisoformat(state.source_time)
                        if source_at.tzinfo:
                            source_stale = now() - source_at > timedelta(seconds=self.sync.ttl(kind) + 900)
                    except ValueError:
                        pass
                quality[kind] = {"fresh": fresh(state, self.sync.ttl(kind)) and state.result != "failed",
                    "source": state.source if state else None,
                    "last_success": aware(state.last_success).isoformat() if state and state.last_success else None,
                    "source_time": state.source_time if state else None,
                    "source_stale": source_stale,
                    "last_attempt": aware(state.last_attempt).isoformat() if state and state.last_attempt else None,
                    "result": state.result if state else "pending",
                    "error": state.error if state else None,
                    "incomplete": state.incomplete if state else True}
            events = [{"kind": e.kind, "date": e.event_date, "amount": e.amount, "currency": e.currency}
                      for e in s.scalars(select(ScheduleEvent).where(ScheduleEvent.secid == secid,
                        ScheduleEvent.board == board).order_by(ScheduleEvent.event_date, ScheduleEvent.kind))]
            data.update(quality=quality, schedule=events,
                        corporate_events=calendar(s, self.settings, [(secid, board)], now()))
            return data

    def request_card(self, secid, board, force=False):
        if not force:
            with Session(self.engine) as s:
                states = [(kind, s.get(SyncState, state_key(kind, secid, board)))
                          for kind in ("spec", "quote", "schedule")]
                cached = all(
                    (fresh(st, self.sync.ttl(kind)) and st.result != "failed") or
                    (st and st.result == "failed" and st.last_attempt and
                     aware(st.last_attempt) + timedelta(seconds=60) > now())
                    for kind, st in states)
                if cached and not needs_payment_refresh(s, secid, board):
                    return False
        return self.submit(f"{secid}:{board}", lambda: self.sync.instrument(secid, board, force=force))

    def is_pending(self, secid, board):
        with self.guard:
            return f"{secid}:{board}" in self.pending

    def registry_pending(self):
        with self.guard:
            return "registry" in self.pending
