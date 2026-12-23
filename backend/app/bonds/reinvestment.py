"""Build a single advisory allocation from one page of M8 prices within this transaction."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_DOWN

from app.bonds.books import BOOK_BATCH, ask_levels
from app.bonds.math import CENT, ZERO, estimate
from app.bonds.payments import schedule
from app.bonds.returns import maturity_return
from app.bonds.selection import run_comparison
from app.market.sync import now
from app.portfolio.projection import project


def allocate(session, settings, matches, pricing, rule, budget, purchase_limit, fee):
    """Fill in M8 priority order at the best offer. No hypothetical fills enter the portfolio."""
    issuers, groups = defaultdict(Decimal), defaultdict(Decimal)
    available = budget
    orders, skipped, receipts = [], [], []
    included = set()
    for match in matches:
        symbol = match["secid"]
        if match["isin"] in included:
            skipped.append(dict(secid=symbol, name=match["name"], reason="duplicate_issue"))
            continue
        inputs, _ = pricing[symbol]
        detail = match.get("corporate")
        ceilings = [(available, "plan_budget"), (purchase_limit, "purchase_limit")]
        if detail:
            inn = detail["inn"]
            ceilings.append((detail["cap"] - detail["exposure"] - issuers[inn], "issuer_limit"))
            for group in detail["groups"]:
                ceilings.append((group["cap"] - group["exposure"] - groups[group["name"]], "group_limit"))
        ceiling, reason = min(ceilings, key=lambda p: p[0])
        if ceiling < match["total"]:
            skipped.append(dict(secid=symbol, name=match["name"], reason=reason))
            continue
        best = min(ask_levels(inputs.book), key=lambda ask: ask.percent)
        ceiling = ceiling.quantize(CENT, rounding=ROUND_DOWN)
        quantity = estimate(inputs.terms, lots=1, asks=[best], fee_pct=fee, budget=ceiling)["maximum"]
        if not quantity["lots"] or quantity["total"] > ceiling or best.percent != match["ask_pct"]:
            skipped.append(dict(secid=symbol, name=match["name"], reason="invalid_book"))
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
        included.add(match["isin"])
        receipts.extend(dict(date=e["date"], kind=e["kind"], amount=e["amount"], secid=symbol,
                             added=True) for e in payments["events"])
        available -= amount
        impacts = []
        if detail:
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
                           settlement=inputs.settlement.isoformat(), impacts=impacts))
    return dict(items=orders, skipped=skipped, remaining=available, total=budget - available), receipts


def propose(session, market, rule, strategy, summary, revision, page=0):
    ceiling = min(summary["available"], Decimal(rule.budget))
    if ceiling <= ZERO:
        return dict(reason="no_budget")
    pricing = {}
    scenario = rule.model_copy(update={"budget": format(ceiling, "f")})
    data = run_comparison(session, market, [scenario], page, revision, pricing=pricing, size=BOOK_BATCH)
    if "pending" in data:
        return data
    if "error" in data:
        return dict(reason=data["error"])
    outcome = data["scenarios"][0]
    plan, receipts = allocate(session, market.settings, outcome["matches"], pricing, scenario,
                              ceiling, Decimal(strategy.purchase_limit), outcome["fee_pct"])
    comparison = project(session, market.settings, summary["cash"], plan["items"], receipts,
                         datetime.fromisoformat(data["as_of"]))
    if data["expires_at"] and datetime.fromisoformat(data["expires_at"]) <= now():
        return dict(reason="expired")
    plan["skipped"].extend({k: rejected[k] for k in ("secid", "name", "reason")}
                           for rejected in outcome["rejected"])
    return dict(**plan, as_of=data["as_of"], expires_at=data["expires_at"], budget=ceiling,
                page=page, offset=data["offset"], page_size=BOOK_BATCH, comparison=comparison,
                count=data["count"], universe=data["available"], goal=rule.goal,
                outside=summary["available"] - ceiling)
