"""Tests for shipment listing without opening database connections."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from coldchain_sentinel.api.dependencies import get_db_session
from coldchain_sentinel.api.main import app
from coldchain_sentinel.database.models import Shipment


def _shipment(shipment_id: str) -> Shipment:
    return Shipment(
        shipment_id=shipment_id,
        product_id=1,
        logger_id=f"LOGGER-{shipment_id}",
        lane="lane-a",
        carrier="carrier-a",
        origin="Origin",
        destination="Destination",
        dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
        delivery_time=None,
    )


class _ScalarResult:
    def __init__(self, rows: list[Shipment]) -> None:
        self.rows = rows

    def all(self) -> list[Shipment]:
        return self.rows


class _Session:
    def __init__(self, rows: list[Shipment]) -> None:
        self.rows = rows
        self.statement = None

    def scalars(self, statement):  # noqa: ANN001 - lightweight test double
        self.statement = statement
        skip = self._bound_value(statement._offset_clause, 0)
        limit = self._bound_value(statement._limit_clause, len(self.rows))
        return _ScalarResult(self.rows[skip : skip + limit])

    @staticmethod
    def _bound_value(clause, default: int) -> int:  # noqa: ANN001
        return default if clause is None else clause.value


def _request_with_rows(path: str, rows: list[Shipment]):
    session = _Session(rows)

    def override_session() -> Iterator[_Session]:
        yield session

    app.dependency_overrides[get_db_session] = override_session
    try:
        with TestClient(app) as client:
            response = client.get(path)
    finally:
        app.dependency_overrides.pop(get_db_session, None)
    return response, session


def test_list_shipments_returns_frontend_fields() -> None:
    response, _ = _request_with_rows("/shipments", [_shipment("SHP-00001")])

    assert response.status_code == 200
    assert response.json() == [
        {
            "shipment_id": "SHP-00001",
            "product_id": 1,
            "logger_id": "LOGGER-SHP-00001",
            "lane": "lane-a",
            "carrier": "carrier-a",
            "origin": "Origin",
            "destination": "Destination",
            "dispatch_time": "2026-01-01T00:00:00Z",
            "delivery_time": None,
        }
    ]


def test_list_shipments_returns_empty_list() -> None:
    response, _ = _request_with_rows("/shipments", [])

    assert response.status_code == 200
    assert response.json() == []


def test_list_shipments_applies_pagination() -> None:
    rows = [_shipment(f"SHP-{number:05d}") for number in range(1, 6)]
    response, session = _request_with_rows("/shipments?skip=1&limit=2", rows)

    assert response.status_code == 200
    assert [item["shipment_id"] for item in response.json()] == [
        "SHP-00002",
        "SHP-00003",
    ]
    assert session.statement is not None
    assert session.statement._offset_clause.value == 1
    assert session.statement._limit_clause.value == 2


@pytest.mark.parametrize(
    "query",
    ["skip=-1", "limit=0", "limit=101"],
)
def test_list_shipments_rejects_invalid_pagination(query: str) -> None:
    response, session = _request_with_rows(f"/shipments?{query}", [_shipment("SHP-1")])

    assert response.status_code == 422
    assert session.statement is None
