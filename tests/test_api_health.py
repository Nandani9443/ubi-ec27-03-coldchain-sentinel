"""Tests for API health endpoints without opening database connections."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from coldchain_sentinel.api.dependencies import get_db_session
from coldchain_sentinel.api.main import app


class _Result:
    def scalar_one(self) -> int:
        return 1


class _Session:
    def execute(self, statement):  # noqa: ANN001 - lightweight test double
        assert str(statement) == "SELECT 1"
        return _Result()


def test_health_reports_api_process_status() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_cors_allows_frontend_preflight_request() -> None:
    with TestClient(app) as client:
        response = client.options(
            "/auth/login",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "POST" in response.headers["access-control-allow-methods"]
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers
    assert "content-type" in allowed_headers


def test_database_health_uses_session_dependency_without_connecting() -> None:
    def override_session() -> Iterator[_Session]:
        yield _Session()

    app.dependency_overrides[get_db_session] = override_session
    try:
        with TestClient(app) as client:
            response = client.get("/health/db")
    finally:
        app.dependency_overrides.pop(get_db_session, None)

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "connected"}


def test_database_health_reports_unavailable_without_leaking_error() -> None:
    def override_session() -> Iterator[_Session]:
        class FailedSession:
            def execute(self, statement):  # noqa: ANN001
                raise OperationalError("SELECT 1", {}, OSError("connection refused"))

        yield FailedSession()  # type: ignore[misc]

    app.dependency_overrides[get_db_session] = override_session
    try:
        with TestClient(app) as client:
            response = client.get("/health/db")
    finally:
        app.dependency_overrides.pop(get_db_session, None)

    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable"}
