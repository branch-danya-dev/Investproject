"""Private execution endpoints. Only an explicit buy command can create a broker order."""
from datetime import timedelta
from decimal import localcontext
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.selection_rules import StrictModel, VERSION
from app.integrations.bcs.orders import CANCELLABLE
from app.market.sync import aware, now
from app.portfolio.auth import require_auth
from app.portfolio.fees import current_profile
from app.portfolio.models import BrokerOrder, FeeProfile, OrderReview, TradeAccess, TradingGate
from app.portfolio.trade_auth import PATH, authorized
from app.portfolio.trade_confirmation import Confirm, validate_confirmation


class Arm(StrictModel):
    account_revision: str = Field(pattern=VERSION)
    generation: str = Field(pattern=VERSION)
    epoch: str = Field(pattern=VERSION)
    action: Literal["enable_manual_buys"]


class Purchase(Confirm):
    epoch: str = Field(pattern=VERSION)
    action: Literal["send_limit_day_buy"]


class Cancel(StrictModel):
    account_revision: str = Field(pattern=VERSION)
    generation: str = Field(pattern=VERSION)
    client_id: str = Field(pattern=r"^[a-f0-9-]{36}$")
    action: Literal["cancel_remainder"]


def online(gate, tag, at):
    return bool(gate and gate.account_tag == tag and gate.heartbeat and
                timedelta(0) <= at - aware(gate.heartbeat) < timedelta(seconds=20))


def record(order, state, reason=None):
    if (order.state, order.reason) != (state, reason) or not order.events or order.events[-1]["filled"] != order.filled:
        order.events = [*order.events, dict(at=now().isoformat(), state=state, reason=reason, filled=order.filled)]
    order.state, order.reason = state, reason


def block(order, reason):
    order.ended_at = now()
    order.active_slot = None
    record(order, "blocked", reason)


def disarm(session, gate):
    gate.epoch = uuid4().hex
    gate.generation = gate.armed_at = None
    for order in session.scalars(select(BrokerOrder).where(BrokerOrder.state == "queued").with_for_update()):
        block(order, "stopped")


def public_order(order, row):
    item = row.snapshot["item"]
    return dict(client_id=order.client_id, review_id=order.review_id, name=item["name"], isin=item["isin"],
                board=item["board"], quantity=item["lots"], limit=item["ask_pct"], total=item["total"],
                state=order.state, reason=order.reason, filled=order.filled, average=order.average,
                requested_at=aware(order.requested_at), checked_at=aware(order.checked_at),
                cancel_requested=bool(order.cancel_id), active=not order.ended_at, events=order.events,
                can_cancel=order.state in CANCELLABLE and not order.cancel_id and not order.ended_at)


def execution_state(session, settings, request):
    profile = session.get(FeeProfile, 1)
    gate = session.get(TradingGate, 1)
    at = now()
    result = dict(configured=settings.manual_trading, online=False, armed=False, epoch=None,
                  account_revision=None, boards=[], orders=[], busy=False)
    if not profile:
        return result
    tag = profile.account_tag
    result["account_revision"] = profile.revision
    pairs = session.execute(select(BrokerOrder, OrderReview).join(OrderReview)
                            .where(BrokerOrder.account_tag == tag)
                            .order_by(BrokerOrder.ended_at.is_(None).desc(), BrokerOrder.requested_at.desc())
                            .limit(30))
    result["orders"] = [public_order(order, row) for order, row in pairs]
    result["busy"] = session.scalar(select(BrokerOrder.review_id).where(BrokerOrder.ended_at.is_(None)).limit(1)) is not None
    if settings.manual_trading and online(gate, tag, at):
        result.update(online=True, boards=gate.boards, armed_at=aware(gate.armed_at))
        access = session.get(TradeAccess, tag)
        if authorized(session, settings, access, profile.revision, at, request):
            result.update(epoch=gate.epoch, armed=bool(gate.generation == access.generation and gate.armed_at))
    return result


