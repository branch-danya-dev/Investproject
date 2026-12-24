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
from app.integrations.moex.client import validate_instrument
from app.market.service import MarketService
from app.portfolio.api import portfolio_router
from app.portfolio.reinvestment_api import reinvestment_router
from app.portfolio.simulation import simulation_router
from app.portfolio.order_reviews import review_router
from app.portfolio.trade_auth import trade_access_router
from app.portfolio.trade_confirmation import confirmation_router
from app.portfolio.execution import execution_router
from app.portfolio.virtual_api import virtual_router
from app.portfolio.virtual_engine import start_scheduler
from app.bonds.api import estimate_router
from app.bonds.selection import selection_router


logger = get_logger()


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()
    database = engine if engine is not None else make_engine(settings)
    owns_engine = engine is None
    heads = expected_heads()
    market = MarketService(database, settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        logger.info("application_started")
        scheduler = None
        if settings.market_auto_sync and database.dialect.name == "postgresql":
            market.start()
            scheduler = start_scheduler(market)
        try:
            yield
        finally:
            if scheduler:
                market.stop.set()
                scheduler.join()
            market.close()
            if owns_engine:
                database.dispose()
            logger.info("application_stopped")

    app = FastAPI(title="Investment App", version=settings.version, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(portfolio_router(database, settings))
    app.include_router(estimate_router(database, settings))
    app.include_router(selection_router(market))
    app.include_router(reinvestment_router(market))
    app.include_router(simulation_router(market))
    app.include_router(review_router(market))
    app.include_router(trade_access_router(database, settings))
    app.include_router(confirmation_router(database, settings))
    app.include_router(execution_router(database, settings))
    app.include_router(virtual_router(market))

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
                "stage": "M11", "environment": settings.environment,
                "trading_enabled": settings.manual_trading}

    @app.get("/api/market/bonds/{secid}")
    def market_bond(secid: str, board: str = "TQOB"):
        try:
            with MoexClient(trust_env=settings.moex_trust_env) as moex:
                result = moex.bond(secid.upper(), board.upper())
        except MarketError as exc:
            status = 400 if exc.code == "invalid_instrument" else 404 if exc.code == "instrument_not_found" else 502
            return JSONResponse(status_code=status, content={"error": exc.code})
        return JSONResponse(content=json_safe(result))

    @app.get("/api/market/instruments")
    def instruments(q: str = "", limit: int = 50):
        if len(q) > 160 or not 1 <= limit <= 100:
            return JSONResponse(status_code=400, content={"error": "invalid_search"})
        return market.search(q.strip(), limit)

    @app.get("/api/market/instruments/{secid}/{board}")
    def instrument_card(secid: str, board: str):
        secid, board = secid.upper(), board.upper()
        try:
            validate_instrument(secid, board)
        except MarketError:
            return JSONResponse(status_code=400, content={"error": "invalid_instrument"})
        card = market.card(secid, board)
        if card is None:
            return JSONResponse(status_code=404, content={"error": "instrument_not_found"})
        if settings.market_auto_sync:
            market.request_card(secid, board)
        card["sync_pending"] = market.is_pending(secid, board)
        return JSONResponse(content=json_safe(card))

    @app.post("/api/market/instruments/{secid}/{board}/sync")
    def sync_instrument(secid: str, board: str):
        secid, board = secid.upper(), board.upper()
        try:
            validate_instrument(secid, board)
        except MarketError:
            return JSONResponse(status_code=400, content={"error": "invalid_instrument"})
        if market.card(secid, board) is None:
            return JSONResponse(status_code=404, content={"error": "instrument_not_found"})
        return JSONResponse(status_code=202, content={"queued": market.request_card(secid, board, force=True)})

    @app.post("/api/market/registry/sync")
    def sync_registry():
        return JSONResponse(status_code=202, content={"queued": market.submit("registry", lambda: market.sync.registry(force=True))})

    @app.get("/api/market/registry/status")
    def registry_status():
        return market.registry_status()

    return app
