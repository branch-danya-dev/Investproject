"""Private portfolio projections. Amounts remain in their original currency."""
from contextlib import nullcontext
from decimal import Decimal
from datetime import datetime, timedelta

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.bonds.events import portfolio_calendar
from app.market.models import Instrument, Snapshot, SyncState
from app.market.sync import fresh, state_key, now, aware
from app.portfolio.models import Position, Cash, Trade, Operation, Dataset, Control, ConfirmedCost
from app.portfolio.cost import history_fingerprint
from app.portfolio.fees import current_profile, profile_view
from app.portfolio.offer_calendar import calendar_view
from app.portfolio.payments import account_payments
from app.portfolio.performance import confirmed_flow, performance, rounded


def currency(value):
    return "RUB" if value == "SUR" else value


def fields(row, names):
    return {name: getattr(row, name) for name in names.split()}


def empty_limit(row):
    """Only confirmed zeros may disappear from the account view. None stays unknown."""
    if isinstance(row, Cash):
        return row.amount == row.locked == 0
    return (row.quantity == row.locked_buy == row.locked_sell ==
            row.locked_buy_value == row.locked_sell_value == 0)


def position_view(s, row, settings):
    data = fields(row, "ticker board exchange settlement instrument_type quantity locked_buy locked_sell "
                       "locked_buy_value locked_sell_value")
    data.update(name=None, isin=None, currency=None, is_bond=row.instrument_type.upper() in ("BOND", "BONDS", "EURO_BONDS"),
                clean_value=None, accrued=None, nominal=None, yield_pct=None, issuer=None, issuer_id=None,
                acquisition_price=None, cost_source=None, profit=None, share=None, quote_fresh=False, quote_time=None)
    instrument = s.get(Instrument, (row.ticker, row.board))
    snap = s.get(Snapshot, (row.ticker, row.board)) if instrument else None
    if not instrument:
        return data
    data.update(name=instrument.name, isin=instrument.isin, is_bond=True)
    if row.board == "TQOB":
        data.update(issuer="ОФЗ", issuer_id="OFZ")
    elif instrument.issuer_inn:
        data.update(issuer=instrument.issuer_name or instrument.issuer_inn, issuer_id=instrument.issuer_inn)
    if not snap:
        return data
    quote = s.get(SyncState, state_key("quote", row.ticker, row.board))
    spec = s.get(SyncState, state_key("spec", row.ticker, row.board))
    data["quote_time"] = snap.source_time
    try:
        source_time = aware(datetime.fromisoformat(snap.source_time)) if snap.source_time else None
    except ValueError:
        source_time = None
    data["quote_fresh"] = bool(quote and quote.result == "success" and source_time and
                               timedelta(0) <= now() - source_time <= timedelta(hours=24) and
                               fresh(quote, settings.quote_ttl_seconds))
    # BCS and MOEX must refer to the same board and currency. Never convert FX implicitly.
    face, settle = currency(snap.face_currency), currency(snap.settlement_currency)
    if not face or face != settle or not spec or spec.result != "success" or not fresh(spec, settings.spec_ttl_seconds):
        return data
    data["currency"] = face
    data["nominal"] = snap.nominal
    if data["quote_fresh"]:
        data["yield_pct"] = snap.exchange_yield_pct
    if row.quantity is not None and snap.accrued_interest is not None:
        data["accrued"] = row.quantity * snap.accrued_interest
    if (row.quantity is not None and snap.nominal_on_settlement is not None and
            snap.last_price_pct is not None and quote and quote.result == "success"):
        data["clean_value"] = row.quantity * snap.nominal_on_settlement * snap.last_price_pct / Decimal(100)
    cost = s.get(ConfirmedCost, row.key)
    control = s.get(Control, 1)
    history_ok = control and control.state == "idle" and all((state := s.get(Dataset, key)) and state.result == "success"
                     for key in ("positions", "trades", "operations"))
    if (cost and history_ok and row.quantity and row.quantity > 0 and cost.quantity == row.quantity
            and currency(cost.currency) == face and cost.history_fingerprint == history_fingerprint(s, row.ticker)):
        data["acquisition_price"] = cost.clean_cost / row.quantity
        data["cost_source"] = "statement"
        if data["clean_value"] is not None and data["quote_fresh"]:
            data["profit"] = data["clean_value"] - cost.clean_cost
    return data


def market_signal(s, settings, at):
    """Report one observed issue, never extrapolate a trading calendar from the wall clock."""
    rows = s.execute(select(Snapshot, SyncState).join(
        SyncState, SyncState.key == "quote:" + Snapshot.secid + ":" + Snapshot.board
    ).where(SyncState.result == "success", Snapshot.trading_status.in_(("T", "N")),
            SyncState.last_success >= at - timedelta(seconds=min(300, settings.quote_ttl_seconds)),
            SyncState.last_success <= at).order_by(SyncState.last_success.desc()).limit(30))
    for snap, state in rows:
        try:
            stamp = aware(datetime.fromisoformat(snap.source_time))
        except (ValueError, TypeError):
            continue
        if timedelta(0) <= at - stamp < timedelta(minutes=5):
            return dict(ticker=snap.secid, board=snap.board, active=snap.trading_status == "T",
                        until=min(stamp + timedelta(minutes=5),
                                  aware(state.last_success) + timedelta(seconds=settings.quote_ttl_seconds)))
    return None


