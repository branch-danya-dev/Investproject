"""A disposable what-if view of one allocation. No writes or assumed broker credits."""
from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from sqlalchemy import select

from app.bonds.math import ZERO
from app.bonds.payments import MOSCOW, day, schedule
from app.market.models import Instrument, ScheduleEvent, Snapshot
from app.portfolio.models import Position
from app.portfolio.view import empty_limit, position_view

KINDS = ("coupon", "amortization", "redemption")


def total(values):
    value = ZERO
    for part in values:
        if part is None:
            return None
        value += part
    return value


def breakdown(rows):
    parts = {kind: total(row[kind] for row in rows) for kind in KINDS}
    return dict(**parts, total=total(parts.values()))


def payments_by_month(today, events, missing, *, full_year=False, years=1):
    """Twelve-month windows starting in Moscow's current month, including empty months."""
    by_month = defaultdict(list)
    first = today.year * 12 + today.month - 1
    last = first + 12 * max(years - 1, int(full_year))
    for event in sorted(events, key=lambda e: (e["date"], e["secid"], e["kind"])):
        stamp = day(event["date"])
        if stamp <= today:
            continue
        index = stamp.year * 12 + stamp.month - 1
        by_month[index].append(event)
        last = max(last, index)
    windows = []
    for start in range(first, last + 1, 12):
        months = []
        for index in range(start, start + 12):
            rows = by_month[index]
            def values(added):
                parts = {}
                for kind in KINDS:
                    parts[kind] = None if not added and kind in missing else total(
                        e["amount"] for e in rows if e["kind"] == kind and e["added"] == added)
                return dict(**parts, total=total(parts.values()))

            before, added = values(False), values(True)
            months.append(dict(month=f"{index // 12:04d}-{index % 12 + 1:02d}", events=rows,
                               before=before, added=added, after=breakdown([before, added])))
        windows.append(dict(months=months, **{side: breakdown([m[side] for m in months])
                                              for side in ("before", "after", "added")}))
    return windows


def held_events(session, settings, row, issue, today, at):
    """Check completeness separately for coupons and principal. A missing amount stays unknown."""
    identity = row.ticker, row.board
    snap = session.get(Snapshot, identity)
    if not issue or not snap or row.board not in ("TQOB", "TQCB"):
        return [], set(KINDS), {"unknown_issue"}
    maturity = day(snap.maturity_date)
    if not maturity or maturity <= today or (issue.registry_maturity and issue.registry_maturity != snap.maturity_date):
        return [], set(KINDS), {"maturity_conflict"}
    for record in session.scalars(select(ScheduleEvent).where(
            ScheduleEvent.secid == row.ticker, ScheduleEvent.board == row.board)):
        if record.raw.get("ISIN") not in (issue.isin, "", None):
            return [], set(KINDS), {"identity"}
    plan = schedule(session, settings, identity, row.quantity, today, at)
    warnings = set(plan["warnings"])
    if warnings - {"unknown_amount", "unknown_currency", "missing_coupons", "missing_amortizations"}:
        return [], set(KINDS), warnings
    missing = set()
    coupons, principal = [], []
    events = []
    for event in plan["events"]:
        stamp = day(event["date"])
        if stamp > maturity:
            return [], set(KINDS), {"invalid_dates"}
        if event["kind"] == "coupon":
            start = day(event["period_start"])
            if ((not coupons and snap.next_coupon and day(snap.next_coupon) != stamp)
                    or (event["period_start"] and (not start or start >= stamp or
                        (start != coupons[-1] if coupons else start > today)))):
                missing.add("coupon")
            coupons.append(stamp)
        else:
            if event["kind"] == "redemption" and stamp != maturity or not event["amount"]:
                missing.update(KINDS[1:])
            principal.append((stamp, event["amount"]))
        events.append(dict(date=event["date"], secid=row.ticker, kind=event["kind"],
                           amount=event["amount"], added=False))
    if not coupons or coupons[-1] != maturity or "coupon" in missing:
        missing.add("coupon")
        warnings.add("coupon_gap")
    # Holdings use today's outstanding face. New purchases use the face on settlement in M6.
    if (not principal or principal[-1][0] != maturity or not snap.nominal or snap.nominal <= 0
            or total(v for _, v in principal) != snap.nominal * row.quantity or "redemption" in missing):
        missing.update(KINDS[1:])
        warnings.add("invalid_principal")
    return [e for e in events if e["kind"] not in missing], missing, warnings


def weight(amount, portfolio):
    if amount is None or portfolio is None or portfolio <= 0:
        return None
    return (amount * 100 / portfolio).quantize(Decimal("0.00000001"))


