"""Alembic migration environment reading DATABASE_URL from shared/config.py."""

from logging.config import fileConfig

from alembic import context

from shared.config import config as app_config
from shared.db import Base, create_db_engine, resolve_database_url

alembic_config = context.config

if alembic_config.config_file_name is not None:
    fileConfig(alembic_config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Emit SQL scripts without connecting to a live database."""
    url = app_config.database.url.strip() or "postgresql+psycopg://"
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations directly against the configured PostgreSQL database."""
    url = resolve_database_url()
    connectable = create_db_engine(url=url, pool_size=1, max_overflow=0)
    # Alembic uses a single transient connection; dispose cleanly afterwards.
    try:
        with connectable.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