def command_context(session, settings, request, cmd):
    if not settings.manual_trading:
        raise HTTPException(403, "trading_disabled")
    # Cancellation remains available during a read-only portfolio refresh.
    profile = (session.get(FeeProfile, 1, with_for_update=True) if isinstance(cmd, Cancel)
               else current_profile(session, settings, lock=True))
    if not profile or profile.revision != cmd.account_revision:
        return "account_changed"
    access = session.get(TradeAccess, profile.account_tag, with_for_update=True)
    if (not authorized(session, settings, access, profile.revision, now(), request)
            or access.generation != cmd.generation):
        raise HTTPException(403, "approval_required")
    gate = session.get(TradingGate, 1, with_for_update=True)
    if not online(gate, profile.account_tag, now()):
        return "worker_offline"
    if isinstance(cmd, Cancel):
        order = session.scalar(select(BrokerOrder).where(BrokerOrder.client_id == cmd.client_id,
                               BrokerOrder.account_tag == profile.account_tag).with_for_update())
        if not order or order.ended_at or order.state not in CANCELLABLE or order.cancel_id:
            return "cannot_cancel"
        order.cancel_id, order.cancel_generation = str(uuid4()), access.generation
        order.cancel_requested_at = now()
        record(order, order.state, "cancel_requested")
        return None
    if gate.epoch != cmd.epoch:
        return "stopped"
    if session.scalar(select(BrokerOrder.review_id).where(BrokerOrder.ended_at.is_(None)).limit(1)):
        return "order_pending"
    if isinstance(cmd, Arm):
        if not gate.boards:
            return "board_unverified"
        gate.generation, gate.epoch, gate.armed_at = access.generation, uuid4().hex, now()
        return None
    if not gate.armed_at or gate.generation != access.generation:
        return "stopped"
    error = validate_confirmation(session, settings, request, cmd)
    if error:
        return error
    row = session.get(OrderReview, cmd.review_id)
    if aware(row.created_at) < aware(gate.armed_at):
        return "prepare_again"
    if row.snapshot["item"]["board"] not in gate.boards:
        return "board_unverified"
    last = session.scalar(select(BrokerOrder.ended_at).where(BrokerOrder.account_tag == profile.account_tag,
                          BrokerOrder.attempted_at.is_not(None)).order_by(BrokerOrder.ended_at.desc()).limit(1))
    if last and min(aware(profile.checked_at), aware(row.created_at)) <= aware(last):
        return "sync_required"
    order = BrokerOrder(client_id=str(uuid4()), review_id=row.id, generation=access.generation,
                        epoch=gate.epoch, account_tag=profile.account_tag, terms=cmd.terms,
                        requested_at=now(), events=[])
    order.active_slot = 1
    record(order, "queued")
    session.add(order)
    return None


def execution_router(engine, settings):
    router = APIRouter(prefix=PATH)

    @router.get("/orders")
    def journal(request: Request):
        require_auth(engine, request, settings.portfolio_access)
        with Session(engine) as session:
            return execution_state(session, settings, request)

    @router.post("/stop")
    def stop(request: Request):
        # No worker, market session, active plan or second password needed to halt new orders.
        require_auth(engine, request, settings.portfolio_access, write=True)
        with Session(engine) as session, session.begin():
            gate = session.get(TradingGate, 1, with_for_update=True)
            if gate:
                disarm(session, gate)
            active = session.scalar(select(BrokerOrder.review_id).where(BrokerOrder.ended_at.is_(None)).limit(1))
        return dict(stopped=True, outstanding=bool(active))

    def apply(request, cmd):
        require_auth(engine, request, settings.portfolio_access, write=True)
        with Session(engine) as session, session.begin(), localcontext() as ctx:
            ctx.prec = 100
            error = command_context(session, settings, request, cmd)
        return {"error": error} if error else {"recorded": True}

    @router.post("/arm")
    def arm(request: Request, cmd: Arm):
        return apply(request, cmd)

    @router.post("/orders")
    def submit(request: Request, cmd: Purchase):
        return apply(request, cmd)

    @router.post("/cancel")
    def cancel(request: Request, cmd: Cancel):
        return apply(request, cmd)

    return router
