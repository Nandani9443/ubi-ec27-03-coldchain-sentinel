"""Lazy SQLAlchemy engine and session lifecycle helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from coldchain_sentinel.database.config import get_database_url


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Create the process-wide engine on first use without connecting at import."""
    return create_engine(get_database_url(), pool_pre_ping=True)


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Return a reusable session factory bound to the lazy engine."""
    return sessionmaker(
        bind=get_engine(),
        autoflush=False,
        expire_on_commit=False,
    )


@contextmanager
def get_session() -> Iterator[Session]:
    """Yield a session and always close it; callers control transaction boundaries."""
    with get_session_factory()() as session:
        yield session


@contextmanager
def session_scope() -> Iterator[Session]:
    """Run a transaction that commits on success and rolls back on exception."""
    with get_session_factory()() as session:
        with session.begin():
            yield session
