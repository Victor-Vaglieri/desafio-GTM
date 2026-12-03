from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings

_POOLER_PORT = 6543
_DEFAULT_POOL_RECYCLE_SECONDS = 1800

_cached_engine_key: tuple[str, int, int, bool] | None = None
_cached_engine: Engine | None = None
_cached_session_factory: sessionmaker[Session] | None = None


def build_engine_kwargs(database_url: str, settings: Settings) -> dict[str, Any]:
    """Build SQLAlchemy create_engine keyword arguments tailored to the database dialect."""
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite":
        return {
            "connect_args": {"check_same_thread": False},
            "pool_pre_ping": True,
        }

    connect_args: dict[str, Any] = {}
    if settings.db_pool_disable_prepares or url.port == _POOLER_PORT:
        connect_args["prepare_threshold"] = None

    kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_recycle": _DEFAULT_POOL_RECYCLE_SECONDS,
    }
    if connect_args:
        kwargs["connect_args"] = connect_args
    return kwargs


def get_engine(settings: Settings | None = None) -> Engine:
    """Return a cached SQLAlchemy Engine, recreating it if database settings change."""
    global _cached_engine_key, _cached_engine, _cached_session_factory

    resolved_settings = settings or get_settings()
    engine_key = (
        resolved_settings.database_url,
        resolved_settings.db_pool_size,
        resolved_settings.db_max_overflow,
        resolved_settings.db_pool_disable_prepares,
    )
    if _cached_engine is None or _cached_engine_key != engine_key:
        if _cached_engine is not None:
            _cached_engine.dispose()
        engine_kwargs = build_engine_kwargs(resolved_settings.database_url, resolved_settings)
        _cached_engine = create_engine(resolved_settings.database_url, **engine_kwargs)
        _cached_session_factory = sessionmaker(
            bind=_cached_engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        _cached_engine_key = engine_key
    return _cached_engine


def get_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    """Return the sessionmaker bound to the active SQLAlchemy Engine."""
    get_engine(settings)
    assert _cached_session_factory is not None
    return _cached_session_factory


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a scoped SQLAlchemy Session."""
    session_factory = get_session_factory()
    with session_factory() as session:
        yield session
