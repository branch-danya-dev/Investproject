from alembic import context

from app.config import Settings
from app.db import make_engine


def migrate_connection(connection):
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    supplied = context.config.attributes.get("connection")
    if supplied is not None:
        migrate_connection(supplied)
        return
    engine = make_engine(Settings())
    try:
        with engine.connect() as connection:
            migrate_connection(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    context.configure(url=Settings().sqlalchemy_url(), target_metadata=None, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    run_migrations_online()
