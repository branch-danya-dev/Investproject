"""Account binding from read-only BCS data, tariff from explicit local confirmation."""
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy.orm import Session

from app.integrations.bcs.client import BrokerError
from app.market.sync import aware, now
from app.portfolio.models import Control, FeeProfile
from app.portfolio.sync import digest


def account_tag(rows):
    # Settlement terms can repeat a single account. Never pick one among several.
    if not isinstance(rows, list):
        return None
    identities = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        identity = tuple(row.get(k) for k in ("agreementId", "account", "subAccountId"))
        if any(not isinstance(value, str) or not value.strip() for value in identity):
            return None
        identities.add(identity)
    if len(identities) == 1:
        return digest("bcs-fees-v1", *identities.pop())
    return None


def refresh_account(engine, broker):
    """No personal identifiers or upstream error messages are returned to the API."""
    try:
        tag = account_tag(broker.portfolio())
    except BrokerError:
        # Fee availability must never affect position or cash synchronisation.
        tag = None
    with Session(engine) as session, session.begin():
        row = session.get(FeeProfile, 1, with_for_update=True)
        if not tag:
            if row:
                row.checked_at = None
            return
        if not row:
            row = FeeProfile(id=1, account_tag=tag, revision=uuid4().hex)
            session.add(row)
        elif row.account_tag != tag:
            row.account_tag, row.revision = tag, uuid4().hex
            row.plan = row.confirmed_at = None
        row.checked_at = now()
        return tag


def current_profile(session, settings, *, lock=False):
    state = session.get(Control, 1, with_for_update=lock)
    if not state or state.state != "idle":
        return None
    row = session.get(FeeProfile, 1, with_for_update=lock)
    if not row or not row.checked_at:
        return None
    # Cover one sync interval plus a short allowance for the worker's polling loop.
    if not timedelta(0) <= now() - aware(row.checked_at) <= timedelta(seconds=max(60, settings.portfolio_sync_seconds) + 60):
        return None
    return row


def profile_view(session, settings):
    row = current_profile(session, settings)
    if not row:
        return None
    return dict(revision=row.revision, plan=row.plan, confirmed_at=aware(row.confirmed_at))


def confirm_plan(engine, settings, revision, plan):
    if plan not in (None, "investor"):
        raise ValueError("unsupported_fee_plan")
    with Session(engine) as session, session.begin():
        row = current_profile(session, settings, lock=True)
        if not row or row.revision != revision:
            raise ValueError("refresh_account")
        row.plan, row.confirmed_at = plan, now() if plan else None
        row.revision = uuid4().hex


def purchase_fee(session, settings, board):
    # Appendix 11, 1.1.1. Only for purchases on the MOEX RUB bond boards.
    # No inference from past sale fees or the absence of a commission operation.
    row = current_profile(session, settings)
    if board in ("TQOB", "TQCB") and row and row.plan == "investor" and row.confirmed_at:
        return Decimal("0"), "bcs_investor"
    return None, "unknown"
