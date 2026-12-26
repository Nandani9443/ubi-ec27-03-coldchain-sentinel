"""Read-only tools over persisted Gold data, configured limits, and RAG sources."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from coldchain_sentinel.database.models import (
    DataQualityCheck,
    Excursion,
    Shipment,
    ShipmentExcursionSummary,
)
from coldchain_sentinel.product_stability import (
    ProductStabilityRule,
    load_product_stability_rules,
)
from coldchain_sentinel.rag.config import IngestionSettings, load_ingestion_settings
from coldchain_sentinel.rag.retrieval import RetrievedChunk, retrieve_chunks


class ShipmentNotFoundError(LookupError):
    """Raised when a requested shipment does not exist."""


class GoldSummaryNotFoundError(LookupError):
    """Raised when a shipment has no persisted Gold summary."""


class ProductLimitsNotFoundError(LookupError):
    """Raised when no configured stability rule exists for a product."""


@dataclass(frozen=True, slots=True)
class ExcursionMetrics:
    shipment_id: str
    product_id: int
    product_name: str
    product_rule_status: str
    total_readings: int
    excursion_count: int
    total_time_out_of_range_minutes: Decimal
    peak_temperature_c: Decimal | None
    mkt_celsius: Decimal | None
    mkt_scope: str | None
    mkt_scope_available: bool
    processed_at: Any
    excursions: tuple[dict[str, Any], ...]
    evaluation_reasons: tuple[dict[str, str], ...] | None = None
    evaluation_reasons_available: bool = False
    data_quality_checks: tuple[dict[str, Any], ...] = ()
    global_quality_evidence_available: bool = False


@dataclass(frozen=True, slots=True)
class SopSearchResult:
    query: str
    chunks: tuple[RetrievedChunk, ...]


def get_excursion_metrics(shipment_id: str, session: Session) -> ExcursionMetrics:
    """Return persisted Gold summary and excursion rows without recalculation."""
    shipment = session.scalar(
        select(Shipment)
        .options(joinedload(Shipment.product))
        .where(Shipment.shipment_id == shipment_id)
    )
    if shipment is None:
        raise ShipmentNotFoundError(f"Shipment not found: {shipment_id}")
    summary = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    if summary is None:
        raise GoldSummaryNotFoundError(
            f"Gold summary not found for shipment: {shipment_id}"
        )
    rows = session.scalars(
        select(Excursion)
        .where(Excursion.shipment_id == shipment_id)
        .order_by(Excursion.start_time, Excursion.excursion_id)
    ).all()
    quality_rows = session.scalars(
        select(DataQualityCheck)
        .where(
            or_(
                DataQualityCheck.shipment_id.is_(None),
                DataQualityCheck.shipment_id == shipment_id,
            )
        )
        .order_by(DataQualityCheck.checked_at, DataQualityCheck.check_id)
    ).all()
    evaluation_reasons = summary.evaluation_reasons
    reasons_are_valid = isinstance(evaluation_reasons, list) and all(
        isinstance(item, dict)
        and isinstance(item.get("code"), str)
        and isinstance(item.get("explanation"), str)
        for item in evaluation_reasons
    )
    normalized_reasons = (
        tuple(
            {"code": item["code"], "explanation": item["explanation"]}
            for item in evaluation_reasons
        )
        if reasons_are_valid
        else None
    )
    stored_mkt_scope = getattr(summary, "mkt_scope", None)
    mkt_scopes = {"COMPLETE_SHIPMENT", "OBSERVED_ONLY", "NOT_EVALUATED"}
    shipment_quality_rows = [
        check for check in quality_rows if check.shipment_id == shipment_id
    ]
    current_fingerprints = {
        check.details.get("dataset_fingerprint")
        for check in shipment_quality_rows
        if check.check_name == "reading_gap_detection"
        and isinstance(check.details.get("dataset_fingerprint"), str)
    }
    relevant_quality_rows = shipment_quality_rows + [
        check
        for check in quality_rows
        if check.shipment_id is None
        and check.details.get("dataset_fingerprint") in current_fingerprints
    ]
    quality_checks = tuple(
        {
            "check_id": check.check_id,
            "scope": "GLOBAL" if check.shipment_id is None else "SHIPMENT",
            "check_name": check.check_name,
            "check_status": check.check_status,
            "failed_records_count": check.failed_records_count,
            "checked_at": check.checked_at,
            "dataset_fingerprint": check.details.get("dataset_fingerprint"),
            "records_seen": check.details.get("records_seen"),
            "gap_count": check.details.get("gap_count"),
            "warning_count": (
                len(check.details["warnings"])
                if isinstance(check.details.get("warnings"), list)
                else None
            ),
            "failed_record_example_count": (
                len(check.details["failed_records"])
                if isinstance(check.details.get("failed_records"), list)
                else None
            ),
            "examples_truncated": check.details.get("examples_truncated"),
            "has_resolution_record": isinstance(check.details.get("resolution"), dict),
        }
        for check in relevant_quality_rows
    )
    return ExcursionMetrics(
        shipment_id=shipment_id,
        product_id=shipment.product_id,
        product_name=shipment.product.product_name,
        product_rule_status=summary.product_rule_status,
        total_readings=summary.total_readings,
        excursion_count=summary.excursion_count,
        total_time_out_of_range_minutes=summary.total_time_out_of_range_minutes,
        peak_temperature_c=summary.peak_temperature_c,
        mkt_celsius=summary.mkt_celsius,
        mkt_scope=stored_mkt_scope if stored_mkt_scope in mkt_scopes else None,
        mkt_scope_available=stored_mkt_scope in mkt_scopes,
        processed_at=summary.processed_at,
        excursions=tuple(
            {
                "excursion_id": row.excursion_id,
                "start_time": row.start_time,
                "end_time": row.end_time,
                "duration_minutes": row.duration_minutes,
                "min_temperature_c": row.min_temperature_c,
                "max_temperature_c": row.max_temperature_c,
                "excursion_type": row.excursion_type,
                "episode_status": row.episode_status,
            }
            for row in rows
        ),
        evaluation_reasons=normalized_reasons,
        evaluation_reasons_available=normalized_reasons is not None,
        data_quality_checks=quality_checks,
        global_quality_evidence_available=bool(current_fingerprints)
        and any(check.shipment_id is None for check in relevant_quality_rows),
    )


def get_product_limits(product_id: int) -> ProductStabilityRule:
    """Return configured stability rules for one product, or raise if unknown."""
    rules = load_product_stability_rules()
    for rule in rules.products:
        if rule.product_id == product_id:
            return rule
    raise ProductLimitsNotFoundError(
        f"No configured stability rules for product_id: {product_id}"
    )


def search_sop(
    query: str,
    session: Session,
    *,
    settings: IngestionSettings | None = None,
    product_name: str | None = None,
) -> SopSearchResult:
    """Search general SOPs plus only the requested product's stability sheet."""
    active_settings = settings or load_ingestion_settings()
    source_paths = (
        (
            "docs/stability/stability-rules-overview.md",
            f"docs/stability/{product_name}.md",
        )
        if product_name
        else ("docs/stability/stability-rules-overview.md",)
    )
    chunks = retrieve_chunks(
        query,
        session,
        active_settings,
        source_path_prefixes=("docs/sop/",),
        source_paths=source_paths,
    )
    return SopSearchResult(query=query, chunks=tuple(chunks))
