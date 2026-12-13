"""Pure shipment-level evaluation of configured product stability rules."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from coldchain_sentinel.pipeline.excursion_detection import (
    DirectionalEvent,
    EpisodeStatus,
    ExcursionDetectionResult,
    ExcursionDirection,
)
from coldchain_sentinel.pipeline.exposure_calculation import (
    DurationLimitComparison,
    ExposureCalculationResult,
    LimitComparisonStatus,
    compare_duration_to_limit,
)
from coldchain_sentinel.pipeline.mkt_calculation import MKTCalculationResult
from coldchain_sentinel.product_stability import (
    ExcursionBand,
    ProductStabilityRule,
)


class ProductEvaluationStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    NOT_EVALUATED = "NOT_EVALUATED"


class CheckStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    NOT_EVALUATED = "NOT_EVALUATED"


@dataclass(frozen=True, slots=True)
class EvaluationReason:
    code: str
    explanation: str


@dataclass(frozen=True, slots=True)
class SingleEventEvaluation:
    episode_id: int
    episode_status: EpisodeStatus
    comparison: DurationLimitComparison
    reason: EvaluationReason


@dataclass(frozen=True, slots=True)
class CumulativeExposureEvaluation:
    scope: str
    comparison: DurationLimitComparison
    contributing_episode_ids: tuple[int, ...]
    complete: bool
    reason: EvaluationReason


@dataclass(frozen=True, slots=True)
class PermittedBandEvaluation:
    event_id: int
    direction: ExcursionDirection
    minimum_temperature_c: Decimal
    maximum_temperature_c: Decimal
    status: CheckStatus
    reason: EvaluationReason


@dataclass(frozen=True, slots=True)
class ProductRuleEvaluationResult:
    shipment_id: str | None
    product_id: int
    status: ProductEvaluationStatus
    single_event_evaluations: tuple[SingleEventEvaluation, ...]
    cumulative_exposure_evaluation: CumulativeExposureEvaluation
    permitted_band_evaluations: tuple[PermittedBandEvaluation, ...]
    evidence_complete: bool
    mkt_result: MKTCalculationResult | None
    reasons: tuple[EvaluationReason, ...]


def _band_contains_range(
    event: DirectionalEvent,
    band: ExcursionBand,
) -> bool:
    if band.status != "PERMITTED":
        return False
    if band.minimum_c is None or band.maximum_c is None:
        raise ValueError("PERMITTED excursion band must define both boundaries")
    minimum_ok = event.min_temperature_c > band.minimum_c.value or (
        event.min_temperature_c == band.minimum_c.value and band.minimum_c.inclusive
    )
    maximum_ok = event.max_temperature_c < band.maximum_c.value or (
        event.max_temperature_c == band.maximum_c.value and band.maximum_c.inclusive
    )
    return minimum_ok and maximum_ok


def _event_band_evaluation(
    event: DirectionalEvent,
    rule: ProductStabilityRule,
) -> PermittedBandEvaluation:
    band = (
        rule.permitted_high_band
        if event.direction is ExcursionDirection.HIGH
        else rule.permitted_low_band
    )
    if band.status == "NONE_PERMITTED":
        reason = EvaluationReason(
            "DIRECTION_NOT_PERMITTED",
            f"{event.direction.value} excursion event {event.event_id} is not permitted for {rule.product_name}.",
        )
        status = CheckStatus.FAIL
    elif _band_contains_range(event, band):
        reason = EvaluationReason(
            "EVENT_WITHIN_PERMITTED_BAND",
            f"Observed temperature range for event {event.event_id} is within the permitted {event.direction.value} band.",
        )
        status = CheckStatus.PASS
    else:
        reason = EvaluationReason(
            "EVENT_OUTSIDE_PERMITTED_BAND",
            f"Observed temperature range for event {event.event_id} is not wholly within the permitted {event.direction.value} band.",
        )
        status = CheckStatus.FAIL
    return PermittedBandEvaluation(
        event_id=event.event_id,
        direction=event.direction,
        minimum_temperature_c=event.min_temperature_c,
        maximum_temperature_c=event.max_temperature_c,
        status=status,
        reason=reason,
    )


def _single_event_evaluations(
    exposure: ExposureCalculationResult,
    rule: ProductStabilityRule,
) -> tuple[SingleEventEvaluation, ...]:
    results: list[SingleEventEvaluation] = []
    for episode in exposure.episodes:
        complete = episode.status is EpisodeStatus.COMPLETE
        comparison = compare_duration_to_limit(
            episode.duration_minutes,
            rule.maximum_single_event,
            complete=complete,
        )
        if comparison.status is LimitComparisonStatus.EXCEEDED:
            reason = EvaluationReason(
                "SINGLE_EVENT_LIMIT_EXCEEDED",
                f"Episode {episode.episode_id} observed duration exceeds the configured single-event limit.",
            )
        elif comparison.status is LimitComparisonStatus.WITHIN_LIMIT:
            reason = EvaluationReason(
                "SINGLE_EVENT_WITHIN_LIMIT",
                f"Episode {episode.episode_id} duration is within the configured single-event limit.",
            )
        else:
            reason = EvaluationReason(
                "SINGLE_EVENT_EVIDENCE_INCOMPLETE",
                f"Episode {episode.episode_id} has insufficient complete duration evidence to establish compliance.",
            )
        results.append(
            SingleEventEvaluation(
                episode_id=episode.episode_id,
                episode_status=episode.status,
                comparison=comparison,
                reason=reason,
            )
        )
    return tuple(results)


def evaluate_product_rules(
    detection: ExcursionDetectionResult,
    exposure: ExposureCalculationResult,
    product_rule: ProductStabilityRule,
    mkt_result: MKTCalculationResult | None = None,
) -> ProductRuleEvaluationResult:
    """Combine G2/G3 evidence with G1 limits and bands; MKT remains informational."""
    if len(exposure.episodes) != len(detection.episodes):
        raise ValueError("G2 and G3 episode collections do not match")
    detection_episode_ids = tuple(item.episode_id for item in detection.episodes)
    exposure_episode_ids = tuple(item.episode_id for item in exposure.episodes)
    if detection_episode_ids != exposure_episode_ids:
        raise ValueError("G2 and G3 episode identities or order do not match")
    event_by_id = {event.event_id: event for event in detection.directional_events}
    for episode in detection.episodes:
        if any(event_id not in event_by_id for event_id in episode.directional_event_ids):
            raise ValueError(f"episode {episode.episode_id} references a missing event")

    shipment_id = detection.shipment_id
    cumulative = exposure.cumulative
    expected_scope = product_rule.maximum_cumulative.applies_to
    if cumulative.scope != expected_scope:
        raise ValueError(
            "G3 cumulative exposure scope does not match product rule: "
            f"expected {expected_scope!r}, received {cumulative.scope!r}"
        )
    coverage = cumulative.coverage
    coverage_supports_completeness = (
        coverage is not None
        and coverage.shipment_id == shipment_id
        and coverage.valid_reading_count == detection.reading_count
        and detection.reading_count > 0
        and coverage.silver_gap_count == 0
        and coverage.silver_quality_complete is True
    )
    evidence_complete = cumulative.complete and coverage_supports_completeness
    if mkt_result is not None:
        if mkt_result.shipment_id != shipment_id:
            raise ValueError("MKT shipment_id does not match detected shipment")
        if mkt_result.reading_count != detection.reading_count:
            raise ValueError("MKT reading_count does not match detected reading count")

    single_results = _single_event_evaluations(exposure, product_rule)
    cumulative_comparison = compare_duration_to_limit(
        exposure.cumulative.observed_duration_minutes,
        product_rule.maximum_cumulative,
        complete=evidence_complete,
    )
    if cumulative_comparison.status is LimitComparisonStatus.EXCEEDED:
        cumulative_reason = EvaluationReason(
            "CUMULATIVE_LIMIT_EXCEEDED",
            "Observed cumulative exposure exceeds the configured cumulative limit.",
        )
    elif cumulative_comparison.status is LimitComparisonStatus.WITHIN_LIMIT:
        cumulative_reason = EvaluationReason(
            "CUMULATIVE_WITHIN_LIMIT",
            "Complete cumulative exposure is within the configured limit.",
        )
    else:
        cumulative_reason = EvaluationReason(
            "CUMULATIVE_EVIDENCE_INCOMPLETE",
            "Cumulative exposure evidence is incomplete or insufficient to establish compliance.",
        )
    cumulative_result = CumulativeExposureEvaluation(
        scope=exposure.cumulative.scope,
        comparison=cumulative_comparison,
        contributing_episode_ids=exposure.cumulative.contributing_episode_ids,
        complete=evidence_complete,
        reason=cumulative_reason,
    )
    band_results = tuple(
        _event_band_evaluation(event, product_rule)
        for event in detection.directional_events
    )

    reasons = tuple(
        [result.reason for result in single_results]
        + [cumulative_reason]
        + [result.reason for result in band_results]
    )
    failures = (
        any(result.comparison.status is LimitComparisonStatus.EXCEEDED for result in single_results)
        or cumulative_comparison.status is LimitComparisonStatus.EXCEEDED
        or any(result.status is CheckStatus.FAIL for result in band_results)
    )
    all_checks_complete = (
        evidence_complete
        and all(
            result.comparison.status is not LimitComparisonStatus.INDETERMINATE
            for result in single_results
        )
        and cumulative_comparison.status is LimitComparisonStatus.WITHIN_LIMIT
        and all(result.status is CheckStatus.PASS for result in band_results)
    )
    status = (
        ProductEvaluationStatus.FAIL
        if failures
        else ProductEvaluationStatus.PASS
        if all_checks_complete
        else ProductEvaluationStatus.NOT_EVALUATED
    )
    if status is ProductEvaluationStatus.NOT_EVALUATED:
        reasons += (
            EvaluationReason(
                "EVIDENCE_INCOMPLETE",
                "Available shipment evidence does not establish that all product rules were met.",
            ),
        )

    return ProductRuleEvaluationResult(
        shipment_id=shipment_id,
        product_id=product_rule.product_id,
        status=status,
        single_event_evaluations=single_results,
        cumulative_exposure_evaluation=cumulative_result,
        permitted_band_evaluations=band_results,
        evidence_complete=evidence_complete,
        mkt_result=mkt_result,
        reasons=reasons,
    )
