"""Private, explicitly enabled worker. Never replay a write, including after process death."""
from datetime import timedelta
from decimal import Decimal, localcontext
import os
from pathlib import Path
from time import sleep, monotonic

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.bonds.books import recent
from app.bonds.math import EstimateError
from app.config import Settings
from app.db import make_engine
from app.integrations.bcs.client import BrokerError
from app.integrations.bcs.orders import BcsTrading, CANCELLABLE, FINAL, LimitBuy
from app.market.sync import aware, now
from app.portfolio.confirmation_worker import observe, valid_request, verify_observation
from app.portfolio.execution import block, disarm, online, record
from app.portfolio.fees import account_tag, current_profile
from app.portfolio.models import BrokerOrder, FeeProfile, OrderReview, TradeAccess, TradingGate
from app.portfolio.performance import Incomplete
from app.portfolio.trade_auth import live


def heartbeat(engine, tag, boards, *, restart=False):
    with Session(engine) as session, session.begin():
        gate = session.get(TradingGate, 1, with_for_update=True)
        if not gate:
            gate = TradingGate(id=1, boards=[])
            session.add(gate)
        if restart or not online(gate, tag, now()) or gate.boards != boards:
            disarm(session, gate)
        gate.heartbeat, gate.account_tag, gate.boards = now(), tag, boards


def instruction(order, row):
    item = row.snapshot["item"]
    # M11 enforces lot size 1 in check_purchase. The BCS wire unit is one security.
    return LimitBuy(order.client_id, item["secid"], item["board"], item["lots"], Decimal(item["ask_pct"]))


def admission(session, settings, profile, access, gate, row, order, at):
    if (not settings.manual_trading or not online(gate, order.account_tag, at) or
            not gate.armed_at or gate.epoch != order.epoch or order.generation != gate.generation
            or aware(row.created_at) < aware(gate.armed_at) or row.snapshot["item"]["board"] not in gate.boards):
        return "stopped"
    if session.scalar(select(BrokerOrder.review_id).where(BrokerOrder.ended_at.is_(None),
                      BrokerOrder.review_id != row.id).limit(1)):
        return "order_pending"
    return valid_request(session, settings, profile, access, row, order, at)


