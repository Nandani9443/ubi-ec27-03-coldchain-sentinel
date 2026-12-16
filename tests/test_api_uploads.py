"""Integration tests for authenticated logger-file uploads on isolated PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from coldchain_sentinel.api import upload_service
from coldchain_sentinel.api.dependencies import get_db_session
from coldchain_sentinel.api.main import app
from coldchain_sentinel.api.routers import uploads as uploads_router
from coldchain_sentinel.api.security import create_access_token
from coldchain_sentinel.database.models import (
    DataQualityCheck,
    Excursion,
    LoggerReading,
    Product,
    Shipment,
    ShipmentExcursionSummary,
    User,
)
from coldchain_sentinel.pipeline import gold_runner
from coldchain_sentinel.pipeline.gold_runner import GoldRunReport

_JWT_SECRET = "test-only-secret-key-that-is-at-least-32-bytes-long"
_CSV_HEADER = "shipment_id,logger_id,timestamp,temperature,unit,product_id,lane,carrier\n"


@pytest.fixture
def upload_client(isolated_postgres_connection, monkeypatch):  # noqa: ANN001
    monkeypatch.setenv("JWT_SECRET_KEY", _JWT_SECRET)
    monkeypatch.setenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "30")
    scratch_root = Path(tempfile.mkdtemp(prefix=".test-uploads-", dir=Path.cwd()))
    monkeypatch.setattr(upload_service, "BRONZE_UPLOAD_ROOT", scratch_root / "bronze-uploads")

    session = Session(
        bind=isolated_postgres_connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    product_id = 1
    shipment_id = f"UPL-{uuid4().hex[:20]}"
    product = session.get(Product, product_id)
    if product is None:
        product = Product(
            product_id=product_id,
            product_name="VaxGuard-Alpha",
            min_temperature_c=2,
            max_temperature_c=8,
            description="Synthetic integration test product",
        )
    shipment = Shipment(
        shipment_id=shipment_id,
        product_id=product_id,
        logger_id="LOGGER",
        lane="test-lane",
        carrier="test-carrier",
        origin="A",
        destination="B",
        dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
        delivery_time=None,
    )
    user = User(
        full_name="Upload Test User",
        email=f"{uuid4().hex}@example.test",
        password_hash="not-used-by-token-authentication",
        role="STANDARD_USER",
        is_active=True,
    )
    session.add_all([product, shipment, user])
    session.flush()
    token = create_access_token(user.user_id)
    monkeypatch.setattr(
        uploads_router,
        "run_gold",
        lambda requested: GoldRunReport(shipments_processed=len(requested)),
    )

    def override_session() -> Iterator[Session]:
        yield session

    app.dependency_overrides[get_db_session] = override_session
    try:
        with TestClient(app) as client:
            yield client, session, shipment_id, token
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        session.close()
        shutil.rmtree(scratch_root)


def _csv(shipment_id: str, rows: list[tuple[str, str, str]]) -> bytes:
    lines = [
        f"{shipment_id},LOGGER,{timestamp},{temperature},{unit},1,test-lane,test-carrier"
        for timestamp, temperature, unit in rows
    ]
    return (_CSV_HEADER + "\n".join(lines) + "\n").encode("utf-8")


def _post_csv(client: TestClient, token: str, body: bytes, *, filename: str = "readings.csv"):
    return client.post(
        "/uploads",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": (filename, body, "text/csv")},
    )


def _bind_gold_runner_to_test_connection(connection, monkeypatch):  # noqa: ANN001
    @contextmanager
    def test_session():
        with Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        ) as session:
            yield session

    @contextmanager
    def test_session_scope():
        with Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        ) as session:
            with session.begin():
                yield session

    monkeypatch.setattr(gold_runner, "get_session", test_session)
    monkeypatch.setattr(gold_runner, "session_scope", test_session_scope)
    monkeypatch.setattr(uploads_router, "run_gold", gold_runner.run_gold)


def _ensure_complete_global_quality(session: Session) -> None:
    for check_name in gold_runner._REQUIRED_GLOBAL_CHECKS:
        matching = session.scalars(
            select(DataQualityCheck).where(
                DataQualityCheck.shipment_id.is_(None),
                DataQualityCheck.check_name == check_name,
            )
        ).all()
        assert len(matching) <= 1
        if matching:
            matching[0].check_status = "PASS"
            matching[0].failed_records_count = 0
        else:
            session.add(
                DataQualityCheck(
                    shipment_id=None,
                    check_name=check_name,
                    check_status="PASS",
                    failed_records_count=0,
                    details={"test_fixture": True},
                )
            )
    session.flush()


def _seed_shipment_readings(
    session: Session,
    shipment_id: str,
    points: list[tuple[int, str]],
) -> None:
    for record_number, (minutes, temperature) in enumerate(points, start=1):
        digest = hashlib.sha256(f"seed:{shipment_id}:{record_number}".encode()).hexdigest()
        session.add(
            LoggerReading(
                shipment_id=shipment_id,
                recorded_at=datetime(2026, 1, 1, tzinfo=UTC)
                + timedelta(minutes=minutes),
                source_temperature=Decimal(temperature),
                source_unit="C",
                temperature_celsius=Decimal(temperature).quantize(Decimal("0.0001")),
                source_file_path="test-fixture/seed.csv",
                source_file_sha256=digest,
                source_record_number=record_number,
            )
        )
    session.flush()


def _ensure_shipment_gap_check(session: Session, shipment_id: str, count: int) -> None:
    session.add(
        DataQualityCheck(
            shipment_id=shipment_id,
            check_name="reading_gap_detection",
            check_status="PASS",
            failed_records_count=0,
            details={"gap_count": 0, "records_seen": count, "gaps": []},
        )
    )
    session.flush()


def test_upload_csv_persists_readings_and_original_bytes(upload_client) -> None:
    client, session, shipment_id, token = upload_client
    original = _csv(shipment_id, [("2026-01-01T00:00:00Z", "5.00", "C")])

    response = _post_csv(client, token, original, filename="original.csv")

    assert response.status_code == 201
    result = response.json()
    assert result["status"] == "PROCESSED"
    assert result["shipment_id"] == shipment_id
    assert result["original_filename"] == "original.csv"
    assert result["file_format"] == "csv"
    checksum = hashlib.sha256(original).hexdigest()
    assert result["sha256"] == checksum
    assert result["readings_inserted"] == 1
    reading = session.scalar(select(LoggerReading).where(LoggerReading.shipment_id == shipment_id))
    assert reading is not None
    assert reading.source_file_sha256 == checksum
    assert reading.source_record_number == 1
    stored = upload_service.BRONZE_UPLOAD_ROOT / upload_service._safe_shipment_directory(shipment_id) / f"{checksum}.csv"
    assert stored.read_bytes() == original


def test_upload_json_detects_shipment_from_generator_format(upload_client) -> None:
    client, session, shipment_id, token = upload_client
    payload = [
        {
            "shipment_id": shipment_id,
            "logger_id": "LOGGER",
            "timestamp": "2026-01-01T00:00:00Z",
            "temperature": 5.0,
            "unit": "C",
            "product_id": 1,
            "lane": "test-lane",
            "carrier": "test-carrier",
        }
    ]
    original = json.dumps(payload, separators=(",", ":")).encode()

    response = client.post(
        "/uploads",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("readings.json", original, "application/json")},
    )

    assert response.status_code == 201
    assert response.json()["shipment_id"] == shipment_id
    assert response.json()["file_format"] == "json"
    assert session.scalar(select(func.count(LoggerReading.reading_id)).where(LoggerReading.shipment_id == shipment_id)) == 1
    checksum = hashlib.sha256(original).hexdigest()
    stored = upload_service.BRONZE_UPLOAD_ROOT / upload_service._safe_shipment_directory(shipment_id) / f"{checksum}.json"
    assert stored.read_bytes() == original


def test_missing_or_invalid_shipment_id_is_rejected(upload_client) -> None:
    client, _, shipment_id, token = upload_client
    no_id = (_CSV_HEADER.replace("shipment_id,", "" ) + "LOGGER,2026-01-01T00:00:00Z,5,C,1,test-lane,test-carrier\n").encode()
    response = _post_csv(client, token, no_id)
    assert response.status_code == 422
    assert "shipment_id is required" in response.json()["detail"]

    invalid = client.post(
        "/uploads",
        headers={"Authorization": f"Bearer {token}"},
        data={"shipment_id": "   "},
        files={"file": ("readings.csv", _csv(shipment_id, [("2026-01-01T00:00:00Z", "5", "C")]), "text/csv")},
    )
    assert invalid.status_code == 422


def test_unknown_shipment_is_not_found(upload_client) -> None:
    client, _, shipment_id, token = upload_client
    response = client.post(
        "/uploads",
        headers={"Authorization": f"Bearer {token}"},
        data={"shipment_id": "MISSING-SHIPMENT"},
        files={"file": ("readings.csv", _csv("MISSING-SHIPMENT", [("2026-01-01T00:00:00Z", "5", "C")]), "text/csv")},
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("filename", "body", "expected"),
    [
        ("readings.txt", b"not supported", 415),
        ("empty.csv", b"", 422),
        ("broken.json", b"{not json", 422),
    ],
)
def test_unsupported_empty_and_malformed_files(upload_client, filename, body, expected):  # noqa: ANN001
    client, _, shipment_id, token = upload_client
    response = client.post(
        "/uploads",
        headers={"Authorization": f"Bearer {token}"},
        data={"shipment_id": shipment_id},
        files={"file": (filename, body)},
    )
    assert response.status_code == expected


def test_upload_size_limit(upload_client, monkeypatch) -> None:
    monkeypatch.setattr(upload_service, "MAX_UPLOAD_BYTES", 16)
    client, _, shipment_id, token = upload_client
    response = client.post(
        "/uploads",
        headers={"Authorization": f"Bearer {token}"},
        data={"shipment_id": shipment_id},
        files={"file": ("readings.csv", b"x" * 17, "text/csv")},
    )
    assert response.status_code == 413


def test_identical_upload_is_reported_as_duplicate_without_new_readings(upload_client) -> None:
    client, session, shipment_id, token = upload_client
    body = _csv(shipment_id, [("2026-01-01T00:00:00Z", "5", "C")])
    first = _post_csv(client, token, body)
    second = _post_csv(client, token, body)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["status"] == "DUPLICATE_UPLOAD"
    assert session.scalar(select(func.count(LoggerReading.reading_id)).where(LoggerReading.shipment_id == shipment_id)) == 1


def test_new_file_adds_readings_and_deduplicates_existing_timestamps(upload_client) -> None:
    client, session, shipment_id, token = upload_client
    existing = ("2026-01-01T00:00:00Z", "5", "C")
    first = _post_csv(client, token, _csv(shipment_id, [existing]))
    second = _post_csv(
        client,
        token,
        _csv(
            shipment_id,
            [existing, ("2026-01-01T00:05:00Z", "6", "C")],
        ),
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["readings_inserted"] == 1
    assert second.json()["exact_duplicate_readings"] == 1
    assert session.scalar(select(func.count(LoggerReading.reading_id)).where(LoggerReading.shipment_id == shipment_id)) == 2


def test_invalid_temperature_is_reported_as_processing_failure(upload_client) -> None:
    client, session, shipment_id, token = upload_client
    response = _post_csv(
        client,
        token,
        _csv(shipment_id, [("2026-01-01T00:00:00Z", "not-a-number", "C")]),
    )

    assert response.status_code == 422
    assert response.json()["status"] == "PROCESSING_FAILED"
    assert response.json()["invalid_records"] == 1
    assert session.scalar(select(func.count(LoggerReading.reading_id)).where(LoggerReading.shipment_id == shipment_id)) == 0
    assert session.scalar(
        select(func.count(DataQualityCheck.check_id)).where(
            DataQualityCheck.shipment_id == shipment_id,
            DataQualityCheck.check_name == "upload_readings_validation",
        )
    ) == 1


def test_upload_requires_authentication(upload_client) -> None:
    client, _, shipment_id, _ = upload_client
    response = client.post(
        "/uploads",
        data={"shipment_id": shipment_id},
        files={"file": ("readings.csv", _csv(shipment_id, [("2026-01-01T00:00:00Z", "5", "C")]))},
    )
    assert response.status_code == 401


def test_upload_route_is_exposed_as_multipart_openapi_operation(upload_client) -> None:
    client, _, _, _ = upload_client

    schema = client.get("/openapi.json").json()

    operation = schema["paths"]["/uploads"]["post"]
    assert "multipart/form-data" in operation["requestBody"]["content"]
    form_schema = operation["requestBody"]["content"]["multipart/form-data"]["schema"]
    if "$ref" in form_schema:
        schema_name = form_schema["$ref"].rsplit("/", maxsplit=1)[-1]
        form_schema = schema["components"]["schemas"][schema_name]
    assert set(form_schema["properties"]) == {
        "file",
        "shipment_id",
        "supersedes_upload_sha256",
    }
    assert operation["security"]


def test_processing_exception_returns_safe_failure_and_removes_uncommitted_object(
    upload_client, monkeypatch
) -> None:
    client, _, shipment_id, token = upload_client

    def fail_processing(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("database error with details that must not reach the client")

    monkeypatch.setattr(upload_service, "ingest_uploaded_readings", fail_processing)
    body = _csv(shipment_id, [("2026-01-01T00:00:00Z", "5", "C")])
    response = _post_csv(client, token, body)

    assert response.status_code == 500
    assert response.json()["status"] == "PROCESSING_FAILED"
    assert len(response.json()["sha256"]) == 64
    assert response.headers.get("X-Request-ID")
    assert "database error" not in response.text
    assert not list(upload_service.BRONZE_UPLOAD_ROOT.rglob("*.csv"))


def test_upload_recalculates_only_affected_shipment_and_duplicate_is_noop(
    upload_client, isolated_postgres_connection, monkeypatch
) -> None:
    client, session, shipment_id, token = upload_client
    _bind_gold_runner_to_test_connection(isolated_postgres_connection, monkeypatch)
    _ensure_complete_global_quality(session)

    other_id = f"UPL-{uuid4().hex[:20]}"
    other = Shipment(
        shipment_id=other_id,
        product_id=1,
        logger_id=f"LOG-{uuid4().hex[:20]}",
        lane="test-lane",
        carrier="test-carrier",
        origin="A",
        destination="B",
        dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
        delivery_time=None,
    )
    session.add(other)
    session.flush()
    _seed_shipment_readings(session, shipment_id, [(0, "9"), (5, "8")])
    _seed_shipment_readings(session, other_id, [(0, "9"), (5, "8")])
    _ensure_shipment_gap_check(session, shipment_id, 2)
    _ensure_shipment_gap_check(session, other_id, 2)
    assert gold_runner.run_gold((shipment_id, other_id)).shipments_processed == 2

    session.expire_all()
    other_summary_before = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == other_id
        )
    )
    other_excursions_before = session.scalars(
        select(Excursion).where(Excursion.shipment_id == other_id)
    ).all()
    assert other_summary_before is not None
    assert len(other_excursions_before) == 1
    other_summary_id = other_summary_before.summary_id
    other_excursion_id = other_excursions_before[0].excursion_id
    before_target_excursions = session.scalars(
        select(Excursion).where(Excursion.shipment_id == shipment_id)
    ).all()
    assert len(before_target_excursions) == 1
    before_target_summary = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    assert before_target_summary is not None
    before_target_summary_id = before_target_summary.summary_id
    before_target_excursion_id = before_target_excursions[0].excursion_id
    before_target_start = before_target_excursions[0].start_time
    before_target_end = before_target_excursions[0].end_time

    actual_run = gold_runner.run_gold
    calls: list[tuple[str, ...]] = []

    def track_run(requested: tuple[str, ...]) -> GoldRunReport:
        calls.append(requested)
        return actual_run(requested)

    monkeypatch.setattr(uploads_router, "run_gold", track_run)
    body = _csv(shipment_id, [("2026-01-01T00:10:00Z", "8", "C")])
    response = _post_csv(client, token, body)

    assert response.status_code == 201
    assert response.json()["silver_status"] == "PROCESSED"
    assert response.json()["gold_status"] == "PROCESSED"
    assert calls == [(shipment_id,)]
    session.expire_all()
    assert session.scalar(
        select(func.count(LoggerReading.reading_id)).where(
            LoggerReading.shipment_id == shipment_id
        )
    ) == 3
    target_summary = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    target_excursions = session.scalars(
        select(Excursion).where(Excursion.shipment_id == shipment_id)
    ).all()
    assert target_summary is not None
    assert target_summary.total_readings == 3
    assert target_summary.summary_id != before_target_summary_id
    assert target_summary.excursion_count == 1
    assert len(target_excursions) == 1
    assert target_excursions[0].excursion_id != before_target_excursion_id
    assert target_excursions[0].start_time == before_target_start
    assert target_excursions[0].end_time == before_target_end
    target_summary_id_after_upload = target_summary.summary_id
    target_excursion_id_after_upload = target_excursions[0].excursion_id

    duplicate = _post_csv(client, token, body)
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "DUPLICATE_UPLOAD"
    assert duplicate.json()["gold_status"] == "NOT_RUN"
    assert calls == [(shipment_id,)]
    session.expire_all()
    assert session.scalar(
        select(func.count(LoggerReading.reading_id)).where(
            LoggerReading.shipment_id == shipment_id
        )
    ) == 3
    assert session.scalar(
        select(ShipmentExcursionSummary.summary_id).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    ) == target_summary_id_after_upload
    assert session.scalar(
        select(Excursion.excursion_id).where(Excursion.shipment_id == shipment_id)
    ) == target_excursion_id_after_upload
    assert session.scalar(
        select(ShipmentExcursionSummary.summary_id).where(
            ShipmentExcursionSummary.shipment_id == other_id
        )
    ) == other_summary_id
    assert session.scalar(
        select(Excursion.excursion_id).where(Excursion.shipment_id == other_id)
    ) == other_excursion_id


def test_partial_upload_then_explicit_correction_resolves_dq_history(
    upload_client, isolated_postgres_connection, monkeypatch
) -> None:
    client, session, shipment_id, token = upload_client
    _bind_gold_runner_to_test_connection(isolated_postgres_connection, monkeypatch)
    _ensure_complete_global_quality(session)

    initial_body = _csv(
        shipment_id,
        [
            ("2026-01-01T00:00:00Z", "5", "C"),
            ("2026-01-01T00:05:00Z", "invalid", "C"),
        ],
    )
    initial = _post_csv(client, token, initial_body)
    assert initial.status_code == 422
    assert initial.json()["silver_status"] == "PARTIAL"
    assert initial.json()["gold_status"] == "PROCESSED"
    assert initial.json()["readings_inserted"] == 1
    assert initial.json()["invalid_records"] == 1
    failed_checksum = hashlib.sha256(initial_body).hexdigest()
    failed_check = session.scalar(
        select(DataQualityCheck).where(
            DataQualityCheck.shipment_id == shipment_id,
            DataQualityCheck.check_name == "upload_readings_validation",
            DataQualityCheck.details["source_file_sha256"].as_string() == failed_checksum,
        )
    )
    assert failed_check is not None and failed_check.check_status == "FAIL"
    assert session.scalar(
        select(ShipmentExcursionSummary.product_rule_status).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    ) == "NOT_EVALUATED"

    correction_body = _csv(
        shipment_id,
        [("2026-01-01T00:05:00Z", "5", "C")],
    )
    correction = client.post(
        "/uploads",
        headers={"Authorization": f"Bearer {token}"},
        data={"supersedes_upload_sha256": failed_checksum},
        files={"file": ("corrected.csv", correction_body, "text/csv")},
    )

    assert correction.status_code == 201
    assert correction.json()["status"] == "PROCESSED"
    assert correction.json()["resolved_quality_findings"] == 1
    assert session.scalar(
        select(func.count(LoggerReading.reading_id)).where(
            LoggerReading.shipment_id == shipment_id
        )
    ) == 2
    session.expire_all()
    old_check = session.scalar(
        select(DataQualityCheck).where(
            DataQualityCheck.shipment_id == shipment_id,
            DataQualityCheck.check_name == "upload_readings_validation",
            DataQualityCheck.details["source_file_sha256"].as_string() == failed_checksum,
        )
    )
    assert old_check is not None
    assert old_check.check_status == "FAIL"
    resolution = old_check.details["resolution"]
    assert resolution["resolution_type"] == "explicit_superseding_upload"
    assert session.scalar(
        select(ShipmentExcursionSummary.product_rule_status).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    ) == "PASS"
    checks = session.scalars(
        select(DataQualityCheck).where(
            (DataQualityCheck.shipment_id.is_(None))
            | (DataQualityCheck.shipment_id == shipment_id)
        )
    ).all()
    coverage = gold_runner._silver_coverage(checks, shipment_id, 2)
    assert coverage.silver_quality_complete is True


def test_gold_failure_keeps_committed_silver_and_previous_gold(
    upload_client, isolated_postgres_connection, monkeypatch
) -> None:
    client, session, shipment_id, token = upload_client
    _bind_gold_runner_to_test_connection(isolated_postgres_connection, monkeypatch)
    _ensure_complete_global_quality(session)
    _seed_shipment_readings(session, shipment_id, [(0, "9"), (5, "8")])
    _ensure_shipment_gap_check(session, shipment_id, 2)
    assert gold_runner.run_gold((shipment_id,)).shipments_processed == 1
    session.expire_all()
    before_summary = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    before_excursion = session.scalar(
        select(Excursion).where(Excursion.shipment_id == shipment_id)
    )
    assert before_summary is not None and before_excursion is not None
    summary_id = before_summary.summary_id
    excursion_id = before_excursion.excursion_id

    def fail_gold_persistence(session: Session, requested_shipment_id: str, *args, **kwargs):
        assert requested_shipment_id == shipment_id
        session.execute(
            delete(Excursion).where(Excursion.shipment_id == requested_shipment_id)
        )
        raise RuntimeError("synthetic Gold transaction failure")

    monkeypatch.setattr(
        gold_runner, "persist_shipment_gold", fail_gold_persistence
    )
    response = _post_csv(
        client,
        token,
        _csv(shipment_id, [("2026-01-01T00:10:00Z", "8", "C")]),
    )

    assert response.status_code == 503
    assert response.json()["status"] == "GOLD_FAILED"
    assert response.json()["silver_status"] == "PROCESSED"
    assert response.json()["gold_status"] == "FAILED"
    session.expire_all()
    assert session.scalar(
        select(func.count(LoggerReading.reading_id)).where(
            LoggerReading.shipment_id == shipment_id
        )
    ) == 3
    assert session.scalar(
        select(ShipmentExcursionSummary.summary_id).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    ) == summary_id
    assert session.scalar(
        select(Excursion.excursion_id).where(Excursion.shipment_id == shipment_id)
    ) == excursion_id


def test_gold_runner_zero_processed_is_reported_as_failure(upload_client, monkeypatch) -> None:
    client, session, shipment_id, token = upload_client
    monkeypatch.setattr(
        uploads_router,
        "run_gold",
        lambda requested: GoldRunReport(shipments_processed=0),
    )
    response = _post_csv(
        client,
        token,
        _csv(shipment_id, [("2026-01-01T00:00:00Z", "5", "C")]),
    )

    assert response.status_code == 503
    assert response.json()["status"] == "GOLD_FAILED"
    assert response.json()["silver_status"] == "PROCESSED"
    assert session.scalar(
        select(func.count(LoggerReading.reading_id)).where(
            LoggerReading.shipment_id == shipment_id
        )
    ) == 1
