"""Deterministic whole-lot allocation, with optional monthly coupon shortfalls."""
from collections import defaultdict
from decimal import Decimal, ROUND_DOWN

from app.bonds.books import BOOK_BATCH, ask_levels
from app.bonds.math import CENT, ZERO, estimate
from app.bonds.selection import rank


def candidates(matches, pricing):
    """Keep immutable pricing terms and summary data only. Never keep a session or an ORM book."""
    rows = []
    for row in matches:
        inputs, schedule = pricing[row["secid"]]
        coupons = defaultdict(Decimal)
        for event in schedule["events"]:
            if event["kind"] == "coupon":
                coupons[event["date"][:7]] += event["amount"]
        rows.append(dict(row, coupons=dict(coupons), terms=inputs.terms,
                         best=min(ask_levels(inputs.book), key=lambda ask: ask.percent)))
    return rows


def ceilings(row, left, limit, issuers, groups, spent):
    choices = [(left, "plan_budget"), (limit - spent, "purchase_limit")]
    detail = row.get("corporate")
    if detail:
        choices.append((detail["cap"] - detail["exposure"] - issuers[detail["inn"]], "issuer_limit"))
        for g in detail["groups"]:
            choices.append((g["cap"] - g["exposure"] - groups[g["name"]], "group_limit"))
    return min(choices, key=lambda x: x[0])


def select_lots(rows, goal, budget, limit, fee, gaps):
    """Greedy marginal coverage per RUB. Batch only until the next coupon saturation point.

    A lot is always repriced as part of the complete line. Adding separately rounded
    lot prices would overstate fees and distort the shared issuer and cash caps.
    """
    ranked = rank(rows, goal)
    remaining = dict(gaps)
    lots, values, names = {}, {}, {}
    issuers, groups = defaultdict(Decimal), defaultdict(Decimal)
    left = budget
    excluded = {}

    def quote(row, count, ceiling=None):
        return estimate(row["terms"], lots=count, asks=[row["best"]], fee_pct=fee, budget=ceiling)

    while left > 0:
        winner, best_score = None, None
        for row in ranked:
            key = row["secid"]
            if key in excluded:
                continue
            if row["isin"] in names and names[row["isin"]] != key:
                excluded[key] = "duplicate_issue"
                continue
            if key not in lots and len(lots) >= BOOK_BATCH:
                continue
            count, spent = lots.get(key, 0), values.get(key, ZERO)
            if count == row["best"].lots:
                excluded[key] = "insufficient_depth"
                continue
            ceiling, reason = ceilings(row, left, limit, issuers, groups, spent)
            change = (quote(row, count + 1)["selected"]["total"] - spent) if count else row["total"]
            if change > ceiling:
                excluded[key] = reason
                continue
            benefit = sum((min(gap, row["coupons"].get(month, ZERO)) for month, gap in remaining.items()), ZERO)
            score = benefit / change if change else benefit
            if winner is None or score > best_score:
                winner, best_score, room = row, score, ceiling
            if not remaining:
                break  # M8 priority order once the target is satisfied.
        if winner is None:
            break

        key = winner["secid"]
        count, spent = lots.get(key, 0), values.get(key, ZERO)
        maximum = quote(winner, 1, (spent + room).quantize(CENT, rounding=ROUND_DOWN))["maximum"]["lots"]
        add = maximum - count
        if best_score:
            for month, gap in remaining.items():
                payment = winner["coupons"].get(month)
                if payment:
                    add = min(add, max(1, int(gap // payment)))
        if add <= 0:
            excluded[key] = "invalid_book"
            continue
        amount = quote(winner, count + add)["selected"]["total"]
        debit = amount - spent
        if not ZERO <= debit <= room:
            raise ValueError("invalid_allocation")
        left -= debit
        lots[key], values[key], names[winner["isin"]] = count + add, amount, key
        detail = winner.get("corporate")
        if detail:
            issuers[detail["inn"]] += debit
            for group in detail["groups"]:
                groups[group["name"]] += debit
        for month in list(remaining):
            remaining[month] -= winner["coupons"].get(month, ZERO) * add
            if remaining[month] <= 0:
                del remaining[month]

    by_symbol = {r["secid"]: r for r in ranked}
    selected = [(by_symbol[k], n) for k, n in lots.items()]
    skipped = [dict(secid=r["secid"], name=r["name"], reason=excluded.get(r["secid"], "plan_budget"))
               for r in ranked if r["secid"] not in lots]
    return selected, skipped
