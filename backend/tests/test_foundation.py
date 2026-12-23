from uuid import UUID

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.db import migration_config, make_engine, expected_heads
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(database_url=f"sqlite:///{tmp_path / 'test.sqlite'}")


@pytest.fixture
def database(settings):
    engine = make_engine(settings)
    yield engine
    engine.dispose()


def migrate(engine, revision="head", downgrade=False):
    cfg = migration_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        (command.downgrade if downgrade else command.upgrade)(cfg, revision)


def test_live_without_schema(settings, database):
    with TestClient(create_app(settings, database)) as client:
        assert client.get("/api/health/live").json() == {"status": "ok"}


def test_ready_rejects_unmigrated_database(settings, database):
    with TestClient(create_app(settings, database)) as client:
        result = client.get("/api/health/ready")
        assert result.status_code == 503
        assert result.json() == {"status": "not_ready", "database": "ok", "schema": "outdated"}


def test_ready_after_real_migration(settings, database):
    migrate(database)
    with TestClient(create_app(settings, database)) as client:
        assert client.get("/api/health/ready").json() == {"status": "ok", "database": "ok", "schema": "current"}


def test_migration_repeat_is_idempotent(database):
    migrate(database)
    migrate(database)
    with database.connect() as conn:
        assert set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars()) == expected_heads()


def test_downgrade_removes_revision(settings, database):
    migrate(database)
    migrate(database, "base", downgrade=True)
    with TestClient(create_app(settings, database)) as client:
        assert client.get("/api/health/ready").status_code == 503


def test_database_failure_does_not_leak_details(settings, database, monkeypatch):
    def fail():
        raise OperationalError("secret query", {}, Exception("secret password"))
    monkeypatch.setattr(database, "connect", fail)
    with TestClient(create_app(settings, database)) as client:
        result = client.get("/api/health/ready")
        assert result.status_code == 503
        assert result.json()["database"] == "unavailable"
        assert "secret" not in result.text
        assert client.get("/api/health/live").status_code == 200


def test_public_info_and_trading_disabled(settings, database):
    with TestClient(create_app(settings, database)) as client:
        info = client.get("/api/info").json()
        assert info["stage"] == "M11"
        assert info["trading_enabled"] is False
        assert set(info) == {"name", "version", "stage", "environment", "trading_enabled"}
        assert client.get("/docs").status_code == 404
        assert client.post("/api/orders").status_code == 404


def test_request_ids_and_no_cache(settings, database):
    with TestClient(create_app(settings, database)) as client:
        a = client.get("/api/info", headers={"X-Request-ID": "untrusted"})
        b = client.get("/api/info")
        UUID(a.headers["X-Request-ID"])
        assert a.headers["X-Request-ID"] != b.headers["X-Request-ID"]
        assert a.headers["Cache-Control"] == "no-store"


def test_missing_password_is_rejected(monkeypatch):
    monkeypatch.delenv("APP_DB_PASSWORD", raising=False)
    monkeypatch.delenv("APP_DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="APP_DB_PASSWORD"):
        Settings().sqlalchemy_url()


def test_password_is_not_in_repr_and_special_chars_preserved():
    secret = "@:/#test"
    config = Settings(db_password=secret, database_url=None)
    url = config.sqlalchemy_url()
    assert url.password == secret
    assert secret not in repr(config)
    assert secret not in str(url)


def test_fresh_app_uses_persisted_revision(settings, database):
    migrate(database)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health/ready").status_code == 200
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health/ready").status_code == 200
