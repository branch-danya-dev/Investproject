"""Poll-driven, account-scoped screening. Preliminary quotes are never used for purchases."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from app.bonds.allocation import candidates, select_lots
from app.bonds.books import BOOK_BATCH
from app.bonds.payments import MOSCOW
from app.bonds.selection import rank, run_comparison
from app.market.sync import now
from app.portfolio.sync import digest


@dataclass
class Scan:
    started: datetime
    touched: datetime
    identities: list | None = None
    checked: int = 0
    passed: dict = field(default_factory=dict)
    rejected: list = field(default_factory=list)
    finished: datetime | None = None
    finalists: list = field(default_factory=list)
    replacements: dict = field(default_factory=dict)

    def window(self, eligible, rejected):
        # Freeze identities, not offsets: a new turnover order cannot duplicate or skip a row.
        if self.identities is None:
            self.identities = [(i.secid, i.isin, i.name) for i in eligible]
        block = self.finalists if self.finished else self.identities[self.checked:self.checked + BOOK_BATCH]
        lookup = {(i.secid, i.isin): i for i in eligible}
        group = []
        for symbol, isin, name in block:
            issue = lookup.get((symbol, isin))
            if issue is None:
                rejected.append(dict(secid=symbol, name=name, reason="universe_changed"))
            else:
                group.append(issue)
        return group

    def progress(self):
        return dict(started_at=self.started.isoformat(), universe=len(self.identities or ()),
                    checked=self.checked, passed=len(self.passed), final=self.finished is not None,
                    replacements=len(self.replacements))

    def shortlist(self, goal, budget, limit, fee, gaps):
        pool = [row for key, row in self.passed.items() if key not in self.replacements]
        chosen, _ = select_lots(pool, goal, budget, limit, fee, gaps)
        priority = [r for r, _ in chosen] + rank(pool, goal)
        seen = set()
        self.finalists = []
        for row in priority:
            if row["isin"] in seen or row["total"] > limit:
                continue
            seen.add(row["isin"])
            self.finalists.append((row["secid"], row["isin"], row["name"]))
            if len(self.finalists) == BOOK_BATCH:
                break


def _scan(cache, key, at, restart):
    # The caller locks the account before advancing a scan. Idle scans are disposable.
    for old, scan in list(cache.items()):
        if (at - scan.touched > timedelta(minutes=10) or at < scan.touched or
                (scan.finished and at - scan.finished >= timedelta(minutes=10))):
            del cache[old]
    if restart:
        cache.pop(key, None)
    if key not in cache:
        if len(cache) >= 4:
            del cache[min(cache, key=lambda k: cache[k].touched)]
        cache[key] = Scan(at, at)
    cache[key].touched = at
    return cache[key]


def screen_all(session, market, rule, revision, limit, gaps, pricing, restart, *,
               portfolio_id=None, virtual_exposures=None):
    at = now()
    key = digest(revision, portfolio_id, rule.model_dump(mode="json"), limit, gaps, at.astimezone(MOSCOW).date())
    cache = market.virtual_scans if portfolio_id else market.bond_scans
    scan = _scan(cache, key, at, restart)
    data = run_comparison(session, market, [rule], 0, revision, pricing=pricing,
                          size=BOOK_BATCH, window=scan.window, virtual_exposures=virtual_exposures)
    if "error" in data:
        if data["error"] == "expired":
            return dict(pending="books", waiting=1, count=1, scan=scan.progress())
        return data
    if "pending" in data:
        return dict(**data, scan=scan.progress())
    outcome = data["scenarios"][0]
    fee = outcome["fee_pct"]
    budget = Decimal(rule.budget)
    if not scan.finished:
        rows = candidates(outcome["matches"], pricing)
        scan.passed.update({r["secid"]: r for r in rows})
        scan.rejected.extend(dict(secid=r["secid"], name=r["name"], reason=r["reason"])
                             for r in outcome["rejected"])
        count = len(scan.identities)
        scan.checked = min(count, scan.checked + BOOK_BATCH)
        if scan.checked < count:
            return dict(pending="scan", count=count, waiting=count - scan.checked, scan=scan.progress())
        scan.finished = now()
        scan.shortlist(rule.goal, budget, limit, fee, gaps)
        # Re-read all finalists in one fresh transaction, including market and exposure checks.
        return dict(pending="final", count=len(scan.finalists), waiting=len(scan.finalists), scan=scan.progress())

    # M8 checks the whole budget. A changed ask can still exceed the smaller M9 line limit.
    for row in outcome["matches"]:
        if row["total"] > limit:
            outcome["rejected"].append(dict(secid=row["secid"], name=row["name"], reason="purchase_limit"))
    outcome["matches"] = [row for row in outcome["matches"] if row["total"] <= limit]
    if outcome["rejected"]:
        previous = {i[0] for i in scan.finalists}
        for row in outcome["rejected"]:
            scan.replacements[row["secid"]] = row["reason"]
        scan.shortlist(rule.goal, budget, limit, fee, gaps)
        if any(symbol not in previous for symbol, _, _ in scan.finalists):
            return dict(pending="final", count=len(scan.finalists), waiting=len(scan.finalists), scan=scan.progress())

    # A refresh after the final books expire gets another chance to test initially valid issues.
    checked = {r["secid"] for r in outcome["matches"]}
    excluded = scan.rejected.copy()
    for symbol, row in scan.passed.items():
        if symbol not in checked:
            reason = "purchase_limit" if row["total"] > limit else "outside_final"
            excluded.append(dict(secid=symbol, name=row["name"], reason=scan.replacements.get(symbol, reason)))
    outcome["rejected"] = excluded
    data.update(available=scan.checked, count=scan.checked, scan=dict(**scan.progress(), fresh=len(checked)))
    scan.replacements.clear()
    scan.shortlist(rule.goal, budget, limit, fee, gaps)
    return data
