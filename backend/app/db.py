from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def make_engine(settings: Settings) -> Engine:
    url = settings.sqlalchemy_url()
    options = {"pool_pre_ping": True, "hide_parameters": True}
    if url.get_backend_name() == "postgresql":
        options.update(connect_args={"connect_timeout": 3}, pool_timeout=3)
    return create_engine(url, **options)


def migration_config() -> Config:
    return Config(str(ROOT / "alembic.ini"))


def expected_heads() -> set[str]:
    return set(ScriptDirectory.from_config(migration_config()).get_heads())


def database_ready(engine: Engine, heads: set[str]) -> bool:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
        actual = set(MigrationContext.configure(conn).get_current_heads())
    return actual == heads
