from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.db import database_ready, expected_heads, make_engine
from app.logging_config import get_logger
from app.integrations.moex.client import MoexClient, MarketError, json_safe


logger = get_logger()


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()
    database = engine if engine is not None else make_engine(settings)
    owns_engine = engine is None
    heads = expected_heads()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        logger.info("application_started")
        try:
            yield
        finally:
            if owns_engine:
                database.dispose()
            logger.info("application_stopped")

    app = FastAPI(title="Investment App", version=settings.version, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def request_log(request: Request, call_next):
        request_id = str(uuid4())
        started = perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            response.headers["Cache-Control"] = "no-store"
            return response
        finally:
            # Never include query strings, payloads, headers or configuration.
            logger.info("http_request", extra={"request_id": request_id,
                        "method": request.method, "status": status,
                        "duration_ms": round((perf_counter() - started) * 1000, 2)})

    @app.get("/api/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/api/health/ready")
    def ready():
        try:
            current = database_ready(database, heads)
        except SQLAlchemyError as exc:
            logger.warning("database_unavailable", extra={"error_type": type(exc).__name__})
            return JSONResponse(status_code=503, content={"status": "not_ready", "database": "unavailable", "schema": "unknown"})
        if not current:
            return JSONResponse(status_code=503, content={"status": "not_ready", "database": "ok", "schema": "outdated"})
        return {"status": "ok", "database": "ok", "schema": "current"}

    @app.get("/api/info")
    def info():
        return {"name": "Investment App", "version": settings.version,
                "stage": "M3", "environment": settings.environment,
                "trading_enabled": False}

    @app.get("/api/market/bonds/{secid}")
    def market_bond(secid: str, board: str = "TQOB"):
        try:
            with MoexClient(trust_env=settings.moex_trust_env) as moex:
                result = moex.bond(secid.upper(), board.upper())
        except MarketError as exc:
            status = 400 if exc.code == "invalid_instrument" else 404 if exc.code == "instrument_not_found" else 502
            return JSONResponse(status_code=status, content={"error": exc.code})
        return JSONResponse(content=json_safe(result))

    return app
