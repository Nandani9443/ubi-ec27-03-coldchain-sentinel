"""Environment-based PostgreSQL connection configuration."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL, make_url

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


class DatabaseConfigurationError(RuntimeError):
    """Raised when the database connection settings are missing or invalid."""


def get_database_url() -> URL:
    """Read DATABASE_URL or build a URL from the existing POSTGRES_* variables."""
    load_dotenv(_PROJECT_ROOT / ".env", override=False)

    configured_url = os.getenv("DATABASE_URL", "").strip()
    if configured_url:
        try:
            url = make_url(configured_url)
        except Exception:
            raise DatabaseConfigurationError(
                "DATABASE_URL is not a valid SQLAlchemy database URL."
            ) from None

        if url.drivername == "postgresql":
            url = url.set(drivername="postgresql+psycopg")
        if url.drivername != "postgresql+psycopg":
            raise DatabaseConfigurationError(
                "DATABASE_URL must use PostgreSQL with the psycopg driver."
            )
        return url

    required = ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        names = ", ".join(missing)
        raise DatabaseConfigurationError(
            f"Database configuration is missing {names}. Set DATABASE_URL or "
            "the required POSTGRES_* environment variables."
        )

    try:
        port = int(os.getenv("POSTGRES_PORT", "5432"))
    except ValueError:
        raise DatabaseConfigurationError("POSTGRES_PORT must be an integer.") from None
    if not 1 <= port <= 65535:
        raise DatabaseConfigurationError("POSTGRES_PORT must be between 1 and 65535.")

    return URL.create(
        drivername="postgresql+psycopg",
        username=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=port,
        database=os.environ["POSTGRES_DB"],
    )