def portfolio_view(engine, settings, *, session=None):
    with (nullcontext(session) if session is not None else Session(engine)) as s:
        # A worker must mark the control row running before writing any datasets.
        control = s.get(Control, 1, with_for_update={"read": True})
        positions = [position_view(s, row, settings)
                     for row in s.scalars(select(Position).order_by(Position.ticker)) if not empty_limit(row)]
        cash_limits = list(s.scalars(select(Cash).order_by(Cash.currency, Cash.exchange, Cash.settlement)))
        # A sole confirmed zero balance is meaningful, e.g. after a full withdrawal.
        active_cash = [row for row in cash_limits if not empty_limit(row)]
        balances = [fields(row, "currency exchange settlement amount locked")
                    for row in active_cash or cash_limits]
        datasets = {row.key: fields(row, "last_attempt last_success coverage_start coverage_end result complete error")
                    for row in s.scalars(select(Dataset))}
        # A total is meaningful only for a single currency, exchange and settlement context.
        contexts = {(currency(r["currency"]), r["exchange"], r["settlement"]) for r in balances}
        contexts.update((r["currency"], r["exchange"], r["settlement"]) for r in positions)
        valid = (control and control.state == "idle" and len(contexts) == 1 and bool(balances) and
                 all(datasets.get(k, {}).get("result") == "success" for k in ("positions", "cash", "other_assets")) and
                 all(r["amount"] is not None for r in balances) and
                 all(r["clean_value"] is not None and r["accrued"] is not None and r["quote_fresh"] for r in positions))
        total = cash_total = bonds_total = profit = None
        total_currency = cash_currency = bonds_currency = None
        cash_contexts = {(currency(r["currency"]), r["exchange"], r["settlement"]) for r in balances}
        if (len(cash_contexts) == 1 and datasets.get("cash", {}).get("result") == "success"
                and all(r["amount"] is not None for r in balances)):
            cash_currency = next(iter(cash_contexts))[0]
            cash_total = sum((r["amount"] for r in balances), Decimal(0))
        bonds = [r for r in positions if r["is_bond"]]
        bond_contexts = {(r["currency"], r["exchange"], r["settlement"]) for r in bonds}
        known_types = all(r["is_bond"] or r["instrument_type"] in ("STOCK", "FOREIGN_STOCK", "CURRENCY")
                          for r in positions)
        if (datasets.get("positions", {}).get("result") == "success" and known_types and len(bond_contexts) == 1
                and all(r["clean_value"] is not None and r["accrued"] is not None and r["quote_fresh"] for r in bonds)):
            bonds_currency = next(iter(bond_contexts))[0]
            bonds_total = sum((r["clean_value"] + r["accrued"] for r in bonds), Decimal(0))
        if valid:
            total_currency = next(iter(contexts))[0]
            if not positions:
                # The complete account snapshot contains cash alone.
                bonds_total, bonds_currency = Decimal(0), total_currency
            total = cash_total + sum((r["clean_value"] + r["accrued"] for r in positions), Decimal(0))
            if total > 0:
                for r in positions:
                    r["share"] = (r["clean_value"] + r["accrued"]) / total * Decimal(100)
        actual = performance(s, settings, current_profile(s, settings), control, datasets,
                             positions, balances, total, now())
        books = {(b["ticker"], b["board"]): b for b in actual["bonds"]}
        for r in bonds:
            book = books.get((r["ticker"], r["board"]))
            if (r["cost_source"] or not book or book["reason"] or r["currency"] != "RUB"
                    or not r["quantity"] or r["quantity"] != book["quantity"]):
                continue
            r["cost_source"] = "fifo"
            r["acquisition_price"] = rounded(book["cost"] / r["quantity"])
            if r["clean_value"] is not None and r["quote_fresh"]:
                r["profit"] = r["clean_value"] - book["cost"]
        if valid and positions and all(r["profit"] is not None for r in positions):
            profit = sum((r["profit"] for r in positions), Decimal(0))
        at = now()
        payments, coupons = account_payments(s, settings, positions, datasets, control, at)
        events = portfolio_calendar(s, settings, positions, datasets, control, at)
        bcs_calendar = calendar_view(s, at, events)
        lag = timedelta(seconds=max(60, settings.portfolio_sync_seconds) + 60)
        stamps = [aware(datasets.get(k, {}).get("last_success")) for k in ("cash", "positions", "other_assets")]
        current_until = None
        if (control and control.state == "idle" and all(t and t <= at for t in stamps)
                and all(datasets[k]["result"] == "success" and datasets[k]["complete"]
                        for k in ("cash", "positions", "other_assets"))):
            current_until = min(stamps) + lag
        free = locked = None
        if (cash_total is not None and len(balances) == 1 and balances[0]["locked"] is not None
                and 0 <= balances[0]["locked"] <= cash_total):
            locked = balances[0]["locked"]
            free = cash_total - locked
        return dict(positions=positions, cash=balances, datasets=datasets, fee_profile=profile_view(s, settings),
                    free=free, locked=locked, current_until=current_until, market=market_signal(s, settings, at),
                    sync_state=control.state if control else "unknown",
                    last_sync=control.finished_at if control else None,
                    total=total, cash_total=cash_total, bonds_total=bonds_total, currency=total_currency,
                    cash_currency=cash_currency, bonds_currency=bonds_currency,
                    coupons=coupons, payments=payments, profit=profit, performance=actual,
                    corporate_events=events, bcs_calendar=bcs_calendar)


def history_view(engine, kind, offset, limit):
    model, names = ((Trade, "ticker board side date quantity price price_currency settlement_currency accrued volume")
                    if kind == "trades" else (Operation, "kind status date currency amount ticker"))
    with Session(engine) as s:
        count = s.scalar(select(func.count()).select_from(model))
        rows = s.scalars(select(model).order_by(model.date.desc(), model.key).offset(offset).limit(limit))
        items = []
        for row in rows:
            data = fields(row, names)
            if model is Operation:
                data["confirmed_flow"] = confirmed_flow(row)
            items.append(data)
        return {"items": items, "count": count}
