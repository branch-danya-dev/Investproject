"""Private worker. The API process never receives the broker token."""
import os
from contextlib import nullcontext
from datetime import timedelta
from time import sleep, monotonic

from sqlalchemy.orm import Session
from sqlalchemy import select
from app.config import Settings
from app.bonds.books import process_batch
from app.db import make_engine
from app.integrations.bcs.client import BcsReadOnly
from app.market.sync import Synchronizer, aware, now
from app.market.models import Instrument
from app.portfolio.fees import refresh_account
from app.portfolio.simulation_worker import process_simulation
from app.portfolio.review_worker import process_review
from app.portfolio.confirmation_worker import process_confirmation
from app.portfolio.models import Control, FeeProfile, Position
from app.portfolio.sync import PortfolioSync, worker_lock


def refresh_owned_market(engine, settings):
    with Session(engine) as s:
        identities = {(row.ticker, row.board) for row in
                      s.scalars(select(Position).where(Position.board.in_(("TQOB", "TQCB"))))
                      if row.quantity is not None and row.quantity != 0}
        missing = any(s.get(Instrument, identity) is None for identity in identities)
    sync = Synchronizer(engine, settings)
    if missing:
        sync.registry()
    for ticker, board in identities:
        sync.instrument(ticker, board)


def tick(engine, settings, broker, *, startup=False):
    with worker_lock(engine) as locked:
        if not locked: return False
        with Session(engine) as s, s.begin():
            control = s.get(Control, 1, with_for_update=True)
            if control is None: return False
            due = not control.finished_at or aware(control.finished_at) + timedelta(
                seconds=max(60, settings.portfolio_sync_seconds)) <= now()
            # A running state with no advisory lock belongs to a stopped worker.
            if not startup and control.state not in ("queued", "running") and not due: return False
            control.state = "running"
            # A failed check (including a database error) must not reuse the previous account.
            profile = s.get(FeeProfile, 1, with_for_update=True)
            if profile:
                profile.checked_at = None
        sync = PortfolioSync(engine, settings, lambda: nullcontext(broker))
        try:
            try:
                tag = refresh_account(engine, broker)
            except Exception:
                tag = None
                print("fee_account_check_failed", flush=True)
            sync.run(account_tag=tag)
        except Exception:
            # Never log broker payloads or exception text.
            sync.fail(("positions", "cash", "trades", "operations", "other_assets"), "worker_error")
        finally:
            with Session(engine) as s, s.begin():
                control = s.get(Control, 1, with_for_update=True)
                control.state, control.finished_at = "idle", now()
        return True


def check_line(engine, settings, broker):
    decision = process_confirmation(engine, settings, broker)
    if decision is not None:
        return decision
    reviewed = process_review(engine, settings, broker)
    return process_simulation(engine, settings, broker) if reviewed is None else reviewed


def main():
    settings = Settings()
    engine = make_engine(settings)
    token = os.environ.get("BCS_READ_ONLY_REFRESH_TOKEN", "")
    try:
        if not token.strip():
            with Session(engine) as s, s.begin():
                control = s.get(Control, 1, with_for_update=True)
                if control: control.state = "disabled"
            print("portfolio_worker_disabled", flush=True)
            while True: sleep(60)
        with BcsReadOnly(token) as broker:
            with Session(engine) as s, s.begin():
                control = s.get(Control, 1, with_for_update=True)
                if control and control.state == "disabled":
                    control.state, control.finished_at = "idle", None
            next_market = 0
            startup = True
            while True:
                try:
                    tick(engine, settings, broker, startup=startup)
                    startup = False
                except Exception: print("portfolio_worker_retry", flush=True)
                try:
                    process_batch(engine, broker, simulation_step=lambda: check_line(engine, settings, broker))
                except Exception: print("book_worker_retry", flush=True)
                if settings.market_auto_sync and monotonic() >= next_market:
                    try: refresh_owned_market(engine, settings)
                    except Exception: print("portfolio_market_refresh_failed", flush=True)
                    next_market = monotonic() + 60
                sleep(5)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
