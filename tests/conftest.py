"""Fail-closed connection fixture for isolated PostgreSQL integration tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotenv import load_dotenv
from sqlalchemy import Connection, Engine, create_engine
from sqlalchemy.engine import URL, make_url


def get_test_database_url() -> URL:
    """Load project environment defaults and resolve only the dedicated test URL."""
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / ".env", override=False)
    configured_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not configured_url:
        pytest.fail(
            "Refusing PostgreSQL integration tests: set TEST_DATABASE_URL explicitly "
            "for the isolated coldchain_test service. DATABASE_URL and application "
            "POSTGRES_* settings are never used by the test fixture."
        )

    try:
        url = make_url(configured_url)
    except Exception:
        pytest.fail("TEST_DATABASE_URL is not a valid SQLAlchemy URL.")

    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    if url.drivername != "postgresql+psycopg":
        pytest.fail("TEST_DATABASE_URL must use PostgreSQL with the psycopg driver.")
    if (
        url.host not in {"localhost", "127.0.0.1"}
        or url.port != 5433
        or url.database != "coldchain_test"
        or url.username != "coldchain_test_user"
        or not url.password
    ):
        pytest.fail(
            "Refusing PostgreSQL integration tests: TEST_DATABASE_URL must target "
            "coldchain_test_user@localhost:5433/coldchain_test and include the "
            "test-service password. Application database endpoints and credentials "
            "are not accepted."
        )
    return url


@pytest.fixture
def isolated_postgres_connection() -> Iterator[Connection]:
    """Connect only to the dedicated test endpoint and rollback test writes."""
    url = get_test_database_url()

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
