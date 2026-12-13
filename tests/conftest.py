"""Fail-closed connection fixture for isolated PostgreSQL integration tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import Connection, Engine, create_engine

from coldchain_sentinel.database.config import get_database_url


@pytest.fixture
def isolated_postgres_connection() -> Iterator[Connection]:
    """Connect only to the dedicated test endpoint and rollback test writes."""
    url = get_database_url()
    if (
        url.database != "coldchain_test"
        or url.host not in {"localhost", "127.0.0.1"}
        or url.port != 5433
    ):
        pytest.fail(
            "Refusing PostgreSQL integration tests: DATABASE_URL must target "
            "coldchain_test at localhost:5433. Set the test URL explicitly; "
            "the project database URL is never accepted for tests."
        )

    engine: Engine = create_engine(
        url, connect_args={"connect_timeout": 3}, pool_pre_ping=True
    )
    try:
        connection = engine.connect()
    except Exception as exc:
        engine.dispose()
        pytest.fail(
            "Cannot connect to the isolated PostgreSQL test database at "
            f"localhost:5433/{url.database}: {type(exc).__name__}. Start the "
            "db-test Compose service and apply migrations to that URL."
        )
    transaction = connection.begin()
    try:
        yield connection
    finally:
        transaction.rollback()
        connection.close()
        engine.dispose()
