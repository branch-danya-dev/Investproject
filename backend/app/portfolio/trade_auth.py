"""Short local approval sessions, independent from permission to view a portfolio."""
from datetime import timedelta
import hmac
import json
import secrets
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.market.sync import aware, now
from app.portfolio import auth
from app.portfolio.fees import current_profile
from app.portfolio.models import LocalAuth, LocalSession, TradeAccess

COOKIE = "purchase_review"
PATH = "/api/portfolio/trade"
SECONDS = 300


def revoke(access):
    access.session_digest = access.generation = access.revision = access.viewer = access.expires_at = None


def live(session, settings, access, revision, at):
    if (not access or not access.session_digest or not access.expires_at or aware(access.expires_at) <= at
            or access.revision != revision or not access.generation):
        return False
    if settings.portfolio_access == "local":
        return access.viewer is None
    viewer = session.get(LocalSession, access.viewer) if access.viewer else None
    return bool(viewer and aware(viewer.expires_at) > at)


def authorized(session, settings, access, revision, at, request):
    if not live(session, settings, access, revision, at):
        return False
    if access.viewer and auth.token_digest(request.cookies.get(auth.COOKIE, "")) != access.viewer:
        return False
    return hmac.compare_digest(access.session_digest, auth.token_digest(request.cookies.get(COOKIE, "")))


def public_state(access, unlocked):
    return dict(configured=bool(access), unlocked=unlocked,
                expires_at=aware(access.expires_at).isoformat() if unlocked else None,
                generation=access.generation if unlocked else None, execution_ready=False)


def credentials(session, access, body, at):
    action = body["action"]
    if (action == "setup") == bool(access):
        return "access_changed"
    if access:
        if access.locked_until and aware(access.locked_until) > at:
            return "access_limited"
        if not auth.verify_password(body["password"], access.password_hash):
            access.failures += 1
            if access.failures >= 5:
                access.locked_until = now() + timedelta(minutes=5)
                access.failures = 0
                revoke(access)
                return "access_limited"
            return "wrong_password"
        access.failures, access.locked_until = 0, None
    if action in ("setup", "change"):
        new = body["new_password"]
        if not 12 <= len(new) <= 256 or not new.strip() or new != body["repeat"]:
            return "password_length"
        viewer = session.get(LocalAuth, 1)
        if new == body.get("password") or (viewer and auth.verify_password(new, viewer.password_hash)):
            return "password_reused"
    return None


def authenticate(engine, settings, body, request):
    with Session(engine) as session, session.begin():
        profile = current_profile(session, settings, lock=True)
        if not profile or profile.revision != body["account_revision"]:
            return {"error": "account_changed"}
        access = session.get(TradeAccess, profile.account_tag, with_for_update=True)
        if body["action"] == "setup" and settings.manual_trading:
            return {"error": "enroll_offline"}
        error = credentials(session, access, body, now())
        if error:
            return {"error": error, "execution_ready": False}
        if access is None:
            access = TradeAccess(account_tag=profile.account_tag)
            session.add(access)
        if body["action"] != "unlock":
            access.password_hash = auth.password_hash(body["new_password"])
        token = secrets.token_hex(32)
        access.session_digest = auth.token_digest(token)
        access.generation = uuid4().hex
        access.revision = profile.revision
        access.viewer = (auth.token_digest(request.cookies[auth.COOKIE])
                         if settings.portfolio_access == "password" else None)
        access.expires_at = now() + timedelta(seconds=SECONDS)
        response = JSONResponse(public_state(access, True))
        response.set_cookie(COOKIE, token, max_age=SECONDS, httponly=True, samesite="strict", path=PATH)
        return response


async def parse_credentials(request):
    # Never echo credential fields in a validation error, including unexpected fields.
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "invalid_format")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 12288:
            raise HTTPException(413, "request_too_large")
    try:
        body = json.loads(raw.decode("utf-8"))
        fields = {"setup": {"new_password", "repeat"}, "unlock": {"password"},
                  "change": {"password", "new_password", "repeat"}}
        if (not isinstance(body, dict) or set(body) != fields[body["action"]] | {"account_revision", "action"}
                or any(not isinstance(value, str) or len(value) > 256 or not value.encode("utf-8")
                       for value in body.values())):
            raise ValueError()
        return body
    except (ValueError, KeyError, TypeError, RecursionError):
        raise HTTPException(400, "invalid_request") from None


def trade_access_router(engine, settings):
    router = APIRouter(prefix=PATH)

    @router.get("/access")
    def status(request: Request):
        auth.require_auth(engine, request, settings.portfolio_access)
        with Session(engine) as session:
            profile = current_profile(session, settings)
            if not profile:
                return {"error": "account_changed"}
            access = session.get(TradeAccess, profile.account_tag)
            allowed = authorized(session, settings, access, profile.revision, now(), request)
            return dict(public_state(access, allowed), account_revision=profile.revision)

    @router.post("/access")
    async def open_access(request: Request):
        await run_in_threadpool(auth.require_auth, engine, request, settings.portfolio_access, write=True)
        body = await parse_credentials(request)
        return await run_in_threadpool(authenticate, engine, settings, body, request)

    @router.post("/lock")
    def lock(request: Request):
        auth.require_auth(engine, request, settings.portfolio_access, write=True)
        token = auth.token_digest(request.cookies.get(COOKIE, ""))
        with Session(engine) as session, session.begin():
            access = session.scalar(select(TradeAccess).where(TradeAccess.session_digest == token).with_for_update())
            if access:
                revoke(access)
        result = JSONResponse({"unlocked": False, "execution_ready": False})
        result.delete_cookie(COOKIE, path=PATH, httponly=True, samesite="strict")
        return result

    return router