def prepare(engine, settings, broker, key):
    # All slow broker reads precede the irreversible hand-off. Recheck under the same
    # row locks as the API so logout, stop or a new account during I/O wins.
    with Session(engine) as session:
        order, row = session.get(BrokerOrder, key), session.get(OrderReview, key)
        if order.state != "queued":
            return None
        tag, item = order.account_tag, row.snapshot["item"]
        error = admission(session, settings, current_profile(session, settings), session.get(TradeAccess, tag),
                          session.get(TradingGate, 1), row, order, now())
    started = now()
    if not error:
        try:
            limits, book = observe(broker, tag, item)
            broker.require_empty_book_of_orders()
        except BrokerError as exc:
            error = "active_orders" if exc.code == "active_orders" else "confirmation_unavailable"
        except EstimateError as exc:
            error = str(exc)
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
            error = "invalid_book"
    with Session(engine) as session, session.begin(), localcontext() as ctx:
        ctx.prec = 100
        profile = current_profile(session, settings, lock=True)
        access = session.get(TradeAccess, tag, with_for_update=True)
        gate = session.get(TradingGate, 1, with_for_update=True)
        row = session.get(OrderReview, key, with_for_update=True)
        order = session.get(BrokerOrder, key, with_for_update=True)
        if order.state != "queued" or order.attempted_at:
            return None
        error = admission(session, settings, profile, access, gate, row, order, now()) or error
        if not error:
            try:
                verify_observation(session, settings, profile, row, limits, book, {}, now())
                buy = instruction(order, row)
            except EstimateError as exc:
                error = str(exc)
            except (BrokerError, Incomplete, ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
                error = "limits_changed"
        end = now()
        error = admission(session, settings, profile, access, gate, row, order, end) or error
        if not error and (not recent(book.source_time, end) or not timedelta(0) <= end - started < timedelta(seconds=10)):
            error = "stale_book"
        if error:
            block(order, error)
            return None
        # Commit before the only POST. If interrupted here the recovery path can only GET.
        order.attempted_at = end
        record(order, "unknown", "awaiting_broker")
        return buy


def handoff(engine, settings, key):
    # A slow commit or stop between the durable claim and the one-shot request must
    # not revive an expired approval. Never run this path when recovering a claim.
    with Session(engine) as session, session.begin():
        profile = current_profile(session, settings, lock=True)
        row = session.get(OrderReview, key)
        access = session.get(TradeAccess, row.account_tag, with_for_update=True)
        gate = session.get(TradingGate, 1, with_for_update=True)
        order = session.get(BrokerOrder, key, with_for_update=True)
        if order.ended_at or order.state != "unknown" or order.reason != "awaiting_broker":
            return False
        at = now()
        error = admission(session, settings, profile, access, gate, row, order, at)
        if error or not timedelta(0) <= at - aware(order.attempted_at) < timedelta(seconds=2):
            block(order, error or "expired")
            return False
        return True


def save_report(engine, key, result, failure="status_unknown"):
    with Session(engine) as session, session.begin():
        order = session.get(BrokerOrder, key, with_for_update=True)
        if order.ended_at:
            return
        if result is None or (order.filled is not None and result[1] < order.filled):
            record(order, "unknown", failure)
            return
        state, order.filled, order.average = result
        order.checked_at = now()
        record(order, state, "cancel_uncertain" if order.cancel_attempted_at and state in CANCELLABLE else None)
        if state in FINAL:
            order.ended_at = now()
            order.active_slot = None


def take_cancellation(engine, settings, key):
    with Session(engine) as session, session.begin():
        profile = session.get(FeeProfile, 1, with_for_update=True)
        if not profile:
            return None
        access = session.get(TradeAccess, profile.account_tag, with_for_update=True)
        order = session.get(BrokerOrder, key, with_for_update=True)
        if (order.ended_at or order.state not in CANCELLABLE or not order.cancel_id or order.cancel_attempted_at):
            return None
        if (order.account_tag != profile.account_tag or not live(session, settings, access, profile.revision, now())
                or access.generation != order.cancel_generation
                or not timedelta(0) <= now() - aware(order.cancel_requested_at) < timedelta(seconds=30)):
            order.cancel_id = order.cancel_generation = order.cancel_requested_at = None
            record(order, order.state, "cancel_expired")
            return None
        order.cancel_attempted_at = now()
        record(order, "unknown", "cancel_uncertain")
        return order.cancel_id


def step(engine, settings, broker):
    if not settings.manual_trading:
        return
    with Session(engine) as session:
        pair = session.execute(select(BrokerOrder, OrderReview).join(OrderReview)
                               .where(BrokerOrder.ended_at.is_(None))
                               .order_by(BrokerOrder.requested_at).limit(1)).first()
        if not pair:
            return
        order, row = pair
        key, tag, queued = order.review_id, order.account_tag, order.state == "queued"
        if not queued:
            buy = instruction(order, row)
    if queued:
        buy = prepare(engine, settings, broker, key)
        if not buy or not handoff(engine, settings, key):
            return
        try:
            response = broker.buy(buy)
        except BrokerError:
            response = None
        save_report(engine, key, response)
        return
    try:
        if account_tag(broker.portfolio()) != tag:
            raise BrokerError("account_changed")
        response = broker.status(buy)
    except BrokerError:
        save_report(engine, key, None)
        return
    save_report(engine, key, response)
    if response[0] in CANCELLABLE:
        cancel_id = take_cancellation(engine, settings, key)
        if cancel_id:
            try:
                result = broker.cancel(buy, cancel_id)
            except BrokerError:
                result = None
            save_report(engine, key, result, "cancel_uncertain")


def run(engine, settings, broker, boards):
    heartbeat(engine, None, [], restart=True)
    tag, refresh = None, 0
    while True:
        try:
            if monotonic() >= refresh:
                try:
                    tag = account_tag(broker.portfolio())
                except BrokerError:
                    tag = None
                refresh = monotonic() + (30 if tag else 10)
            heartbeat(engine, tag, boards)
            step(engine, settings, broker)
        except Exception:
            # Never include exceptions, account fields, URLs or token data in logs.
            print("order_worker_check_failed", flush=True)
        sleep(3)


def main():
    settings = Settings()
    if not settings.manual_trading:
        return
    boards = sorted(set(os.environ.get("BCS_VERIFIED_PERCENT_BOARDS", "").split(",")) - {""})
    if not set(boards).issubset({"TQOB", "TQCB"}):
        raise SystemExit("invalid_board_config")
    try:
        token = Path("/run/secrets/bcs_trade").read_text(encoding="utf-8-sig").strip()
        if not token or not token.isascii() or any(ch.isspace() for ch in token):
            raise ValueError()
    except (OSError, ValueError):
        raise SystemExit("trade_credential_unavailable") from None
    engine = make_engine(settings)
    try:
        with engine.connect() as conn, BcsTrading(token) as broker:
            if not conn.execute(text("SELECT pg_try_advisory_lock(732190045)")).scalar_one():
                raise SystemExit("another_order_worker")
            conn.commit()
            run(engine, settings, broker, boards)
    except Exception:
        raise SystemExit("order_worker_unavailable") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
