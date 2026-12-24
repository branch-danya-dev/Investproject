import json
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from app.portfolio import auth
from app.portfolio.fees import confirm_plan
from app.portfolio.forecast import Scenario, forecast
from app.portfolio.sync import queue_sync
from app.portfolio.view import portfolio_view, history_view


class FeePreference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    plan: Literal["investor"] | None
    revision: str = Field(pattern=r"^[a-f0-9]{32}$")


def portfolio_router(engine, settings):
    router = APIRouter(prefix="/api/portfolio")
    access = settings.portfolio_access

    def response(data, status=200):
        return JSONResponse(status_code=status, content=jsonable_encoder(
            data, custom_encoder={Decimal: lambda value: format(value, "f")}))

    @router.get("/session")
    def session(request: Request):
        return {"authenticated": auth.authenticated(engine, request, access), "access": access}

    @router.post("/login")
    async def login(request: Request):
        auth.local_origin(request, write=True)
        if access != "password":
            raise HTTPException(403, "password_login_disabled")
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > 1024:
                raise HTTPException(413, "request_too_large")
        try:
            data = json.loads(body)
            password = data.get("password") if isinstance(data, dict) else None
        except (ValueError, UnicodeError):
            raise HTTPException(400, "invalid_request") from None
        token = await run_in_threadpool(auth.login, engine, password, settings.portfolio_session_seconds)
        if not token:
            raise HTTPException(401, "invalid_credentials")
        result = response({"authenticated": True})
        result.set_cookie(auth.COOKIE, token, max_age=max(60, min(settings.portfolio_session_seconds, 86400)),
                          httponly=True, samesite="strict", path="/api/portfolio")
        return result

    @router.post("/logout")
    def logout(request: Request):
        auth.require_auth(engine, request, access, write=True)
        if access != "password":
            raise HTTPException(403, "password_login_disabled")
        auth.logout(engine, request)
        result = response({"authenticated": False})
        result.delete_cookie(auth.COOKIE, path="/api/portfolio", httponly=True, samesite="strict")
        return result

    @router.get("")
    def portfolio(request: Request):
        auth.require_auth(engine, request, access)
        return response(portfolio_view(engine, settings))

    @router.post("/forecast")
    def projection(request: Request, choice: Scenario):
        auth.require_auth(engine, request, access, write=True)
        return response(forecast(engine, settings, choice))

    @router.get("/history")
    def history(request: Request, kind: str = "operations", offset: int = 0, limit: int = 50):
        auth.require_auth(engine, request, access)
        if kind not in ("trades", "operations") or not 0 <= offset <= 1000000 or not 1 <= limit <= 100:
            raise HTTPException(400, "invalid_history_query")
        return response(history_view(engine, kind, offset, limit))

    @router.post("/fee-plan")
    def fee_plan(request: Request, choice: FeePreference):
        auth.require_auth(engine, request, access, write=True)
        try:
            confirm_plan(engine, settings, choice.revision, choice.plan)
        except ValueError:
            raise HTTPException(409, "refresh_account") from None
        return response({"saved": True})

    @router.post("/sync")
    def sync(request: Request):
        auth.require_auth(engine, request, access, write=True)
        return response({"queued": queue_sync(engine)}, 202)

    return router
