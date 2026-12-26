"""Transactional persistence of one shipment's G2-G5 Gold results."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import delete
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import Excursion, ShipmentExcursionSummary
from coldchain_sentinel.pipeline.exposure_calculation import ExposureCalculationResult
from coldchain_sentinel.pipeline.mkt_calculation import (
    MKTCalculationResult,
    MKTCalculationStatus,
    MKTResultScope,
)
from coldchain_sentinel.pipeline.product_rule_evaluation import ProductRuleEvaluationResult
from coldchain_sentinel.pipeline.excursion_detection import ExcursionDetectionResult


def persist_shipment_gold(
    session: Session,
    shipment_id: str,
    detection: ExcursionDetectionResult,
    exposure: ExposureCalculationResult,
    mkt: MKTCalculationResult,
    evaluation: ProductRuleEvaluationResult,
    *,
    total_readings: int,
    peak_temperature_c: Decimal | None,
) -> None:
    """Replace excursion rows and summary; caller owns the transaction."""
    if detection.shipment_id != shipment_id or evaluation.shipment_id != shipment_id:
        raise ValueError("Gold results do not match shipment_id")
    if total_readings != detection.reading_count or mkt.reading_count != total_readings:
        raise ValueError("Gold reading counts do not match detection and MKT results")
    if mkt.scope is MKTResultScope.NOT_EVALUATED:
        if mkt.status is not MKTCalculationStatus.NOT_EVALUATED or mkt.mkt_celsius is not None:
            raise ValueError("NOT_EVALUATED MKT scope requires a null, unevaluated result")
    elif mkt.status is not MKTCalculationStatus.CALCULATED or mkt.mkt_celsius is None:
        raise ValueError("calculated MKT scope requires a calculated numeric result")
    if mkt.coverage_complete != (mkt.scope is MKTResultScope.COMPLETE_SHIPMENT):
        raise ValueError("MKT scope does not match its coverage completeness")

    event_by_id = {event.event_id: event for event in detection.directional_events}
    detected_ids = [episode.episode_id for episode in detection.episodes]
    exposure_ids = [episode.episode_id for episode in exposure.episodes]
    if len(exposure_ids) != len(set(exposure_ids)):
        raise ValueError("G3 exposure contains duplicate episode IDs")
    if set(exposure_ids) != set(detected_ids) or len(exposure_ids) != len(detected_ids):
        raise ValueError("G2 episodes and G3 exposure results do not match exactly")
    if len(event_by_id) != len(detection.directional_events):
        raise ValueError("G2 detection contains duplicate directional event IDs")
    for episode in detection.episodes:
        if any(event_id not in event_by_id for event_id in episode.directional_event_ids):
            raise ValueError(f"episode {episode.episode_id} references a missing event")
    exposure_by_id = {episode.episode_id: episode for episode in exposure.episodes}

    # Validate every mapped value before deleting the prior successful result.
    rows = []
    for episode in detection.episodes:
        metrics = exposure_by_id[episode.episode_id]
        if metrics.status is not episode.status:
            raise ValueError(f"G2/G3 status mismatch for episode {episode.episode_id}")
        if episode.status.value == "INCOMPLETE":
            if episode.end_time is not None or metrics.duration_minutes is not None:
                raise ValueError("incomplete episodes must have null end time and duration")
        elif episode.end_time is None or metrics.duration_minutes is None:
            raise ValueError("completed or gap-affected episodes require end time and duration")
        rows.append((episode, metrics))

    session.execute(delete(Excursion).where(Excursion.shipment_id == shipment_id))
    session.execute(
        delete(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    for episode, metrics in rows:
        session.add(
            Excursion(
                shipment_id=shipment_id,
                start_time=episode.start_time,
                end_time=episode.end_time,
                duration_minutes=metrics.duration_minutes,
                min_temperature_c=metrics.minimum_temperature_c,
                max_temperature_c=metrics.maximum_temperature_c,
                excursion_type="OUT_OF_RANGE",
                episode_status=episode.status.value,
            )
        )
    known_duration = sum(
        (item.duration_minutes or Decimal(0) for item in exposure.episodes),
        Decimal(0),
    )
    session.add(
        ShipmentExcursionSummary(
            shipment_id=shipment_id,
            total_readings=total_readings,
            excursion_count=len(detection.episodes),
            total_time_out_of_range_minutes=known_duration,
            peak_temperature_c=peak_temperature_c,
            mkt_celsius=mkt.mkt_celsius,
            mkt_scope=mkt.scope.value,
            evaluation_reasons=[
                {"code": reason.code, "explanation": reason.explanation}
                for reason in evaluation.reasons
            ],
            product_rule_status=evaluation.status.value,
        )
    )
