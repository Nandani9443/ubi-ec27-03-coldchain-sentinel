"""Database-backed tests for filtered shipment queries and dashboard aggregates."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import get_current_user, get_db_session
from coldchain_sentinel.api.main import app
from coldchain_sentinel.database.models import (
    Excursion,
    LoggerReading,
    Product,
    Shipment,
    ShipmentExcursionSummary,
    User,
)


@pytest.fixture
def shipment_query_client(isolated_postgres_connection):  # noqa: ANN001
    """Seed unique records inside the guarded test database rollback transaction."""
    session = Session(
        bind=isolated_postgres_connection,
        join_transaction_mode="create_savepoint",
    )
    token = uuid4().hex[:20]
    prefix = f"S3C-{token}"
    product_id = 900000 + int(token[:6], 16)
    product = Product(
        product_id=product_id,
        product_name=f"Test Product {token}",
        min_temperature_c=Decimal("2.00"),
        max_temperature_c=Decimal("8.00"),
        description="Isolated integration test product",
    )
    session.add(product)
    session.flush()

    cases = [
        ("PASS", "north", "Carrier A", True, None),
        ("FAIL", "south", "Carrier B", True, "COMPLETE"),
        ("NOT_EVALUATED", "north", "Carrier B", True, "GAP_AFFECTED"),
        (None, "south", "Carrier A", False, None),
        (None, "north", "Carrier A", False, None),
    ]
    now = datetime(2026, 1, 1, tzinfo=UTC)
    shipments: list[Shipment] = []
    for index, (rule_status, lane, carrier, readings, episode_status) in enumerate(cases):
        shipment_id = f"{prefix}-{index}"
        shipment = Shipment(
            shipment_id=shipment_id,
            product_id=product_id,
            logger_id=f"LG-{token[:16]}-{index}",
            lane=lane,
            carrier=carrier,
            origin="Origin",
            destination="Destination",
            dispatch_time=now,
            delivery_time=None,
        )
        session.add(shipment)
        if rule_status is not None:
            session.add(
                ShipmentExcursionSummary(
                    shipment_id=shipment_id,
                    total_readings=2,
                    excursion_count=1 if episode_status else 0,
                    total_time_out_of_range_minutes=Decimal("5.00"),
                    peak_temperature_c=Decimal("9.0000"),
                    mkt_celsius=Decimal("5.0000"),
                    product_rule_status=rule_status,
                )
            )
        if episode_status:
            session.add(
                Excursion(
                    shipment_id=shipment_id,
                    start_time=now + timedelta(minutes=5),
                    end_time=now + timedelta(minutes=10),
                    duration_minutes=Decimal("5.00"),
                    min_temperature_c=Decimal("8.5000"),
                    max_temperature_c=Decimal("9.0000"),
                    excursion_type="OUT_OF_RANGE",
                    episode_status=episode_status,
                )
            )
        if readings:
            file_hash = sha256(shipment_id.encode()).hexdigest()
            for reading_no in range(2):
                session.add(
                    LoggerReading(
                        shipment_id=shipment_id,
                        recorded_at=now + timedelta(minutes=5 * reading_no),
                        source_temperature=Decimal("5.00"),
                        source_unit="C",
                        temperature_celsius=Decimal("5.0000"),
                        source_file_path=f"test/{shipment_id}.csv",
                        source_file_sha256=file_hash,
                        source_record_number=reading_no + 1,
                    )
                )
        shipments.append(shipment)
    session.flush()

    baseline = {
        "total": session.scalar(select(func.count()).select_from(Shipment)) - len(shipments),
        "excursion_shipments": session.scalar(
            select(func.count(func.distinct(Excursion.shipment_id)))
        ) - 2,
        "product_id": product_id,
        "prefix": prefix,
        "shipments": shipments,
    }

    def override_session() -> Iterator[Session]:
        yield session

    app.dependency_overrides[get_db_session] = override_session
    app.dependency_overrides[get_current_user] = lambda: User(
        user_id=1,
        full_name="Test User",
        email="shipment-query-test@example.com",
        password_hash="not-used",
        role="STANDARD_USER",
        is_active=True,
    )
    try:
        with TestClient(app) as client:
            yield client, session, baseline
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        app.dependency_overrides.pop(get_current_user, None)
        session.close()


def test_shipment_filters_search_and_pagination_are_applied_in_database(
    shipment_query_client,
) -> None:
    client, _session, seed = shipment_query_client
    prefix = seed["prefix"]

    page = client.get(
        "/shipments",
        params={"search": prefix, "skip": 2, "limit": 2, "include_metadata": True},
    )
    assert page.status_code == 200
    assert page.json()["total"] == 5
    assert len(page.json()["items"]) == 2
    assert [row["shipment_id"] for row in page.json()["items"]] == [
        f"{prefix}-2",
        f"{prefix}-3",
    ]

    legacy = client.get("/shipments", params={"search": prefix})
    assert legacy.status_code == 200
    assert isinstance(legacy.json(), list)
    assert len(legacy.json()) == 5

    checks = [
        ({"search": prefix, "status": "PASS"}, [f"{prefix}-0"]),
        ({"search": prefix, "status": "NOT_EVALUATED"}, [f"{prefix}-2", f"{prefix}-3", f"{prefix}-4"]),
        ({"search": prefix, "lane": "south"}, [f"{prefix}-1", f"{prefix}-3"]),
        ({"search": prefix, "product": seed["product_id"]}, [f"{prefix}-{i}" for i in range(5)]),
        ({"search": prefix, "carrier": "Carrier B"}, [f"{prefix}-1", f"{prefix}-2"]),
        ({"search": prefix, "has_excursions": "true"}, [f"{prefix}-1", f"{prefix}-2"]),
        ({"search": prefix, "has_excursions": "false"}, [f"{prefix}-0", f"{prefix}-3", f"{prefix}-4"]),
        ({"search": prefix, "excursion_status": "GAP_AFFECTED"}, [f"{prefix}-2"]),
        (
            {
                "search": prefix,
                "status": "FAIL",
                "lane": "south",
                "product": seed["product_id"],
                "carrier": "Carrier B",
                "has_excursions": "true",
                "excursion_status": "COMPLETE",
            },
            [f"{prefix}-1"],
        ),
    ]
    for params, expected in checks:
        response = client.get("/shipments", params={**params, "include_metadata": True})
        assert response.status_code == 200, response.text
        assert [item["shipment_id"] for item in response.json()["items"]] == expected
        assert response.json()["total"] == len(expected)


def test_dashboard_aggregates_cover_full_dataset_and_product_statuses(
    shipment_query_client,
) -> None:
    client, _session, seed = shipment_query_client
    response = client.get("/dashboard/summary")

    assert response.status_code == 200
    body = response.json()
    assert body["total_shipments"] == seed["total"] + 5
    assert body["shipments_with_excursions"] == seed["excursion_shipments"] + 2
    product = next(row for row in body["by_product"] if row["product_id"] == seed["product_id"])
    assert product == {
        "product_id": seed["product_id"],
        "product_name": seed["shipments"][0].product.product_name,
        "total": 5,
        "pass_count": 1,
        "fail_count": 1,
        "not_evaluated_count": 3,
    }
    assert sum(body["status_counts"].values()) == body["total_shipments"]


def test_readings_endpoint_is_authenticated_bounded_and_returns_real_rows(
    shipment_query_client,
) -> None:
    client, _session, seed = shipment_query_client
    shipment_id = seed["shipments"][0].shipment_id
    response = client.get(f"/shipments/{shipment_id}/readings", params={"limit": 1})

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert len(response.json()["items"]) == 1
    assert response.json()["items"][0]["temperature_celsius"] == "5.0000"


def test_readings_endpoint_returns_404_for_unknown_shipment(shipment_query_client) -> None:
    client, _session, seed = shipment_query_client
    response = client.get(f"/shipments/{seed['prefix']}-missing/readings")
    assert response.status_code == 404


def test_readings_endpoint_requires_authentication() -> None:
    def override_session() -> Iterator[None]:
        yield None

    app.dependency_overrides[get_db_session] = override_session
    with TestClient(app) as client:
        try:
            response = client.get("/shipments/MISSING/readings")
        finally:
            app.dependency_overrides.pop(get_db_session, None)
    assert response.status_code == 401


@pytest.mark.parametrize(
    "params",
    [{"status": "UNKNOWN"}, {"excursion_status": "UNKNOWN"}, {"product": 0}],
)
def test_invalid_shipment_filters_are_rejected(params: dict[str, str | int]) -> None:
    with TestClient(app) as client:
        response = client.get("/shipments", params=params)
    assert response.status_code == 422
