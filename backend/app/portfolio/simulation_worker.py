"""One independent read of the BCS book for each proposed line. Never submit an order."""
from datetime import datetime
from decimal import Decimal, DecimalException

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bonds.api import Scenario, prepare_pricing
from app.bonds.books import ask_levels, read_book, recent
from app.bonds.math import EstimateError, Terms, estimate
from app.integrations.bcs.client import BrokerError
from app.market.models import AskSnapshot
from app.market.sync import aware, now
from app.portfolio.fees import current_profile
from app.portfolio.models import Simulation
from app.portfolio.simulation import encode


def match_line(item, terms, asks, fee):
    """Sweep visible offers through the limit only. Preserve the M9 ceiling for this line."""
    limit = Decimal(item["ask_pct"])
    allowed = [ask for ask in asks if ask.percent <= limit]
    if not allowed:
        raise EstimateError("above_limit")
    requested = item["lots"]
    visible = sum(ask.lots for ask in allowed)
    cap = Decimal(item["total"])
    quote = estimate(terms, lots=requested, asks=allowed, fee_pct=fee, budget=cap)
    lots = min(requested, quote["maximum"]["lots"])
    if not lots:
        raise EstimateError("line_budget")
    fill = quote["selected"] if lots == requested else quote["maximum"]
    reason = None if lots == requested else "insufficient_depth" if lots == visible else "line_budget"
    return dict(status="filled" if not reason else "partial", reason=reason, lots=lots, visible=visible,
                fee=fill["fee"], accrued=fill["accrued"], total=fill["total"], levels=fill["levels"])


def observe(session, settings, broker, item, fee, deadline):
    key = item["secid"], item["board"]
    # Transient only. A simulation must not consume or overwrite another consumer's cached quote.
    book = AskSnapshot(secid=key[0], board=key[1])
    observation = {}
    try:
        read_book(broker, book)
        observation["book_at"] = book.source_time.isoformat()
        if book.source_time < datetime.fromisoformat(item["book_at"]):
            raise EstimateError("stale_book")
        inputs = prepare_pricing(session, settings, key, Scenario(source="bcs", lots=1), observed_book=book)
        expected = Terms(Decimal(item["face"]), Decimal(item["accrued"]), 1, Decimal(item["tick"]))
        if (inputs.terms != expected or inputs.instrument.isin != item["isin"] or
                inputs.settlement.isoformat() != item["settlement"]):
            raise EstimateError("terms_changed")
        asks = ask_levels(book)
        observation["ask_pct"] = min(ask.percent for ask in asks)
        result = match_line(item, inputs.terms, asks, fee)
        if not recent(book.source_time, now()):
            raise EstimateError("stale_book")
    except BrokerError:
        result = dict(status="skipped", reason="book_unavailable", lots=0)
    except EstimateError as exc:
        result = dict(status="skipped", reason=str(exc), lots=0)
    except (DecimalException, TypeError, KeyError, ValueError, OverflowError):
        result = dict(status="skipped", reason="invalid_book", lots=0)
    checked = now()
    if checked >= deadline:
        result = dict(status="skipped", reason="expired", lots=0)
    return encode(dict(**observation, **result, checked_at=checked))


def process_simulation(engine, settings, broker):
    """One line per slot in the shared paced book reader. A committed result is never replayed."""
    with Session(engine) as session, session.begin():
        run = session.scalar(select(Simulation).where(Simulation.pending.is_(True))
                             .order_by(Simulation.started_at, Simulation.id).limit(1)
                             .with_for_update(skip_locked=True))
        if not run:
            return None
        deadline = aware(run.expires_at)
        account = current_profile(session, settings)
        items = run.plan["items"]
        if deadline <= now() or not account or (account.account_tag, account.revision) != (
                run.account_tag, run.account_revision):
            reason = "expired" if deadline <= now() else "account_changed"
            run.results = run.results + [dict(status="skipped", reason=reason, lots=0)
                                         for _ in items[len(run.results):]]
            run.pending = False
            return True
        result = observe(session, settings, broker, items[len(run.results)], Decimal(run.plan["fee_pct"]), deadline)
        run.results = [*run.results, result]
        run.pending = len(run.results) < len(items)
        return result.get("reason") != "book_unavailable"