def coupon_goal(windows, target):
    """Only coupon cash in the next 12 full calendar months. Surpluses never roll forward."""
    months = []
    for row in windows[0]["months"][1:] + windows[1]["months"][:1]:
        before, after = row["before"]["coupon"], row["after"]["coupon"]
        months.append(dict(month=row["month"], before=before, after=after,
                           added=row["added"]["coupon"],
                           prior_gap=None if before is None else max(ZERO, target - before),
                           gap=None if after is None else max(ZERO, target - after)))
    complete = all(m["gap"] is not None for m in months)
    return dict(target=target, months=months, complete=complete,
                covered_before=sum(m["prior_gap"] == 0 for m in months) if complete else None,
                covered_after=sum(m["gap"] == 0 for m in months) if complete else None,
                gap_before=total(m["prior_gap"] for m in months), gap_after=total(m["gap"] for m in months))


def project(session, settings, cash, items, receipts, at, target=ZERO):
    """Use one reconciled cash balance. Mark new holdings at gross cost including accrued, excluding fee."""
    with localcontext() as ctx:
        ctx.prec = 100
        return _project(session, settings, cash, items, receipts, at, target)


def _project(session, settings, cash, items, receipts, at, target):
    today = at.astimezone(MOSCOW).date()
    warnings, missing = [], set()
    events = list(receipts)
    positions = [p for p in session.scalars(select(Position).order_by(Position.ticker, Position.board))
                 if not empty_limit(p) and p.quantity != 0]
    held = [(p, position_view(session, p, settings)) for p in positions]
    identities = Counter(view["isin"] or row.ticker for row, view in held)
    issuers = {}
    other_assets = False
    values = []
    units = ZERO

    def add_issuer(issue, symbol, value, added):
        if issue and issue.board == "TQOB":
            key, label = "OFZ", "ОФЗ"
        elif issue and issue.issuer_inn:
            key, label = issue.issuer_inn, issue.issuer_name or issue.issuer_inn
        else:
            key, label = "issue:" + symbol, symbol + " · эмитент не подтверждён"
        row = issuers.setdefault(key, dict(name=label, before=ZERO, added=ZERO))
        side = "added" if added else "before"
        row[side] = total([row[side], value])

    for row, view in held:
        symbol = row.ticker
        if not view["is_bond"] and row.board not in ("TQCB", "TQOB"):
            other_assets = True
            warnings.append(dict(secid=symbol, reason="other_assets"))
            continue
        issue = session.get(Instrument, (symbol, row.board))
        value = None
        duplicate = identities[view["isin"] or symbol] > 1
        if (not duplicate and view["currency"] == "RUB" and view["quote_fresh"]
                and view["clean_value"] is not None and view["clean_value"] > 0
                and view["accrued"] is not None and view["accrued"] >= 0):
            value = view["clean_value"] + view["accrued"]
        else:
            warnings.append(dict(secid=symbol, reason="valuation"))
        values.append(value)
        units = total([units, None if duplicate else row.quantity])
        add_issuer(issue, symbol, value, False)
        if duplicate or not row.quantity or row.quantity < 0 or row.quantity != row.quantity.to_integral_value():
            missing.update(KINDS)
            warnings.append(dict(secid=symbol, reason="multiple_positions" if duplicate else "unknown_units"))
            continue
        rows, gaps, issues = held_events(session, settings, row, issue, today, at)
        events.extend(rows)
        missing.update(gaps)
        warnings.extend(dict(secid=symbol, reason=reason) for reason in sorted(issues))

    spending = total(i["total"] for i in items)
    fees = total(i["fee"] for i in items)
    for item in items:
        issue = session.get(Instrument, (item["secid"], item["board"]))
        add_issuer(issue, item["secid"], item["total"] - item["fee"], True)

    def state(balance, bonds, count, quantity):
        portfolio = None if other_assets else total([balance, bonds])
        return dict(cash=balance, bonds=bonds, total=portfolio, issues=count, units=quantity,
                    bond_share=weight(bonds, portfolio))

    before = state(cash, total(values), len(values), units)
    after = state(cash - spending, total([before["bonds"], spending - fees]), len(values) + len(items),
                  total([units, sum(item["units"] for item in items)]))
    for issuer in issuers.values():
        issuer["after"] = total([issuer["before"], issuer["added"]])
        issuer["before_pct"] = weight(issuer["before"], before["total"])
        issuer["after_pct"] = weight(issuer["after"], after["total"])
    windows = payments_by_month(today, events, missing, full_year=target > 0)
    return dict(before=before, after=after, issuers=list(issuers.values()), fees=fees,
                as_of=today.isoformat(), warnings=warnings, windows=windows,
                coupon_goal=coupon_goal(windows, target) if target > 0 else None)
