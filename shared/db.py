"""
PostgreSQL + pgvector database connection, session, and transaction helpers.

Importing this module does NOT open a database connection. Connections are
created lazily when `get_engine()` or `get_session()` is called so the CLI
bot and offline unit tests continue to work without PostgreSQL running.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Optional

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from shared.config import config

_ALLOWED_ITERATIVE_SCAN_MODES = frozenset({"off", "strict_order", "relaxed_order"})


class DatabaseConfigError(RuntimeError):
    """Raised when database configuration is missing or invalid."""


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base for relational models."""


_engine: Optional[Engine] = None
_session_factory: Optional[sessionmaker[Session]] = None


def resolve_database_url(url: Optional[str] = None) -> str:
    """Return the configured database URL or raise a clear configuration error."""
    resolved = (url if url is not None else config.database.url).strip()
    if not resolved:
        raise DatabaseConfigError(
            "DATABASE_URL is not set. Add DATABASE_URL=... to your .env file "
            "(see .env.example)."
        )
    return resolved


def create_db_engine(
    url: Optional[str] = None,
    *,
    pool_size: Optional[int] = None,
    max_overflow: Optional[int] = None,
    echo: Optional[bool] = None,
) -> Engine:
    """Create a SQLAlchemy engine configured for PostgreSQL (or SQLite in tests)."""
    resolved_url = resolve_database_url(url)
    kwargs: dict = {
        "echo": config.database.echo if echo is None else echo,
        "pool_pre_ping": True,
    }
    if not resolved_url.startswith("sqlite"):
        resolved_pool_size = config.database.pool_size if pool_size is None else pool_size
        resolved_max_overflow = (
            config.database.max_overflow if max_overflow is None else max_overflow
        )
        if resolved_pool_size <= 0:
            raise DatabaseConfigError("DB_POOL_SIZE must be a positive integer.")
        if resolved_max_overflow < 0:
            raise DatabaseConfigError("DB_MAX_OVERFLOW must be >= 0.")
        kwargs["pool_size"] = resolved_pool_size
        kwargs["max_overflow"] = resolved_max_overflow

    return create_engine(resolved_url, **kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a SQLAlchemy session factory bound to `engine`."""
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_engine() -> Engine:
    """Return the lazily initialized process-wide SQLAlchemy engine."""
    global _engine
    if _engine is None:
        _engine = create_db_engine()
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the lazily initialized process-wide session factory."""
    global _session_factory
    if _session_factory is None:
        _session_factory = create_session_factory(get_engine())
    return _session_factory


def reset_db_state() -> None:
    """Dispose the cached engine and clear cached session state (useful in tests)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


@contextmanager
def get_session(
    session_factory: Optional[sessionmaker[Session]] = None,
) -> Iterator[Session]:
    """Provide a transactional SQLAlchemy session (commits on exit, rolls back on error)."""
    factory = session_factory or get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def enable_hnsw_iterative_scan(session: Session, mode: str = "relaxed_order") -> None:
    """
    Configure pgvector HNSW iterative scan for the current transaction.

    Prevents heavily filtered authorization predicates from returning fewer
    rows than LIMIT k on pgvector >= 0.8.0.
    """
    if mode not in _ALLOWED_ITERATIVE_SCAN_MODES:
        raise ValueError(
            f"Invalid hnsw.iterative_scan mode {mode!r}. "
            f"Expected one of: {sorted(_ALLOWED_ITERATIVE_SCAN_MODES)}"
        )
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        session.execute(text(f"SET LOCAL hnsw.iterative_scan = {mode}"))


def check_database_connection(engine: Optional[Engine] = None) -> dict[str, object]:
    """Verify database connectivity and whether the pgvector extension is enabled."""
    target = engine or get_engine()
    with target.connect() as conn:
        conn.execute(text("SELECT 1"))
        pgvector_version: Optional[str] = None
        if target.dialect.name == "postgresql":
            row = conn.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            ).first()
            pgvector_version = str(row[0]) if row else None
    return {
        "ok": True,
        "dialect": target.dialect.name,
        "pgvector_version": pgvector_version,
    }
