"""Focused tests for Gold G3 duration and exposure calculations."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from coldchain_sentinel.database.models import LoggerReading
from coldchain_sentinel.pipeline.excursion_detection import (
    EpisodeStatus,
    detect_shipment_excursions,
)
from coldchain_sentinel.pipeline.exposure_calculation import (
    LimitComparisonStatus,
    ShipmentCoverage,
    calculate_exposure,
    compare_duration_to_limit,
)
from coldchain_sentinel.product_stability import (
    DurationLimit,
    load_product_stability_rules,
)

_RULES = load_product_stability_rules()
_VAX_GUARD = _RULES.products[0]
_ULTRACOLD = _RULES.products[3]
_BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _coverage(
    reading_count: int,
    *,
    gaps: int = 0,
    shipment_id: str | None = "SHIP-1",
) -> ShipmentCoverage:
    return ShipmentCoverage(
        shipment_id=shipment_id,
        valid_reading_count=reading_count,
        silver_gap_count=gaps,
        silver_quality_complete=True,
    )


def _detect(
    points: list[tuple[int, str]],
    *,
    product_rule=_VAX_GUARD,
    shipment_id: str = "SHIP-1",
    base_time: datetime = _BASE,
):
    readings = [
        LoggerReading(
            reading_id=index,
            shipment_id=shipment_id,
            recorded_at=base_time + timedelta(minutes=minute),
            temperature_celsius=Decimal(temperature),
        )
        for index, (minute, temperature) in enumerate(points, start=1)
    ]
    return detect_shipment_excursions(
        readings, product_rule, shipment_id=shipment_id
    )


def test_complete_episode_duration_uses_first_normal_timestamp() -> None:
    detected = _detect([(0, "9"), (5, "10"), (10, "8")])

    exposure = calculate_exposure(detected, _VAX_GUARD)

    assert exposure.episodes[0].status is EpisodeStatus.COMPLETE
    assert exposure.episodes[0].duration_minutes == Decimal("10")
    assert detected.episodes[0].recovery_reading_timestamp == _BASE + timedelta(minutes=10)


def test_gap_affected_duration_ends_at_last_observed_out_of_range_timestamp() -> None:
    detected = _detect([(0, "9"), (5, "10"), (25, "8")])

    exposure = calculate_exposure(detected, _VAX_GUARD)

    assert exposure.episodes[0].status is EpisodeStatus.GAP_AFFECTED
    assert exposure.episodes[0].duration_minutes == Decimal("5")


def test_incomplete_episode_has_no_duration() -> None:
    detected = _detect([(0, "9"), (5, "10")])

    exposure = calculate_exposure(detected, _VAX_GUARD)

    assert exposure.episodes[0].status is EpisodeStatus.INCOMPLETE
    assert exposure.episodes[0].duration_minutes is None


def test_datetime_arithmetic_across_hour_change() -> None:
    start = datetime(2026, 12, 1, 10, 55, tzinfo=UTC)
    detected = _detect([(0, "9"), (15, "8")], base_time=start)

    exposure = calculate_exposure(detected, _VAX_GUARD)

    assert exposure.episodes[0].duration_minutes == Decimal("15")


def test_datetime_arithmetic_across_midnight_and_date_rollover() -> None:
    start = datetime(2026, 12, 31, 23, 55, tzinfo=UTC)
    detected = _detect([(0, "9"), (15, "8")], base_time=start)

    exposure = calculate_exposure(detected, _VAX_GUARD)

    assert exposure.episodes[0].duration_minutes == Decimal("15")


def test_duration_conversion_uses_decimal_microseconds_without_float() -> None:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    # Use a one-second recovery while retaining strict timestamp order.
    readings = [
        LoggerReading(
            reading_id=1,
            shipment_id="SHIP-1",
            recorded_at=start,
            temperature_celsius=Decimal("9"),
        ),
        LoggerReading(
            reading_id=2,
            shipment_id="SHIP-1",
            recorded_at=start + timedelta(seconds=1),
            temperature_celsius=Decimal("8"),
        ),
    ]
    detected = detect_shipment_excursions(readings, _VAX_GUARD)

    duration = calculate_exposure(detected, _VAX_GUARD).episodes[0].duration_minutes

    assert isinstance(duration, Decimal)
    assert duration == Decimal(1_000_000) / Decimal(60_000_000)


def test_episode_extrema_aggregate_all_linked_directional_events() -> None:
    detected = _detect(
        [(0, "9"), (5, "11"), (10, "1"), (15, "0"), (20, "8")]
    )

    exposure = calculate_exposure(detected, _VAX_GUARD)
    episode = exposure.episodes[0]

    assert episode.directional_event_ids == (1, 2)
    assert episode.minimum_temperature_c == Decimal("0")
    assert episode.maximum_temperature_c == Decimal("11")


def test_shared_scope_sums_each_high_or_low_episode_once() -> None:
    detected = _detect(
        [(0, "9"), (5, "8"), (10, "1"), (15, "2")]
    )

    cumulative = calculate_exposure(
        detected, _VAX_GUARD, coverage=_coverage(4)
    ).cumulative

    assert cumulative.scope == "low_and_high_events_shared"
    assert cumulative.observed_duration_minutes == Decimal("10")
    assert cumulative.contributing_episode_ids == (1, 2)
    assert cumulative.complete is True


def test_high_only_scope_counts_only_episodes_with_high_events() -> None:
    detected = _detect(
        [(0, "-59"), (5, "-60"), (10, "-81"), (15, "-80")],
        product_rule=_ULTRACOLD,
    )

    cumulative = calculate_exposure(
        detected, _ULTRACOLD, coverage=_coverage(4)
    ).cumulative

    assert cumulative.scope == "high_events_only"
    assert cumulative.observed_duration_minutes == Decimal("5")
    assert cumulative.contributing_episode_ids == (1,)
    assert cumulative.complete is True


def test_multidirection_episode_is_counted_once_in_shared_cumulative_exposure() -> None:
    detected = _detect([(0, "9"), (5, "1"), (10, "8")])

    result = calculate_exposure(detected, _VAX_GUARD)

    assert len(result.episodes[0].directional_event_ids) == 2
    assert result.cumulative.observed_duration_minutes == Decimal("10")
    assert result.cumulative.contributing_episode_ids == (1,)


def test_high_only_scope_rejects_mixed_direction_episode() -> None:
    detected = _detect([(0, "9"), (5, "1"), (10, "8")])
    high_only_rule = replace(
        _VAX_GUARD,
        maximum_cumulative=DurationLimit(
            minutes=Decimal("90"),
            inclusive=True,
            applies_to="high_events_only",
        ),
    )

    with pytest.raises(ValueError, match="mixed HIGH/LOW.*unsupported"):
        calculate_exposure(detected, high_only_rule, coverage=_coverage(3))


def test_gap_affected_duration_contributes_but_marks_cumulative_incomplete() -> None:
    detected = _detect([(0, "9"), (5, "10"), (25, "8")])

    cumulative = calculate_exposure(
        detected, _VAX_GUARD, coverage=_coverage(3, gaps=1)
    ).cumulative

    assert cumulative.observed_duration_minutes == Decimal("5")
    assert cumulative.contributing_episode_ids == (1,)
    assert cumulative.gap_affected_episode_ids == (1,)
    assert cumulative.incomplete_episode_ids == ()
    assert cumulative.complete is False


def test_incomplete_episode_contributes_no_duration_and_marks_cumulative_incomplete() -> None:
    detected = _detect([(0, "9"), (5, "10")])

    cumulative = calculate_exposure(
        detected, _VAX_GUARD, coverage=_coverage(2)
    ).cumulative

    assert cumulative.observed_duration_minutes == Decimal("0")
    assert cumulative.contributing_episode_ids == ()
    assert cumulative.gap_affected_episode_ids == ()
    assert cumulative.incomplete_episode_ids == (1,)
    assert cumulative.complete is False


def test_all_normal_readings_with_explicit_complete_coverage_are_complete() -> None:
    detected = _detect([(0, "2"), (5, "8")])

    cumulative = calculate_exposure(
        detected, _VAX_GUARD, coverage=_coverage(2)
    ).cumulative

    assert detected.episodes == ()
    assert cumulative.observed_duration_minutes == Decimal("0")
    assert cumulative.complete is True


def test_no_readings_do_not_claim_complete_exposure() -> None:
    detected = detect_shipment_excursions([], _VAX_GUARD, shipment_id="SHIP-1")

    cumulative = calculate_exposure(
        detected, _VAX_GUARD, coverage=_coverage(0)
    ).cumulative

    assert cumulative.observed_duration_minutes == Decimal("0")
    assert cumulative.complete is False


def test_missing_coverage_does_not_default_to_complete() -> None:
    detected = _detect([(0, "2"), (5, "8")])

    cumulative = calculate_exposure(detected, _VAX_GUARD).cumulative

    assert cumulative.coverage is None
    assert cumulative.complete is False


def test_silver_gap_during_normal_readings_makes_coverage_incomplete() -> None:
    detected = _detect([(0, "2"), (20, "8")])

    cumulative = calculate_exposure(
        detected, _VAX_GUARD, coverage=_coverage(2, gaps=1)
    ).cumulative

    assert detected.episodes == ()
    assert cumulative.observed_duration_minutes == Decimal("0")
    assert cumulative.complete is False


def test_unknown_silver_gap_count_does_not_claim_complete_exposure() -> None:
    detected = _detect([(0, "2"), (5, "8")])
    unknown_coverage = ShipmentCoverage(
        shipment_id="SHIP-1",
        valid_reading_count=2,
        silver_gap_count=None,
        silver_quality_complete=True,
    )

    cumulative = calculate_exposure(
        detected, _VAX_GUARD, coverage=unknown_coverage
    ).cumulative

    assert cumulative.complete is False


def test_coverage_rejects_mismatched_shipment_identity() -> None:
    detected = _detect([(0, "2"), (5, "8")])

    with pytest.raises(ValueError, match="coverage.shipment_id does not match"):
        calculate_exposure(
            detected, _VAX_GUARD, coverage=_coverage(2, shipment_id="SHIP-OTHER")
        )


def test_coverage_rejects_mismatched_valid_reading_count() -> None:
    detected = _detect([(0, "2"), (5, "8")])

    with pytest.raises(ValueError, match="valid_reading_count does not match"):
        calculate_exposure(detected, _VAX_GUARD, coverage=_coverage(1))


def test_empty_detection_requires_matching_explicit_shipment_for_coverage() -> None:
    detected = detect_shipment_excursions([], _VAX_GUARD)

    with pytest.raises(ValueError, match="coverage.shipment_id does not match"):
        calculate_exposure(
            detected, _VAX_GUARD, coverage=_coverage(0, shipment_id="SHIP-1")
        )


def test_inclusive_limit_equality_is_allowed_but_exceedance_is_reported() -> None:
    limit = DurationLimit(
        minutes=Decimal("30"), inclusive=True, applies_to="continuous_out_of_range_episode"
    )

    equality = compare_duration_to_limit(Decimal("30"), limit)
    exceedance = compare_duration_to_limit(Decimal("30.01"), limit)

    assert equality.status is LimitComparisonStatus.WITHIN_LIMIT
    assert exceedance.status is LimitComparisonStatus.EXCEEDED


def test_exclusive_limit_equality_and_exceedance_are_reported() -> None:
    limit = DurationLimit(
        minutes=Decimal("30"), inclusive=False, applies_to="continuous_out_of_range_episode"
    )

    equality = compare_duration_to_limit(Decimal("30"), limit)
    exceedance = compare_duration_to_limit(Decimal("30.01"), limit)

    assert equality.status is LimitComparisonStatus.EXCEEDED
    assert exceedance.status is LimitComparisonStatus.EXCEEDED


def test_incomplete_limit_comparison_never_claims_within_limit() -> None:
    limit = _VAX_GUARD.maximum_single_event

    result = compare_duration_to_limit(
        Decimal("10"), limit, complete=False
    )

    assert result.status is LimitComparisonStatus.INDETERMINATE


def test_invalid_episode_and_event_relationships_are_rejected() -> None:
    detected = _detect([(0, "9"), (5, "8")])
    episode = detected.episodes[0]

    bad_end = replace(episode, end_time=None)
    with pytest.raises(ValueError, match="requires an end_time"):
        calculate_exposure(
            replace(detected, episodes=(bad_end,)), _VAX_GUARD
        )

    bad_link = replace(episode, directional_event_ids=(999,))
    with pytest.raises(ValueError, match="references missing event"):
        calculate_exposure(
            replace(detected, episodes=(bad_link,)), _VAX_GUARD
        )


def test_inconsistent_episode_endpoint_combinations_are_rejected() -> None:
    complete = _detect([(0, "9"), (5, "8")])
    complete_episode = complete.episodes[0]
    event = complete.directional_events[0]

    shifted_event = replace(
        event,
        start_time=_BASE + timedelta(minutes=1),
        last_reading_time=_BASE + timedelta(minutes=1),
    )
    with pytest.raises(ValueError, match="first directional event.*episode start_time"):
        calculate_exposure(
            replace(complete, directional_events=(shifted_event,)), _VAX_GUARD
        )

    completed_at_last_reading = replace(
        complete_episode,
        end_time=event.last_reading_time,
        recovery_reading_timestamp=event.last_reading_time,
    )
    with pytest.raises(ValueError, match="recovery reading must follow"):
        calculate_exposure(
            replace(complete, episodes=(completed_at_last_reading,)), _VAX_GUARD
        )

    arbitrary_later_endpoint = replace(
        complete_episode, end_time=_BASE + timedelta(minutes=30)
    )
    with pytest.raises(ValueError, match="end_time must equal its recovery-reading timestamp"):
        calculate_exposure(
            replace(complete, episodes=(arbitrary_later_endpoint,)), _VAX_GUARD
        )

    missing_recovery_evidence = replace(
        complete_episode, recovery_reading_timestamp=None
    )
    with pytest.raises(ValueError, match="requires recovery reading evidence"):
        calculate_exposure(
            replace(complete, episodes=(missing_recovery_evidence,)), _VAX_GUARD
        )

    gap_affected = _detect([(0, "9"), (5, "10"), (25, "8")])
    gap_episode = gap_affected.episodes[0]
    fabricated_gap_end = replace(
        gap_episode, end_time=gap_episode.end_time + timedelta(minutes=1)
    )
    with pytest.raises(ValueError, match="GAP_AFFECTED episode.*last observed"):
        calculate_exposure(
            replace(gap_affected, episodes=(fabricated_gap_end,)), _VAX_GUARD
        )
    gap_with_recovery = replace(
        gap_episode, recovery_reading_timestamp=_BASE + timedelta(minutes=25)
    )
    with pytest.raises(ValueError, match="GAP_AFFECTED episode.*no recovery reading"):
        calculate_exposure(
            replace(gap_affected, episodes=(gap_with_recovery,)), _VAX_GUARD
        )

    incomplete = _detect([(0, "9"), (5, "10")])
    fabricated_incomplete_end = replace(
        incomplete.episodes[0], end_time=_BASE + timedelta(minutes=10)
    )
    with pytest.raises(ValueError, match="incomplete episode.*no end_time"):
        calculate_exposure(
            replace(incomplete, episodes=(fabricated_incomplete_end,)), _VAX_GUARD
        )
    incomplete_with_recovery = replace(
        incomplete.episodes[0],
        recovery_reading_timestamp=_BASE + timedelta(minutes=10),
    )
    with pytest.raises(ValueError, match="incomplete episode.*no recovery reading"):
        calculate_exposure(
            replace(incomplete, episodes=(incomplete_with_recovery,)), _VAX_GUARD
        )


def test_invalid_duration_comparison_input_is_rejected() -> None:
    with pytest.raises(ValueError, match="finite non-negative Decimal"):
        compare_duration_to_limit(1.5, _VAX_GUARD.maximum_single_event)  # type: ignore[arg-type]
