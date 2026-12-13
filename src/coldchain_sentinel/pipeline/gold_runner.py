"""Shipment-at-a-time G2-G5 execution and transactional Gold persistence."""

from __future__ import annotations

from dataclasses import dataclass
from sqlalchemy import select

from coldchain_sentinel.database.models import DataQualityCheck, LoggerReading, Shipment
from coldchain_sentinel.database.session import get_session, session_scope
from coldchain_sentinel.pipeline.excursion_detection import detect_shipment_excursions
from coldchain_sentinel.pipeline.exposure_calculation import ShipmentCoverage, calculate_exposure
from coldchain_sentinel.pipeline.gold_persistence import persist_shipment_gold
from coldchain_sentinel.pipeline.mkt_calculation import calculate_shipment_mkt
from coldchain_sentinel.pipeline.product_rule_evaluation import evaluate_product_rules
from coldchain_sentinel.product_stability import load_product_stability_rules

_REQUIRED_GLOBAL_CHECKS = frozenset(
    {
        "physical_temperature_range",
        "products_validation",
        "reading_deduplication",
        "reading_metadata_consistency",
        "reading_product_references",
        "reading_shipment_references",
        "readings_validation",
        "shipment_product_references",
        "shipments_validation",
    }
)


def _silver_coverage(checks: list[DataQualityCheck], shipment_id: str, reading_count: int) -> ShipmentCoverage:
    global_checks = [check for check in checks if check.shipment_id is None]
    gap_checks = [
        check
        for check in checks
        if check.shipment_id == shipment_id and check.check_name == "reading_gap_detection"
    ]
    counts = {name: sum(check.check_name == name for check in global_checks) for name in _REQUIRED_GLOBAL_CHECKS}
    valid_globals = all(
        counts[name] == 1
        and next(check for check in global_checks if check.check_name == name).check_status == "PASS"
        for name in _REQUIRED_GLOBAL_CHECKS
    )
    gap_count: int | None = None
    valid_gap = len(gap_checks) == 1
    if valid_gap:
        gap_check = gap_checks[0]
        raw_gap_count = gap_check.details.get("gap_count")
        if isinstance(raw_gap_count, int) and not isinstance(raw_gap_count, bool) and raw_gap_count >= 0:
            gap_count = raw_gap_count
        else:
            valid_gap = False
        valid_gap = valid_gap and gap_check.check_status == "PASS"
    quality_complete = valid_globals and valid_gap
    return ShipmentCoverage(
        shipment_id=shipment_id,
        valid_reading_count=reading_count,
        silver_gap_count=gap_count,
        silver_quality_complete=quality_complete,
    )


@dataclass(frozen=True, slots=True)
class GoldRunReport:
    shipments_processed: int


def run_gold(shipment_ids: tuple[str, ...] | None = None) -> GoldRunReport:
    """Process one shipment at a time; only shipment IDs are held globally."""
    rules = {rule.product_id: rule for rule in load_product_stability_rules().products}
    with get_session() as session:
        query = select(Shipment.shipment_id).order_by(Shipment.shipment_id)
        if shipment_ids is not None:
            query = query.where(Shipment.shipment_id.in_(shipment_ids))
        ids = tuple(session.scalars(query))

    for shipment_id in ids:
        with get_session() as session:
            shipment = session.scalar(
                select(Shipment).where(Shipment.shipment_id == shipment_id)
            )
            if shipment is None:
                raise ValueError(f"Unknown shipment {shipment_id}")
            product_id = shipment.product_id
            readings = list(
                session.scalars(
                    select(LoggerReading)
                    .where(LoggerReading.shipment_id == shipment_id)
                    .order_by(LoggerReading.recorded_at)
                )
            )
            checks = list(
                session.scalars(
                    select(DataQualityCheck).where(
                        (DataQualityCheck.shipment_id.is_(None))
                        | (DataQualityCheck.shipment_id == shipment_id)
                    )
                )
            )

        rule = rules.get(product_id)
        if rule is None:
            raise ValueError(f"No stability rule configured for product_id {product_id}")
        detection = detect_shipment_excursions(readings, rule, shipment_id=shipment_id)
        coverage = _silver_coverage(checks, shipment_id, len(readings))
        exposure = calculate_exposure(detection, rule, coverage)
        mkt = calculate_shipment_mkt(readings, coverage)
        evaluation = evaluate_product_rules(detection, exposure, rule, mkt)
        peak = max((reading.temperature_celsius for reading in readings), default=None)
        with session_scope() as session:
            persist_shipment_gold(
                session,
                shipment_id,
                detection,
                exposure,
                mkt,
                evaluation,
                total_readings=len(readings),
                peak_temperature_c=peak,
            )
        del readings
    return GoldRunReport(shipments_processed=len(ids))
