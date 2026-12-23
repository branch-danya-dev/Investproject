"""Conditional MOEX payments, separate from broker credits and purchase cost."""
from collections import Counter
from datetime import date, timedelta, timezone
from decimal import Decimal, localcontext

from sqlalchemy import select

from app.market.models import ScheduleEvent, Snapshot, SyncState
from app.market.sync import aware, fresh, state_key

MOSCOW = timezone(timedelta(hours=3))
RUB = ("RUB", "SUR")


def day(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def schedule(session, settings, identity, units, cutoff, at):
    """Only dated, future rows. No assumption about ownership or actual credit."""
    secid, board = identity
    result = dict(secid=secid, board=board, units=units, after=cutoff.isoformat(), source="MOEX_ISS_PUBLIC",
                  as_of=None, events=[], warnings=[], coupon_total=None, principal_total=None)
    issues = result["warnings"]
    spec = session.get(SyncState, state_key("spec", *identity))
    state = session.get(SyncState, state_key("schedule", *identity))
    snap = session.get(Snapshot, identity)
    if (not snap or not fresh(spec, settings.spec_ttl_seconds, at) or spec.result != "success"
            or aware(spec.last_success) > at or not fresh(state, settings.schedule_ttl_seconds, at)
            or state.result not in ("success", "incomplete") or aware(state.last_success) > at):
        issues.append("refresh_required")
        return result
    if board not in ("TQOB", "TQCB") or snap.face_currency not in RUB or snap.settlement_currency not in RUB:
        issues.append("unsupported_currency")
        return result
    result["as_of"] = aware(state.last_success).isoformat()
    # An empty offers block alone must not disable coupons and principal.
    enabled = set()
    for block, kinds in (("coupons", ["coupon"]), ("amortizations", ["amortization", "redemption"])):
        stamp = session.get(SyncState, state_key(block, *identity))
        if state.result == "success" or (stamp and stamp.result == "success" and stamp.last_success and
                                          aware(stamp.last_success) >= aware(state.last_success)):
            enabled.update(kinds)
        else:
            issues.append("missing_" + block)
    rows = list(session.scalars(select(ScheduleEvent).where(
        ScheduleEvent.secid == secid, ScheduleEvent.board == board,
        ScheduleEvent.kind.in_(enabled),
    ).order_by(ScheduleEvent.event_date, ScheduleEvent.kind, ScheduleEvent.event_key)))
    # More than one principal entry for a date can represent the same repayment.
    def category(row):
        return "coupon" if row.kind == "coupon" else "principal"

    counts = Counter((row.event_date, category(row)) for row in rows)
    partial = set()
    totals = {}
    with localcontext() as ctx:
        ctx.prec = 100
        for row in rows:
            kind = category(row)
            payment = day(row.event_date)
            if not payment:
                issues.append("missing_date")
                partial.add(kind)
                continue
            if payment <= cutoff:
                continue
            record = day(row.raw.get("RECORDDATE"))
            if record and record < cutoff:
                issues.append("past_record")
                continue
            if counts[row.event_date, kind] > 1:
                partial.add(kind)
                issues.append("ambiguous")
                continue
            reason = None
            if row.currency not in RUB:
                reason = "unknown_currency"
            elif row.amount is None or row.amount < 0:
                reason = "unknown_amount"
            elif (row.raw.get("RECORDDATE") and not record) or (record and record > payment):
                reason = "invalid_record"
            if reason:
                partial.add(kind)
                issues.append(reason)
            amount = None if reason else row.amount * units
            if amount is not None:
                totals[kind] = totals.get(kind, Decimal(0)) + amount
            result["events"].append(dict(date=row.event_date, kind=row.kind,
                period_start=row.raw.get("STARTDATE") if row.kind == "coupon" else None,
                record_date=record.isoformat() if record else None, reason=reason,
                per_unit=None if reason else row.amount, amount=amount))
    for kind, total in totals.items():
        if kind not in partial:
            result[kind + "_total"] = total
    result["warnings"] = sorted(set(issues))
    return result
