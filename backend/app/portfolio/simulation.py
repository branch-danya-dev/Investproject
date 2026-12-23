"""Paper journal. The client can reference an M9 result but cannot provide fills or prices."""
from datetime import datetime, timedelta
from decimal import Decimal, DecimalException, localcontext

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.selection_rules import StrictModel, VERSION
from app.market.models import Snapshot
from app.market.sync import aware, now
from app.portfolio.auth import require_auth
from app.portfolio.fees import current_profile
from app.portfolio.models import ReinvestmentPolicy, SelectionLibrary, Simulation
from app.portfolio.performance import Incomplete
from app.portfolio.reinvestment import budget, ledger_snapshot
from app.portfolio.sync import digest


class StartSimulation(StrictModel):
    account_revision: str = Field(pattern=VERSION)
    plan_id: str = Field(pattern=r"^[a-f0-9]{64}$")


def encode(value):
    return jsonable_encoder(value, custom_encoder={Decimal: lambda d: format(d, "f")})


def freeze_items(session, source):
    items = []
    for line in source["items"]:
        snap = session.get(Snapshot, (line["secid"], line["board"]))
        items.append(dict(**{key: line[key] for key in (
            "secid", "board", "isin", "name", "lots", "ask_pct", "total", "book_at", "settlement")},
            face=snap.nominal_on_settlement, tick=snap.min_price_step, accrued=snap.accrued_interest))
    return items


def remember_plan(session, market, account, result, strategy):
    """Bounded, ephemeral tickets under the same account lock as the M9 calculation."""
    source = result["plan"]
    items = freeze_items(session, source)
    plan = encode(dict(rule=strategy.rule, monthly_target=strategy.monthly_target, budget=source["budget"],
                       total=source["total"], fee_pct=source["fee_pct"], items=items))
    owner = (account.account_tag, account.revision, result["revision"], result["library_revision"])
    key = digest("paper-v1", owner, strategy.model_dump(), plan)
    expiry = datetime.fromisoformat(source["expires_at"])
    cache = market.simulation_plans
    for old in [k for k, item in cache.items() if item["expiry"] <= now()]:
        del cache[old]
    if len(cache) >= 64 and key not in cache:
        del cache[next(iter(cache))]
    cache[key] = dict(owner=owner, strategy=strategy, plan=dict(plan, as_of=source["as_of"]),
                      expiry=expiry, summary=digest(result["summary"]))
    source["simulation_id"] = key
    return cache[key]


def start(session, market, account, command):
    previous = session.get(Simulation, command.plan_id)
    if previous:
        return None if previous.account_tag == account.account_tag and not previous.portfolio_id else "plan_expired"
    ticket = market.simulation_plans.get(command.plan_id)
    if not ticket or ticket["expiry"] <= now():
        return "plan_expired"
    tag = account.account_tag
    stored = session.get(ReinvestmentPolicy, tag)
    library = session.get(SelectionLibrary, tag)
    if ticket["owner"] != (tag, account.revision, stored.revision if stored else None,
                            library.revision if library else None):
        return "plan_changed"
    at = now()
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            snapshot = ledger_snapshot(session, market.settings, tag, at)
            if digest(budget(snapshot, ticket["strategy"], at, stored)) != ticket["summary"]:
                return "plan_changed"
    except (Incomplete, DecimalException, ValueError, OverflowError):
        return "plan_changed"
    if ticket["expiry"] <= now():
        return "plan_expired"
    session.add(Simulation(id=command.plan_id, account_tag=tag, account_revision=account.revision,
                           started_at=at, expires_at=ticket["expiry"], pending=True,
                           plan=ticket["plan"], results=[]))
    return None


def view(run, at):
    results = list(run.results)
    expired = aware(run.expires_at) <= at
    lines = []
    for index, item in enumerate(run.plan["items"]):
        result = results[index] if index < len(results) else (
            dict(status="skipped", reason="expired", lots=0) if expired else dict(status="pending"))
        lines.append(dict(**item, result=result))
    filled = sum(row["result"].get("lots", 0) for row in lines)
    planned = sum(row["lots"] for row in lines)
    waiting = any(row["result"]["status"] == "pending" for row in lines)
    status = "pending" if waiting else "filled" if filled == planned else "partial" if filled else "skipped"
    spent = sum((Decimal(row["total"]) for row in results if row.get("lots")), Decimal(0))
    return dict(**{k: v for k, v in run.plan.items() if k != "items"}, id=run.id, items=lines,
                started_at=aware(run.started_at), expires_at=aware(run.expires_at), status=status,
                filled=filled, planned=planned, spent=spent, remaining=Decimal(run.plan["budget"]) - spent)


def simulation_router(market):
    router = APIRouter(prefix="/api/portfolio")

    def handle(request, command=None):
        require_auth(market.engine, request, market.settings.portfolio_access, write=command is not None)
        with Session(market.engine) as session, session.begin():
            account = current_profile(session, market.settings, lock=command is not None)
            if not account or (command and command.account_revision != account.revision):
                return {"error": "account_changed", "execution_ready": False}
            error = start(session, market, account, command) if command else None
            if error:
                return {"error": error, "execution_ready": False}
            runs = session.scalars(select(Simulation).where(Simulation.account_tag == account.account_tag,
                                                            Simulation.portfolio_id.is_(None))
                                   .order_by(Simulation.started_at.desc(), Simulation.id.desc()).limit(20))
            at = now()
            data = dict(account_revision=account.revision, runs=[view(row, at) for row in runs],
                        execution_ready=False)
        return JSONResponse(encode(data))

    @router.get("/simulations")
    def journal(request: Request):
        return handle(request)

    @router.post("/simulations")
    def simulate(request: Request, command: StartSimulation):
        return handle(request, command)

    return router
