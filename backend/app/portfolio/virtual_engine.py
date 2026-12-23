"""Automated M10 cycles. Only a paper job can be created by this scheduler."""
from datetime import datetime, timedelta, time
from decimal import Decimal, localcontext
from threading import Thread

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.full_scan import screen_all
from app.bonds.payments import MOSCOW
from app.bonds.reinvestment import allocate
from app.bonds.selection_rules import Conditions
from app.logging_config import get_logger
from app.market.sync import aware, now
from app.portfolio.fees import current_profile
from app.portfolio.models import VirtualPortfolio, Simulation
from app.portfolio.simulation import encode, freeze_items
from app.portfolio.sync import digest
from app.portfolio.virtual_ledger import ledger, coupon_gaps, mark, exposures


def history(session, portfolio):
    return session.scalars(select(Simulation).where(
        Simulation.account_tag == portfolio.account_tag, Simulation.portfolio_id == portfolio.id
    ).order_by(Simulation.started_at, Simulation.id)).all()


def freeze_schedule(items, pricing):
    for item in items:
        inputs, schedule = pricing[item["secid"]]
        item["issuer_inn"] = inputs.instrument.issuer_inn
        # The M6 yield check already required a complete schedule for one unit.
        item["events"] = [{k: e[k] for k in ("kind", "date", "per_unit")} for e in schedule["events"]]
        if (schedule["warnings"] or inputs.terms.lot_size != 1
                or item["face"] != inputs.terms.face or item["accrued"] != inputs.terms.accrued
                or item["tick"] != inputs.terms.tick or not item["events"]
                or any(e["per_unit"] is None or e["date"] <= item["settlement"] for e in item["events"])):
            raise ValueError("invalid_virtual_schedule")


def advance(session, market, portfolio, account, at):
    local = at.astimezone(MOSCOW)
    today = local.date()
    tomorrow = datetime.combine(today + timedelta(days=1), time.min, tzinfo=MOSCOW)
    config = portfolio.config
    runs = history(session, portfolio)

    def wait(reason, seconds=None, **extra):
        portfolio.status = encode(dict(reason=reason, at=at, **extra))
        retry = at + timedelta(seconds=seconds) if seconds else tomorrow
        portfolio.next_check = min(retry, tomorrow)
        return reason

    # A portfolio commits at most one paper job per Moscow day, including partial fills.
    if runs and aware(runs[-1].started_at).astimezone(MOSCOW).date() >= today:
        return wait("daily_done")
    state = ledger(config, runs, at)
    if state["pending"]:
        return wait("pending_fill", 5)
    rule = Conditions(**config["criteria"])
    if not rule.valid_on(today):
        return wait("horizon_passed")
    available = min(state["available"], Decimal(rule.budget))
    if available <= 0:
        return wait("no_cash")
    if rule.corporate:
        mark(session, market.settings, state, at, {})
        for pos in state["positions"]:
            if pos["value"] is None and market.settings.market_auto_sync:
                market.request_card(pos["secid"], pos["board"])
    limits = exposures(state)
    if limits is None:
        return wait("valuation_missing", 30)

    rule = rule.model_copy(update={"budget": format(available, "f")})
    limit = Decimal(config["limit"])
    gaps = coupon_gaps(state, Decimal(config["target"]), at)
    pricing = {}
    data = screen_all(session, market, rule, account.revision, limit, gaps, pricing,
                      portfolio.status.get("reason") != "searching", portfolio_id=portfolio.id,
                      virtual_exposures=limits)
    if "pending" in data:
        scan = data.get("scan", {})
        return wait("searching", 2, checked=scan.get("checked"), universe=scan.get("universe"),
                    stage=data["pending"])
    if "error" in data:
        return wait(data["error"], 900)
    scenario = data["scenarios"][0]
    fee = scenario["fee_pct"]
    plan, _ = allocate(session, market.settings, scenario["matches"], pricing, rule,
                       available, limit, fee, gaps)
    if not plan["items"]:
        rejected = scenario["rejected"] + plan["skipped"]
        return wait("no_match", 1800, checked=data["count"], reasons=sorted({r["reason"] for r in rejected}))
    items = freeze_items(session, plan)
    freeze_schedule(items, pricing)
    expires = min(datetime.fromisoformat(data["expires_at"]), tomorrow)
    started = now()
    if started >= expires:
        return wait("expired", 30)
    key = digest("virtual-cycle-v1", portfolio.id, today.isoformat())
    payload = encode(dict(rule=config["rule"], monthly_target=config["target"], budget=available,
                          total=plan["total"], fee_pct=fee, items=items, as_of=data["as_of"]))
    session.add(Simulation(id=key, account_tag=account.account_tag, account_revision=account.revision,
                           portfolio_id=portfolio.id, started_at=started, expires_at=expires, pending=True,
                           results=[], plan=payload))
    return wait("daily_done", checked=data["count"])


def tick(market):
    """Advance one due strategy per turn. Sync, API and competing schedulers share the account lock."""
    with Session(market.engine) as session, session.begin(), localcontext() as ctx:
        ctx.prec = 100
        at = now()
        due = select(VirtualPortfolio).where(VirtualPortfolio.enabled.is_(True),
                                             VirtualPortfolio.next_check <= at)
        if session.scalar(due.with_only_columns(VirtualPortfolio.id).limit(1)) is None:
            return False
        account = current_profile(session, market.settings, lock=True)
        if not account:
            return False
        row = session.scalar(due.where(VirtualPortfolio.account_tag == account.account_tag)
                             .order_by(VirtualPortfolio.next_check, VirtualPortfolio.ordinal)
                             .limit(1).with_for_update())
        if row is None:
            return False
        try:
            with session.begin_nested():
                advance(session, market, row, account, at)
        except (ValueError, ArithmeticError):
            row.status = dict(reason="invalid_data", at=at.isoformat())
            row.next_check = at + timedelta(minutes=15)
        return True


def start_scheduler(market):
    def loop():
        while not market.stop.is_set():
            try:
                worked = tick(market)
            except Exception as exc:
                get_logger().warning("virtual_cycle_failed", extra={"error_type": type(exc).__name__})
                worked = False
            market.stop.wait(1 if worked else 5)

    worker = Thread(target=loop, daemon=True, name="virtual-portfolios")
    worker.start()
    return worker
