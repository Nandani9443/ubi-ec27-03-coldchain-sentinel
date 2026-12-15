"""Coverage integration for shipment-level Silver upload quality checks."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from coldchain_sentinel.database.models import DataQualityCheck
from coldchain_sentinel.pipeline import gold_runner
from coldchain_sentinel.pipeline.gold_runner import _REQUIRED_GLOBAL_CHECKS, _silver_coverage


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
