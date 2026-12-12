"""Pure Arrhenius-based Mean Kinetic Temperature calculations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
from enum import StrEnum
from typing import Iterable

from coldchain_sentinel.database.models import LoggerReading
from coldchain_sentinel.pipeline.exposure_calculation import ShipmentCoverage

_ACTIVATION_ENERGY_KJ_PER_MOL = Decimal("83.144")
_GAS_CONSTANT_KJ_PER_MOL_K = Decimal("0.0083144")
_CELSIUS_ZERO_K = Decimal("273.15")
_MAX_WEIGHTED_INTERVAL = timedelta(minutes=15)
_MICROSECONDS_PER_SECOND = 1_000_000
_DISPLAY_QUANTUM_C = Decimal("0.01")
_DECIMAL_PRECISION = 50


class MKTCalculationStatus(StrEnum):
    CALCULATED = "CALCULATED"
    NOT_EVALUATED = "NOT_EVALUATED"


class MKTResultScope(StrEnum):
    COMPLETE_SHIPMENT = "COMPLETE_SHIPMENT"
    OBSERVED_ONLY = "OBSERVED_ONLY"
    NOT_EVALUATED = "NOT_EVALUATED"


@dataclass(frozen=True, slots=True)
class MKTCalculationResult:
    """MKT result; observed-only values are never labeled complete shipment MKT."""

    shipment_id: str | None
    reading_count: int
    weighted_interval_count: int
    status: MKTCalculationStatus
    scope: MKTResultScope
    coverage_complete: bool
    mkt_celsius: Decimal | None
    display_mkt_celsius: Decimal | None


def _utc_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("reading timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _duration_microseconds(value: timedelta) -> int:
    return (
        (value.days * 86_400 + value.seconds) * _MICROSECONDS_PER_SECOND
        + value.microseconds
    )


def _validate_coverage(
    coverage: ShipmentCoverage | None,
    *,
    shipment_id: str | None,
    reading_count: int,
) -> bool:
    """Validate matching coverage metadata and return its completeness state."""
    if coverage is None:
        return False

    if coverage.shipment_id is not None and (
        not isinstance(coverage.shipment_id, str) or not coverage.shipment_id
    ):
        raise ValueError("coverage.shipment_id must be a non-empty string or None")
    if coverage.shipment_id is not None and coverage.shipment_id != shipment_id:
        raise ValueError("coverage.shipment_id does not match the MKT shipment")

    if coverage.valid_reading_count is not None and (
        isinstance(coverage.valid_reading_count, bool)
        or not isinstance(coverage.valid_reading_count, int)
        or coverage.valid_reading_count < 0
    ):
        raise ValueError(
            "coverage.valid_reading_count must be a non-negative integer or None"
        )
    if (
        coverage.valid_reading_count is not None
        and coverage.valid_reading_count != reading_count
    ):
        raise ValueError(
            "coverage.valid_reading_count does not match the MKT reading count"
        )
    if coverage.silver_gap_count is not None and (
        isinstance(coverage.silver_gap_count, bool)
        or not isinstance(coverage.silver_gap_count, int)
        or coverage.silver_gap_count < 0
    ):
        raise ValueError("coverage.silver_gap_count must be a non-negative integer or None")
    if coverage.silver_quality_complete is not None and not isinstance(
        coverage.silver_quality_complete, bool
    ):
        raise ValueError("coverage.silver_quality_complete must be a boolean or None")

    return (
        shipment_id is not None
        and coverage.shipment_id == shipment_id
        and reading_count > 0
        and coverage.valid_reading_count == reading_count
        and coverage.silver_gap_count == 0
        and coverage.silver_quality_complete is True
    )


def calculate_shipment_mkt(
    readings: Iterable[LoggerReading],
    coverage: ShipmentCoverage | None = None,
    *,
    shipment_id: str | None = None,
) -> MKTCalculationResult:
    """Calculate MKT from ordered readings using piecewise-constant time weights.

    Each reading contributes its temperature for the interval up to the next reading
    when that interval is at most 15 minutes. Longer intervals are excluded without
    interpolation. The final reading has no forward weight. Coverage must describe
    the same Silver snapshot as the readings; matching IDs and counts alone do not
    prove dataset identity.
    """
    if shipment_id is not None and (not isinstance(shipment_id, str) or not shipment_id):
        raise ValueError("shipment_id must be a non-empty string or None")

    total_reading_count = 0
    result_shipment_id = shipment_id
    previous_timestamp: datetime | None = None
    previous_temperature: Decimal | None = None
    weighted_exponential_sum = Decimal(0)
    total_weight = Decimal(0)
    weighted_interval_count = 0
    has_reading_gap = False

    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        for reading in readings:
            current_shipment_id = reading.shipment_id
            if not isinstance(current_shipment_id, str) or not current_shipment_id:
                raise ValueError("reading shipment_id must be a non-empty string")
            if result_shipment_id is None:
                result_shipment_id = current_shipment_id
            elif current_shipment_id != result_shipment_id:
                raise ValueError("readings must belong to a single shipment")

            timestamp = _utc_timestamp(reading.recorded_at)
            temperature_c = reading.temperature_celsius
            if not isinstance(temperature_c, Decimal) or not temperature_c.is_finite():
                raise ValueError("reading temperatures must be finite Decimal values")
            temperature_k = temperature_c + _CELSIUS_ZERO_K
            if temperature_k <= 0:
                raise ValueError("reading temperature must be above absolute zero")

            total_reading_count += 1
            if previous_timestamp is not None and previous_temperature is not None:
                interval = timestamp - previous_timestamp
                if interval <= timedelta(0):
                    raise ValueError("readings must have strictly increasing timestamps")
                if interval > _MAX_WEIGHTED_INTERVAL:
                    has_reading_gap = True
                else:
                    weight = Decimal(_duration_microseconds(interval))
                    exponent = -_ACTIVATION_ENERGY_KJ_PER_MOL / (
                        _GAS_CONSTANT_KJ_PER_MOL_K
                        * (previous_temperature + _CELSIUS_ZERO_K)
                    )
                    weighted_exponential_sum += weight * exponent.exp()
                    total_weight += weight
                    weighted_interval_count += 1

            previous_timestamp = timestamp
            previous_temperature = temperature_c

        coverage_complete = _validate_coverage(
            coverage,
            shipment_id=result_shipment_id,
            reading_count=total_reading_count,
        ) and not has_reading_gap

        if total_weight == 0:
            return MKTCalculationResult(
                shipment_id=result_shipment_id,
                reading_count=total_reading_count,
                weighted_interval_count=weighted_interval_count,
                status=MKTCalculationStatus.NOT_EVALUATED,
                scope=MKTResultScope.NOT_EVALUATED,
                coverage_complete=False,
                mkt_celsius=None,
                display_mkt_celsius=None,
            )

        mean_arrhenius_term = weighted_exponential_sum / total_weight
        mkt_kelvin = (
            -_ACTIVATION_ENERGY_KJ_PER_MOL / _GAS_CONSTANT_KJ_PER_MOL_K
        ) / mean_arrhenius_term.ln()
        mkt_celsius = mkt_kelvin - _CELSIUS_ZERO_K
        display_mkt_celsius = mkt_celsius.quantize(
            _DISPLAY_QUANTUM_C, rounding=ROUND_HALF_UP
        )

    return MKTCalculationResult(
        shipment_id=result_shipment_id,
        reading_count=total_reading_count,
        weighted_interval_count=weighted_interval_count,
        status=MKTCalculationStatus.CALCULATED,
        scope=(
            MKTResultScope.COMPLETE_SHIPMENT
            if coverage_complete
            else MKTResultScope.OBSERVED_ONLY
        ),
        coverage_complete=coverage_complete,
        mkt_celsius=mkt_celsius,
        display_mkt_celsius=display_mkt_celsius,
    )
