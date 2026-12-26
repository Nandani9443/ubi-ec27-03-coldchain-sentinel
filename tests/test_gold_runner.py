"""Coverage integration for shipment-level Silver upload quality checks."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from coldchain_sentinel.agent.tools import get_excursion_metrics
from coldchain_sentinel.database.models import (
    DataQualityCheck,
    LoggerReading,
    Product,
    Shipment,
    ShipmentExcursionSummary,
    Excursion,
)
from coldchain_sentinel.pipeline import gold_runner
from coldchain_sentinel.pipeline.gold_runner import _REQUIRED_GLOBAL_CHECKS, _silver_coverage
from coldchain_sentinel.product_stability import load_product_stability_rules


def _check(name: str, status: str, shipment_id: str | None = None, details=None):
    return DataQualityCheck(
        shipment_id=shipment_id,
        check_name=name,
        check_status=status,
        failed_records_count=0,
        details=details or {},
    )


def _complete_checks(shipment_id: str) -> list[DataQualityCheck]:
    checks = [_check(name, "PASS") for name in sorted(_REQUIRED_GLOBAL_CHECKS)]
    checks.append(
        _check(
            "reading_gap_detection",
            "PASS",
            shipment_id,
            {"gap_count": 0},
        )
    )
    return checks


def test_upload_validation_failure_makes_shipment_coverage_incomplete() -> None:
    shipment_id = "SHP-UPLOAD-COVERAGE"
    checks = _complete_checks(shipment_id)
    checks.append(_check("upload_readings_validation", "FAIL", shipment_id))

    coverage = _silver_coverage(checks, shipment_id, 3)

    assert coverage.silver_quality_complete is False


def test_passed_upload_quality_does_not_block_complete_coverage() -> None:
    shipment_id = "SHP-UPLOAD-COVERAGE"
    checks = _complete_checks(shipment_id)
    checks.append(_check("upload_readings_validation", "PASS", shipment_id))

    coverage = _silver_coverage(checks, shipment_id, 3)

    assert coverage.silver_quality_complete is True


def test_explicitly_resolved_upload_failure_requires_matching_later_pass() -> None:
    shipment_id = "SHP-UPLOAD-COVERAGE"
    old_checksum = "a" * 64
    correcting_checksum = "b" * 64
    checks = _complete_checks(shipment_id)
    checks.extend(
        [
            _check(
                "upload_readings_validation",
                "FAIL",
                shipment_id,
                {
                    "source_file_sha256": old_checksum,
                    "resolution": {
                        "resolved_by_upload_sha256": correcting_checksum,
                        "resolution_type": "explicit_superseding_upload",
                    },
                },
            ),
            _check(
                "upload_readings_validation",
                "PASS",
                shipment_id,
                {
                    "source_file_sha256": correcting_checksum,
                    "supersedes_upload_sha256": old_checksum,
                },
            ),
        ]
    )

    assert _silver_coverage(checks, shipment_id, 3).silver_quality_complete is True

    checks[-1].details["supersedes_upload_sha256"] = "c" * 64
    assert _silver_coverage(checks, shipment_id, 3).silver_quality_complete is False


def test_run_gold_rejects_a_requested_shipment_that_was_not_found(monkeypatch) -> None:
    class EmptySession:
        def scalars(self, statement):  # noqa: ANN001
            return iter(())

    @contextmanager
    def empty_session():
        yield EmptySession()

    monkeypatch.setattr(gold_runner, "get_session", empty_session)

    with pytest.raises(ValueError, match="Unknown shipment ID"):
        gold_runner.run_gold(("SHP-MISSING",))


def test_single_shipment_gold_persists_reasons_and_mkt_scope_for_agent(
    isolated_postgres_connection, monkeypatch
) -> None:
    """Run G2-G5 and persistence inside the fixture's rollback-only transaction."""
    connection = isolated_postgres_connection
    table_names = set(inspect(connection).get_table_names())
    if not {"excursions", "shipment_excursion_summary", "logger_readings", "products"}.issubset(
        table_names
    ):
        pytest.fail("Isolated test database is missing the migrated Gold/Silver schema")
    summary_columns = {
        column["name"]
        for column in inspect(connection).get_columns("shipment_excursion_summary")
    }
    if not {"evaluation_reasons", "mkt_scope"}.issubset(summary_columns):
        pytest.fail("Isolated test database must be migrated through the current Alembic head")

    suffix = uuid4().hex[:12]
    shipment_id = f"GOLD-E2E-{suffix}"
    rule = load_product_stability_rules().products[0]
    base = datetime(2026, 12, 21, tzinfo=UTC)
    source_checksum = sha256(shipment_id.encode("utf-8")).hexdigest()
    with Session(bind=connection, join_transaction_mode="create_savepoint") as seed:
        with seed.begin():
            product = seed.get(Product, rule.product_id)
            if product is None:
                product = Product(
                    product_id=rule.product_id,
                    product_name=rule.product_name,
                    min_temperature_c=rule.normal_minimum_c.value,
                    max_temperature_c=rule.normal_maximum_c.value,
                    description="Synthetic configured product for rollback-safe Gold test",
                )
                seed.add(product)
            seed.add(
                Shipment(
                    shipment_id=shipment_id,
                    product_id=rule.product_id,
                    logger_id=f"E2E-{suffix}",
                    lane="test-lane",
                    carrier="test-carrier",
                    origin="test-origin",
                    destination="test-destination",
                    dispatch_time=base,
                    delivery_time=base + timedelta(minutes=5),
                )
            )
            for index, temperature in enumerate((Decimal("5"), Decimal("6")), 1):
                seed.add(
                    LoggerReading(
                        shipment_id=shipment_id,
                        recorded_at=base + timedelta(minutes=(index - 1) * 5),
                        source_temperature=temperature,
                        source_unit="C",
                        temperature_celsius=temperature,
                        source_file_path=f"test-fixture/{shipment_id}.csv",
                        source_file_sha256=source_checksum,
                        source_record_number=index,
                    )
                )

            existing_global_names = set(
                seed.scalars(
                    select(DataQualityCheck.check_name).where(
                        DataQualityCheck.shipment_id.is_(None)
                    )
                )
            )
            for check_name in _REQUIRED_GLOBAL_CHECKS - existing_global_names:
                seed.add(
                    DataQualityCheck(
                        shipment_id=None,
                        check_name=check_name,
                        check_status="PASS",
                        failed_records_count=0,
                        details={},
                    )
                )
            seed.add(
                DataQualityCheck(
                    shipment_id=shipment_id,
                    check_name="reading_gap_detection",
                    check_status="PASS",
                    failed_records_count=0,
                    details={
                        "gap_count": 0,
                        "gaps": [],
                        "records_seen": 2,
                        "dataset_fingerprint": source_checksum,
                    },
                )
            )

    with Session(bind=connection, join_transaction_mode="create_savepoint") as check_session:
        global_checks = list(
            check_session.scalars(
                select(DataQualityCheck).where(DataQualityCheck.shipment_id.is_(None))
            )
        )
    assert all(
        sum(check.check_name == name for check in global_checks) == 1
        and next(check for check in global_checks if check.check_name == name).check_status == "PASS"
        for name in _REQUIRED_GLOBAL_CHECKS
    )

    captured: dict[str, object] = {}
    original_evaluate = gold_runner.evaluate_product_rules
    original_mkt = gold_runner.calculate_shipment_mkt

    def capture_evaluation(*args, **kwargs):
        result = original_evaluate(*args, **kwargs)
        captured["evaluation"] = result
        return result

    def capture_mkt(*args, **kwargs):
        result = original_mkt(*args, **kwargs)
        captured["mkt"] = result
        return result

    monkeypatch.setattr(gold_runner, "evaluate_product_rules", capture_evaluation)
    monkeypatch.setattr(gold_runner, "calculate_shipment_mkt", capture_mkt)

    @contextmanager
    def fixture_get_session():
        with Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        ) as db_session:
            yield db_session

    @contextmanager
    def fixture_session_scope():
        with fixture_get_session() as db_session:
            with db_session.begin():
                yield db_session

    monkeypatch.setattr(gold_runner, "get_session", fixture_get_session)
    monkeypatch.setattr(gold_runner, "session_scope", fixture_session_scope)

    report = gold_runner.run_gold((shipment_id,))
    assert report.shipments_processed == 1
    expected_reasons = [
        {"code": reason.code, "explanation": reason.explanation}
        for reason in captured["evaluation"].reasons
    ]
    with fixture_get_session() as verify:
        summary = verify.scalar(
            select(ShipmentExcursionSummary).where(
                ShipmentExcursionSummary.shipment_id == shipment_id
            )
        )
        assert summary is not None
        assert summary.evaluation_reasons == expected_reasons
        assert summary.mkt_scope == captured["mkt"].scope.value
        assert summary.mkt_celsius == captured["mkt"].mkt_celsius
        if summary.mkt_scope == "NOT_EVALUATED":
            assert summary.mkt_celsius is None
        else:
            assert summary.mkt_celsius is not None
        excursion_count = verify.scalar(
            select(func.count(Excursion.excursion_id)).where(
                Excursion.shipment_id == shipment_id
            )
        )
        summary_count = verify.scalar(
            select(func.count(ShipmentExcursionSummary.summary_id)).where(
                ShipmentExcursionSummary.shipment_id == shipment_id
            )
        )
        assert summary_count == 1

        # Agent evidence reads persisted Gold rows only. Guard all calculation
        # entry points during this call, then restore them before the intentional
        # Gold rerun below.
        def forbidden_gold_calculation(*_args, **_kwargs):
            pytest.fail("Agent tools must not recalculate Gold")

        with monkeypatch.context() as no_gold_calculation:
            for calculation_name in (
                "detect_shipment_excursions",
                "calculate_exposure",
                "calculate_shipment_mkt",
                "evaluate_product_rules",
            ):
                no_gold_calculation.setattr(
                    gold_runner, calculation_name, forbidden_gold_calculation
                )
            metrics = get_excursion_metrics(shipment_id, verify)
        assert metrics.evaluation_reasons == tuple(expected_reasons)
        assert metrics.evaluation_reasons_available is True
        assert metrics.mkt_scope == summary.mkt_scope
        assert metrics.mkt_scope_available is True

    rerun = gold_runner.run_gold((shipment_id,))
    assert rerun.shipments_processed == 1
    with fixture_get_session() as verify:
        assert verify.scalar(
            select(func.count(ShipmentExcursionSummary.summary_id)).where(
                ShipmentExcursionSummary.shipment_id == shipment_id
            )
        ) == 1
        assert verify.scalar(
            select(func.count(Excursion.excursion_id)).where(
                Excursion.shipment_id == shipment_id
            )
        ) == excursion_count
