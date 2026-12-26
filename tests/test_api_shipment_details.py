"""Tests for shipment details and persisted Gold result endpoints."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from coldchain_sentinel.api.dependencies import get_db_session
from coldchain_sentinel.api.main import app
from coldchain_sentinel.database.models import (
    Excursion,
    Product,
    Shipment,
    ShipmentExcursionSummary,
)


def _shipment() -> Shipment:
    product = Product(
        product_id=1,
        product_name="VaxGuard-Alpha",
        min_temperature_c=Decimal("2.00"),
        max_temperature_c=Decimal("8.00"),
        description="Synthetic product",
    )
    shipment = Shipment(
        shipment_id="SHP-00001",
        product_id=1,
        logger_id="LOGGER-00001",
        lane="lane-a",
        carrier="carrier-a",
        origin="Origin",
        destination="Destination",
        dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
        delivery_time=datetime(2026, 1, 2, tzinfo=UTC),
    )
    shipment.product = product
    return shipment


def _excursion() -> Excursion:
    return Excursion(
        excursion_id=4,
        shipment_id="SHP-00001",
        start_time=datetime(2026, 1, 1, 1, tzinfo=UTC),
        end_time=datetime(2026, 1, 1, 1, 20, tzinfo=UTC),
        duration_minutes=Decimal("20.00"),
        min_temperature_c=Decimal("8.5000"),
        max_temperature_c=Decimal("9.0000"),
        excursion_type="OUT_OF_RANGE",
        episode_status="COMPLETE",
    )


def _summary() -> ShipmentExcursionSummary:
    return ShipmentExcursionSummary(
        summary_id=3,
        shipment_id="SHP-00001",
        total_readings=100,
        excursion_count=1,
        total_time_out_of_range_minutes=Decimal("20.00"),
        peak_temperature_c=Decimal("9.0000"),
        mkt_celsius=Decimal("5.2500"),
        mkt_scope="COMPLETE_SHIPMENT",
        evaluation_reasons=[
            {
                "code": "EVENT_OUTSIDE_PERMITTED_BAND",
                "explanation": "Observed temperature range is outside the configured band.",
            }
        ],
        product_rule_status="PASS",
        processed_at=datetime(2026, 1, 2, tzinfo=UTC),
    )


class _ScalarResults:
    def __init__(self, values: list[Excursion]) -> None:
        self.values = values

    def all(self) -> list[Excursion]:
        return self.values


class _Session:
    def __init__(
        self,
        shipment: Shipment | None,
        excursions: list[Excursion],
        summary: ShipmentExcursionSummary | None,
    ) -> None:
        self.shipment = shipment
        self.excursions = excursions
        self.summary = summary

    def get(self, model, identity, **kwargs):  # noqa: ANN001
        assert model is Shipment
        assert identity == "SHP-00001"
        return self.shipment

    def scalars(self, statement):  # noqa: ANN001
        return _ScalarResults(self.excursions)

    def scalar(self, statement):  # noqa: ANN001
        return self.summary


def _request(
    path: str,
    *,
    shipment: Shipment | None = None,
    excursions: list[Excursion] | None = None,
    summary: ShipmentExcursionSummary | None = None,
):
    session = _Session(shipment, excursions or [], summary)

    def override_session() -> Iterator[_Session]:
        yield session

    app.dependency_overrides[get_db_session] = override_session
    try:
        with TestClient(app) as client:
            response = client.get(path)
    finally:
        app.dependency_overrides.pop(get_db_session, None)
    return response


def test_get_shipment_includes_product_details() -> None:
    response = _request("/shipments/SHP-00001", shipment=_shipment())

    assert response.status_code == 200
    body = response.json()
    assert body["shipment_id"] == "SHP-00001"
    assert body["product"] == {
        "product_id": 1,
        "product_name": "VaxGuard-Alpha",
        "min_temperature_c": "2.00",
        "max_temperature_c": "8.00",
        "description": "Synthetic product",
    }


def test_get_shipment_excursions_returns_persisted_episode_fields() -> None:
    response = _request(
        "/shipments/SHP-00001/excursions",
        shipment=_shipment(),
        excursions=[_excursion()],
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["excursion_type"] == "OUT_OF_RANGE"
    assert body[0]["episode_status"] == "COMPLETE"
    assert body[0]["duration_minutes"] == "20.00"
    assert body[0]["min_temperature_c"] == "8.5000"
    assert body[0]["max_temperature_c"] == "9.0000"


def test_get_shipment_excursions_returns_empty_list_when_none_exist() -> None:
    response = _request(
        "/shipments/SHP-00001/excursions",
        shipment=_shipment(),
    )

    assert response.status_code == 200
    assert response.json() == []


def test_get_shipment_summary_returns_persisted_metrics() -> None:
    response = _request(
        "/shipments/SHP-00001/summary",
        shipment=_shipment(),
        summary=_summary(),
    )

    assert response.status_code == 200
    assert response.json() == {
        "summary_id": 3,
        "shipment_id": "SHP-00001",
        "total_readings": 100,
        "excursion_count": 1,
        "total_time_out_of_range_minutes": "20.00",
        "peak_temperature_c": "9.0000",
        "mkt_celsius": "5.2500",
        "mkt_scope": "COMPLETE_SHIPMENT",
        "evaluation_reasons": [
            {
                "code": "EVENT_OUTSIDE_PERMITTED_BAND",
                "explanation": "Observed temperature range is outside the configured band.",
            }
        ],
        "product_rule_status": "PASS",
        "processed_at": "2026-01-02T00:00:00Z",
    }


def test_get_shipment_summary_serializes_missing_historical_evidence_as_null() -> None:
    summary = _summary()
    summary.mkt_scope = None
    summary.evaluation_reasons = None
    response = _request(
        "/shipments/SHP-00001/summary",
        shipment=_shipment(),
        summary=summary,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mkt_celsius"] == "5.2500"
    assert body["mkt_scope"] is None
    assert body["evaluation_reasons"] is None


@pytest.mark.parametrize(
    "path",
    [
        "/shipments/SHP-00001",
        "/shipments/SHP-00001/excursions",
        "/shipments/SHP-00001/summary",
    ],
)
def test_shipment_detail_routes_return_404_for_unknown_shipment(path: str) -> None:
    response = _request(path)

    assert response.status_code == 404
    assert response.json() == {"detail": "Shipment not found"}
