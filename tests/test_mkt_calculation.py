"""Focused tests for Gold G4 Mean Kinetic Temperature calculations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from coldchain_sentinel.database.models import LoggerReading
from coldchain_sentinel.pipeline.exposure_calculation import ShipmentCoverage
from coldchain_sentinel.pipeline.mkt_calculation import (
    MKTCalculationStatus,
    MKTResultScope,
    calculate_shipment_mkt,
)

_BASE = datetime(2026, 12, 1, tzinfo=UTC)
_SHIPMENT = "SHIP-1"


def _reading(minute: int, temperature_c: str, *, shipment_id: str = _SHIPMENT):
    return LoggerReading(
        reading_id=minute + 1,
        shipment_id=shipment_id,
        recorded_at=_BASE + timedelta(minutes=minute),
        temperature_celsius=Decimal(temperature_c),
    )


def _coverage(
    reading_count: int,
    *,
    shipment_id: str | None = _SHIPMENT,
    gaps: int | None = 0,
    quality_complete: bool | None = True,
) -> ShipmentCoverage:
    return ShipmentCoverage(
        shipment_id=shipment_id,
        valid_reading_count=reading_count,
        silver_gap_count=gaps,
        silver_quality_complete=quality_complete,
    )


def test_constant_temperature_returns_same_mkt_in_celsius() -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "5"), _reading(5, "5"), _reading(10, "5")],
        _coverage(3),
    )

    assert result.status is MKTCalculationStatus.CALCULATED
    assert result.scope is MKTResultScope.COMPLETE_SHIPMENT
    assert result.coverage_complete is True
    assert result.mkt_celsius is not None
    assert abs(result.mkt_celsius - Decimal("5")) < Decimal("1e-45")
    assert result.display_mkt_celsius == Decimal("5.00")
    assert result.weighted_interval_count == 2


def test_varying_temperatures_use_duration_weighted_arrhenius_mkt() -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "10"), _reading(5, "20"), _reading(15, "50")],
        _coverage(3),
    )

    assert result.mkt_celsius == Decimal(
        "17.73342961875471023846826732843301531527065609072"
    )
    assert result.display_mkt_celsius == Decimal("17.73")
    assert result.scope is MKTResultScope.COMPLETE_SHIPMENT


def test_celsius_to_kelvin_conversion_is_applied() -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "-10"), _reading(5, "-10")], _coverage(2)
    )

    assert result.mkt_celsius is not None
    assert abs(result.mkt_celsius - Decimal("-10")) < Decimal("1e-45")


def test_exactly_15_minute_interval_is_included() -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "7"), _reading(15, "30")], _coverage(2)
    )

    assert result.weighted_interval_count == 1
    assert result.mkt_celsius is not None
    assert abs(result.mkt_celsius - Decimal("7")) < Decimal("1e-45")
    assert result.coverage_complete is True


def test_interval_greater_than_15_minutes_is_excluded() -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "5"), _reading(16, "30"), _reading(21, "40")],
        _coverage(3, gaps=1),
    )

    assert result.weighted_interval_count == 1
    assert result.mkt_celsius is not None
    assert abs(result.mkt_celsius - Decimal("30")) < Decimal("1e-45")
    assert result.coverage_complete is False
    assert result.scope is MKTResultScope.OBSERVED_ONLY


def test_multiple_gaps_exclude_gap_intervals_without_interpolation() -> None:
    readings = [
        _reading(0, "1"),
        _reading(20, "10"),
        _reading(25, "20"),
        _reading(50, "30"),
        _reading(55, "40"),
    ]
    result = calculate_shipment_mkt(readings, _coverage(5, gaps=2))
    comparison = calculate_shipment_mkt(
        [_reading(0, "10"), _reading(5, "30"), _reading(10, "50")],
        _coverage(3),
    )

    assert result.weighted_interval_count == 2
    assert result.mkt_celsius == comparison.mkt_celsius
    assert result.scope is MKTResultScope.OBSERVED_ONLY
    assert result.coverage_complete is False


def test_final_reading_receives_no_forward_weight() -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "10"), _reading(5, "20")], _coverage(2)
    )

    assert result.weighted_interval_count == 1
    assert result.mkt_celsius is not None
    assert abs(result.mkt_celsius - Decimal("10")) < Decimal("1e-45")


def test_empty_single_and_all_gap_readings_are_not_evaluated() -> None:
    empty = calculate_shipment_mkt([], shipment_id=_SHIPMENT)
    single = calculate_shipment_mkt([_reading(0, "5")])
    all_gaps = calculate_shipment_mkt(
        [_reading(0, "5"), _reading(20, "10")], _coverage(2, gaps=1)
    )

    for result in (empty, single, all_gaps):
        assert result.status is MKTCalculationStatus.NOT_EVALUATED
        assert result.scope is MKTResultScope.NOT_EVALUATED
        assert result.mkt_celsius is None
        assert result.display_mkt_celsius is None
        assert result.coverage_complete is False


def test_missing_coverage_returns_observed_only_mkt() -> None:
    result = calculate_shipment_mkt([_reading(0, "5"), _reading(5, "10")])

    assert result.status is MKTCalculationStatus.CALCULATED
    assert result.mkt_celsius is not None
    assert result.scope is MKTResultScope.OBSERVED_ONLY
    assert result.coverage_complete is False


@pytest.mark.parametrize(
    "coverage",
    [
        _coverage(2, gaps=None),
        _coverage(2, quality_complete=None),
        _coverage(2, quality_complete=False),
        _coverage(2, gaps=1),
        _coverage(2, shipment_id=None),
        ShipmentCoverage(
            shipment_id=_SHIPMENT,
            valid_reading_count=None,
            silver_gap_count=0,
            silver_quality_complete=True,
        ),
    ],
)
def test_incomplete_coverage_never_claims_complete_shipment_mkt(
    coverage: ShipmentCoverage,
) -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "5"), _reading(5, "10")], coverage
    )

    assert result.status is MKTCalculationStatus.CALCULATED
    assert result.mkt_celsius is not None
    assert result.coverage_complete is False
    assert result.scope is MKTResultScope.OBSERVED_ONLY


def test_zero_valid_reading_coverage_is_not_complete() -> None:
    result = calculate_shipment_mkt(
        [], _coverage(0), shipment_id=_SHIPMENT
    )

    assert result.status is MKTCalculationStatus.NOT_EVALUATED
    assert result.coverage_complete is False


def test_coverage_shipment_id_must_match_readings() -> None:
    with pytest.raises(ValueError, match="coverage.shipment_id does not match"):
        calculate_shipment_mkt(
            [_reading(0, "5"), _reading(5, "10")],
            _coverage(2, shipment_id="SHIP-OTHER"),
        )


def test_expected_shipment_id_and_coverage_must_match_for_empty_input() -> None:
    with pytest.raises(ValueError, match="coverage.shipment_id does not match"):
        calculate_shipment_mkt(
            [], _coverage(0, shipment_id="SHIP-OTHER"), shipment_id=_SHIPMENT
        )


def test_coverage_reading_count_must_match_input() -> None:
    with pytest.raises(ValueError, match="valid_reading_count does not match"):
        calculate_shipment_mkt(
            [_reading(0, "5"), _reading(5, "10")], _coverage(1)
        )


def test_display_uses_round_half_up_and_preserves_unrounded_value() -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "1.005"), _reading(5, "1.005")], _coverage(2)
    )

    assert result.mkt_celsius == Decimal("1.005")
    assert result.display_mkt_celsius == Decimal("1.01")
    assert result.mkt_celsius != result.display_mkt_celsius


def test_readings_must_be_ordered_timezone_aware_and_valid_decimals() -> None:
    with pytest.raises(ValueError, match="strictly increasing"):
        calculate_shipment_mkt([_reading(5, "5"), _reading(0, "10")])

    naive = LoggerReading(
        reading_id=1,
        shipment_id=_SHIPMENT,
        recorded_at=datetime(2026, 12, 1),
        temperature_celsius=Decimal("5"),
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        calculate_shipment_mkt([naive])

    invalid_temperature = LoggerReading(
        reading_id=2,
        shipment_id=_SHIPMENT,
        recorded_at=_BASE,
        temperature_celsius=Decimal("NaN"),
    )
    with pytest.raises(ValueError, match="finite Decimal"):
        calculate_shipment_mkt([invalid_temperature])


def test_readings_must_belong_to_one_shipment_and_match_expected_id() -> None:
    with pytest.raises(ValueError, match="single shipment"):
        calculate_shipment_mkt(
            [_reading(0, "5"), _reading(5, "10", shipment_id="SHIP-2")]
        )

    with pytest.raises(ValueError, match="single shipment"):
        calculate_shipment_mkt([_reading(0, "5")], shipment_id="SHIP-OTHER")


def test_mkt_result_does_not_make_a_qa_disposition() -> None:
    result = calculate_shipment_mkt(
        [_reading(0, "5"), _reading(5, "10")], _coverage(2)
    )

    assert not hasattr(result, "disposition")
