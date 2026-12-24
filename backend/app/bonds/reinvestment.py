"""One budget across all selected issues. Only final live books enter the proposed orders."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, localcontext

from app.bonds.allocation import candidates, ceilings, select_lots
from app.bonds.books import BOOK_BATCH
from app.bonds.full_scan import screen_all
from app.bonds.math import ZERO, estimate
from app.bonds.payments import MOSCOW, schedule
from app.bonds.returns import maturity_return
from app.bonds.selection import run_comparison
from app.market.sync import now
from app.portfolio.projection import project


def allocate(session, settings, matches, pricing, rule, budget, purchase_limit, fee, gaps):
    """Repeat the settlement, fees and shared exposure checks at the actual line volume."""
    issuers, groups = defaultdict(Decimal), defaultdict(Decimal)
    available = budget
    orders, receipts = [], []
    selected, skipped = select_lots(candidates(matches, pricing), rule.goal, budget, purchase_limit, fee, gaps)
    for match, lots in selected:
        symbol = match["secid"]
        inputs, _ = pricing[symbol]
        detail = match.get("corporate")
        ceiling, reason = ceilings(match, available, purchase_limit, issuers, groups, ZERO)
        best = match["best"]
        quantity = estimate(inputs.terms, lots=lots, asks=[best], fee_pct=fee, budget=None)["selected"]
        if not quantity or quantity["total"] > ceiling or best.percent != match["ask_pct"]:
            skipped.append(dict(secid=symbol, name=match["name"], reason=reason))
            continue
        # Re-check the multi-lot cash flows with the same settlement and one rounding per level.
        payments = schedule(session, settings, (symbol, match["board"]), quantity["units"],
                            inputs.settlement, inputs.at)
        result = maturity_return(quantity, payments, inputs.settlement, inputs.terms.face,
                                 inputs.snapshot.maturity_date, inputs.snapshot.next_coupon)
        if result["annual_pct"] is None or result["annual_pct"] < Decimal(rule.min_annual_pct):
            skipped.append(dict(secid=symbol, name=match["name"], reason=result.get("reason") or "below_minimum"))
            continue
        amount = quantity["total"]
        receipts.extend(dict(date=e["date"], kind=e["kind"], amount=e["amount"], secid=symbol,
                             added=True) for e in payments["events"])
        available -= amount
        impacts = []
        if detail:
            inn = detail["inn"]
            issuers[inn] += amount
            impacts.append(dict(name=detail["issuer"], before=detail["exposure"],
                                after=detail["exposure"] + issuers[inn], cap=detail["cap"]))
            for group in detail["groups"]:
                groups[group["name"]] += amount
                impacts.append(dict(name=group["name"], before=group["exposure"],
                                    after=group["exposure"] + groups[group["name"]], cap=group["cap"]))
        orders.append(dict(secid=symbol, name=match["name"], isin=match["isin"], board=match["board"],
                           book_at=match["book_at"], ask_pct=best.percent, lots=quantity["lots"],
                           units=quantity["units"], accrued=quantity["accrued"], fee=quantity["fee"],
                           total=amount, annual_pct=result["annual_pct"], maturity=match["maturity"],
                           settlement=inputs.settlement.isoformat(), impacts=impacts,
                           offered_lots=best.lots, corporate=detail))
    return dict(items=orders, skipped=skipped, remaining=available, total=budget - available), receipts


def propose(session, market, rule, strategy, summary, revision, page=0, restart=False):
    with localcontext() as ctx:
        ctx.prec = 100
        return _propose(session, market, rule, strategy, summary, revision, page, restart)


def _propose(session, market, rule, strategy, summary, revision, page, restart):
    ceiling = min(summary["available"], Decimal(rule.budget))
    limit = Decimal(strategy.purchase_limit)
    target = Decimal(getattr(strategy, "monthly_target", "0"))
    full = getattr(strategy, "search_mode", "group") == "all"
    if full and page:
        return dict(reason="invalid_page")
    at = now()
    gaps = {}
    if target:
        current = project(session, market.settings, summary["cash"], [], [], at, target)
        goal = current["coupon_goal"]
        if not goal["complete"]:
            return dict(reason="coupon_data", comparison=current)
        gaps = {m["month"]: m["gap"] for m in goal["months"] if m["gap"] > 0}
    if ceiling <= ZERO:
        return dict(reason="no_budget", comparison=current) if target else dict(reason="no_budget")
    pricing = {}
    scenario = rule.model_copy(update={"budget": format(ceiling, "f")})
    if full:
        data = screen_all(session, market, scenario, revision, limit, gaps, pricing, restart)
    else:
        data = run_comparison(session, market, [scenario], page, revision, pricing=pricing, size=BOOK_BATCH)
    if "pending" in data:
        return data
    if "error" in data:
        return dict(reason=data["error"])
    outcome = data["scenarios"][0]
    plan, receipts = allocate(session, market.settings, outcome["matches"], pricing, scenario,
                              ceiling, limit, outcome["fee_pct"], gaps)
    comparison = project(session, market.settings, summary["cash"], plan["items"], receipts,
                         datetime.fromisoformat(data["as_of"]), target)
    finished = now()
    if (finished.astimezone(MOSCOW).date() != at.astimezone(MOSCOW).date() or
            data["expires_at"] and datetime.fromisoformat(data["expires_at"]) <= finished):
        return dict(reason="expired")
    if target and any(a["before"] != b["before"]
                      for a, b in zip(comparison["coupon_goal"]["months"], goal["months"])):
        return dict(reason="coupon_data")
    plan["skipped"].extend({k: rejected[k] for k in ("secid", "name", "reason")}
                           for rejected in outcome["rejected"])
    return dict(**plan, as_of=data["as_of"], expires_at=data["expires_at"], budget=ceiling, fee_pct=outcome["fee_pct"],
                page=page, offset=data["offset"], page_size=BOOK_BATCH, comparison=comparison,
                scan=data.get("scan"), count=data["count"], universe=data["available"], goal=rule.goal,
                outside=summary["available"] - ceiling)
