"""Focused tests for Gold G5 product stability evaluation."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from coldchain_sentinel.database.models import LoggerReading
from coldchain_sentinel.pipeline.excursion_detection import detect_shipment_excursions
from coldchain_sentinel.pipeline.exposure_calculation import (
    ShipmentCoverage,
    calculate_exposure,
)
from coldchain_sentinel.pipeline.mkt_calculation import calculate_shipment_mkt
from coldchain_sentinel.pipeline.product_rule_evaluation import (
    CheckStatus,
    ProductEvaluationStatus,
    evaluate_product_rules,
)
from coldchain_sentinel.product_stability import load_product_stability_rules

_RULES = load_product_stability_rules()
_BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _evaluate(
    points: list[tuple[int, str]],
    *,
    rule=_RULES.products[0],
    gap_count: int = 0,
    mkt=None,
):
    shipment_id = "SHIP-1"
    readings = [
        LoggerReading(
            reading_id=index,
            shipment_id=shipment_id,
            recorded_at=_BASE + timedelta(minutes=minute),
            temperature_celsius=Decimal(temperature),
        )
        for index, (minute, temperature) in enumerate(points, start=1)
    ]
    detection = detect_shipment_excursions(
        readings, rule, shipment_id=shipment_id
    )
    coverage = ShipmentCoverage(
        shipment_id=shipment_id,
        valid_reading_count=len(readings),
        silver_gap_count=gap_count,
        silver_quality_complete=True,
    )
    exposure = calculate_exposure(detection, rule, coverage)
    if mkt is None and len(readings) >= 2:
        mkt = calculate_shipment_mkt(readings, coverage)
    return evaluate_product_rules(detection, exposure, rule, mkt)


def test_all_five_configured_product_rules_evaluate_normal_complete_shipments() -> None:
    assert len(_RULES.products) == 5
    for rule in _RULES.products:
        normal_temperature = (
            rule.normal_minimum_c.value + rule.normal_maximum_c.value
        ) / Decimal(2)
        result = _evaluate(
            [(0, str(normal_temperature)), (5, str(normal_temperature))], rule=rule
        )
        assert result.product_id == rule.product_id
        assert result.status is ProductEvaluationStatus.PASS
        assert result.evidence_complete is True


def test_single_event_exact_limit_passes_and_over_limit_fails() -> None:
    exactly_at_limit = _evaluate(
        [(minute, "9") for minute in range(0, 26, 5)] + [(30, "8")]
    )
    over_limit = _evaluate(
        [(minute, "9") for minute in range(0, 36, 5)] + [(40, "8")]
    )

    assert exactly_at_limit.single_event_evaluations[0].comparison.status.value == "WITHIN_LIMIT"
    assert exactly_at_limit.status is ProductEvaluationStatus.PASS
    assert over_limit.single_event_evaluations[0].comparison.status.value == "EXCEEDED"
    assert over_limit.status is ProductEvaluationStatus.FAIL


def test_cumulative_exact_limit_and_over_limit_are_evaluated() -> None:
    rule = replace(
        _RULES.products[0],
        maximum_single_event=replace(_RULES.products[0].maximum_single_event, minutes=Decimal("60")),
        maximum_cumulative=replace(_RULES.products[0].maximum_cumulative, minutes=Decimal("10")),
    )
    at_limit = _evaluate([(0, "9"), (5, "9"), (10, "8")], rule=rule)
    over_limit = _evaluate([(0, "9"), (5, "9"), (10, "9"), (15, "8")], rule=rule)

    assert at_limit.cumulative_exposure_evaluation.comparison.status.value == "WITHIN_LIMIT"
    assert at_limit.status is ProductEvaluationStatus.PASS
    assert over_limit.cumulative_exposure_evaluation.comparison.status.value == "EXCEEDED"
    assert over_limit.status is ProductEvaluationStatus.FAIL


def test_shared_scope_counts_low_and_high_episodes() -> None:
    result = _evaluate(
        [(0, "9"), (5, "8"), (10, "2"), (15, "1"), (20, "2")]
    )

    assert result.cumulative_exposure_evaluation.scope == "low_and_high_events_shared"
    assert result.cumulative_exposure_evaluation.comparison.observed_duration_minutes == Decimal("10")
    assert result.status is ProductEvaluationStatus.PASS


def test_ultracold_high_only_cumulative_and_low_event_failure() -> None:
    rule = _RULES.products[3]
    high = _evaluate([(0, "-59"), (5, "-58"), (10, "-60")], rule=rule)
    low = _evaluate([(0, "-81"), (5, "-80")], rule=rule)

    assert high.cumulative_exposure_evaluation.scope == "high_events_only"
    assert high.cumulative_exposure_evaluation.comparison.observed_duration_minutes == Decimal("10")
    assert high.status is ProductEvaluationStatus.PASS
    assert low.status is ProductEvaluationStatus.FAIL
    assert low.permitted_band_evaluations[0].reason.code == "DIRECTION_NOT_PERMITTED"


def test_permitted_band_edges_respect_inclusive_and_exclusive_boundaries() -> None:
    rule = _RULES.products[0]
    detection = detect_shipment_excursions(
        [
            LoggerReading(reading_id=1, shipment_id="SHIP-1", recorded_at=_BASE, temperature_celsius=Decimal("9")),
            LoggerReading(reading_id=2, shipment_id="SHIP-1", recorded_at=_BASE + timedelta(minutes=5), temperature_celsius=Decimal("9")),
            LoggerReading(reading_id=3, shipment_id="SHIP-1", recorded_at=_BASE + timedelta(minutes=10), temperature_celsius=Decimal("8")),
        ],
        rule,
        shipment_id="SHIP-1",
    )
    coverage = ShipmentCoverage("SHIP-1", 3, 0, True)
    exposure = calculate_exposure(detection, rule, coverage)
    event = detection.directional_events[0]

    # The HIGH band is (8, 10]; its inner endpoint is exclusive and outer endpoint inclusive.
    edge_event = replace(event, min_temperature_c=Decimal("8.01"), max_temperature_c=Decimal("10"))
    edge_result = evaluate_product_rules(
        replace(detection, directional_events=(edge_event,)), exposure, rule
    )
    outside_event = replace(edge_event, max_temperature_c=Decimal("10.01"))
    outside_result = evaluate_product_rules(
        replace(detection, directional_events=(outside_event,)), exposure, rule
    )
    assert edge_result.permitted_band_evaluations[0].status is CheckStatus.PASS
    assert outside_result.permitted_band_evaluations[0].status is CheckStatus.FAIL


def test_low_band_outer_inclusive_and_inner_exclusive_edges() -> None:
    result = _evaluate([(0, "0"), (5, "1"), (10, "2")])
    assert result.permitted_band_evaluations[0].status is CheckStatus.PASS


def test_gap_affected_and_incomplete_evidence_do_not_become_pass() -> None:
    gap = _evaluate([(0, "9"), (5, "9"), (25, "8")], gap_count=1)
    incomplete = _evaluate([(0, "9"), (5, "9")])

    assert gap.status is ProductEvaluationStatus.NOT_EVALUATED
    assert gap.single_event_evaluations[0].episode_status.value == "GAP_AFFECTED"
    assert incomplete.status is ProductEvaluationStatus.NOT_EVALUATED
    assert incomplete.single_event_evaluations[0].comparison.observed_duration_minutes is None


def test_incomplete_coverage_is_not_evaluated_without_conclusive_failure() -> None:
    result = _evaluate([(0, "2"), (5, "8")], gap_count=1)
    assert result.status is ProductEvaluationStatus.NOT_EVALUATED
    assert result.evidence_complete is False


def test_conclusive_failure_precedes_incomplete_coverage() -> None:
    points = [(minute, "9") for minute in range(0, 41, 5)] + [(60, "8")]
    result = _evaluate(points, gap_count=1)
    assert result.status is ProductEvaluationStatus.FAIL


def test_mkt_is_retained_but_does_not_change_product_status() -> None:
    without_mkt = _evaluate([(0, "2"), (5, "8")])
    with_mkt = _evaluate([(0, "2"), (5, "8")])

    assert without_mkt.status is ProductEvaluationStatus.PASS
    assert with_mkt.status is ProductEvaluationStatus.PASS
    assert with_mkt.mkt_result is not None
    assert with_mkt.mkt_result.status.value == "CALCULATED"


def test_cumulative_scope_must_match_product_rule() -> None:
    rule = _RULES.products[3]
    detection = detect_shipment_excursions([], rule, shipment_id="SHIP-1")
    exposure = calculate_exposure(
        detection,
        rule,
        ShipmentCoverage("SHIP-1", 0, 0, True),
    )
    with pytest.raises(ValueError, match="scope does not match product rule"):
        evaluate_product_rules(detection, exposure, _RULES.products[0])


@pytest.mark.parametrize(
    "coverage",
    [
        None,
        ShipmentCoverage("SHIP-1", 2, 1, True),
        ShipmentCoverage("SHIP-1", 2, 0, False),
    ],
)
def test_inconsistent_coverage_cannot_claim_complete(
    coverage: ShipmentCoverage | None,
) -> None:
    rule = _RULES.products[0]
    detection = detect_shipment_excursions(
        [
            LoggerReading(reading_id=1, shipment_id="SHIP-1", recorded_at=_BASE, temperature_celsius=Decimal("2")),
            LoggerReading(reading_id=2, shipment_id="SHIP-1", recorded_at=_BASE + timedelta(minutes=5), temperature_celsius=Decimal("8")),
        ],
        rule,
        shipment_id="SHIP-1",
    )
    valid_coverage = ShipmentCoverage("SHIP-1", 2, 0, True)
    exposure = calculate_exposure(detection, rule, valid_coverage)
    forged_cumulative = replace(exposure.cumulative, coverage=coverage, complete=True)
    result = evaluate_product_rules(
        detection, replace(exposure, cumulative=forged_cumulative), rule
    )
    assert result.status is ProductEvaluationStatus.NOT_EVALUATED
    assert result.evidence_complete is False


def test_mkt_reading_count_must_match_detection() -> None:
    mkt = calculate_shipment_mkt([], shipment_id="SHIP-1")
    detection = detect_shipment_excursions([], _RULES.products[0], shipment_id="SHIP-1")
    exposure = calculate_exposure(
        detection,
        _RULES.products[0],
        ShipmentCoverage("SHIP-1", 0, 0, True),
    )
    with pytest.raises(ValueError, match="MKT reading_count"):
        evaluate_product_rules(
            detection,
            exposure,
            _RULES.products[0],
            replace(mkt, reading_count=1),
        )


def test_ultracold_mixed_direction_episode_fails_prohibited_low_event() -> None:
    rule = _RULES.products[3]
    readings = [
        LoggerReading(reading_id=1, shipment_id="SHIP-1", recorded_at=_BASE, temperature_celsius=Decimal("-59")),
        LoggerReading(reading_id=2, shipment_id="SHIP-1", recorded_at=_BASE + timedelta(minutes=5), temperature_celsius=Decimal("-81")),
        LoggerReading(reading_id=3, shipment_id="SHIP-1", recorded_at=_BASE + timedelta(minutes=10), temperature_celsius=Decimal("-60")),
    ]
    detection = detect_shipment_excursions(readings, rule, shipment_id="SHIP-1")
    assert len(detection.episodes) == 1
    assert len(detection.directional_events) == 2

    # G3 currently rejects mixed-direction episodes under HIGH-only scope. Build
    # duration evidence using its supported shared scope, then align the scope field
    # to the product rule to isolate G5's band evaluation behavior.
    shared_rule = replace(
        rule,
        maximum_cumulative=replace(
            rule.maximum_cumulative,
            applies_to="low_and_high_events_shared",
        ),
    )
    coverage = ShipmentCoverage("SHIP-1", 3, 0, True)
    exposure = calculate_exposure(detection, shared_rule, coverage)
    exposure = replace(
        exposure,
        cumulative=replace(exposure.cumulative, scope="high_events_only"),
    )
    result = evaluate_product_rules(detection, exposure, rule)
    assert result.status is ProductEvaluationStatus.FAIL
    assert [item.status for item in result.permitted_band_evaluations] == [
        CheckStatus.PASS,
        CheckStatus.FAIL,
    ]
