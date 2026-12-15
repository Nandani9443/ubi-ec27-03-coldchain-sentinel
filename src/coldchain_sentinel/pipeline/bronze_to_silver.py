"""Stream Bronze CSV files into the existing Silver database tables."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from sqlalchemy import func, literal_column, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import (
    DataQualityCheck,
    LoggerReading,
    Product,
    Shipment,
)
from coldchain_sentinel.database.session import session_scope

_REQUIRED_HEADERS: dict[str, tuple[str, ...]] = {
    "products": (
        "product_id", "product_name", "min_temperature", "max_temperature", "description"
    ),
    "shipments": (
        "shipment_id", "product_id", "logger_id", "lane", "carrier", "origin",
        "destination", "dispatch_time", "delivery_time",
    ),
    "temperature_readings": (
        "shipment_id", "logger_id", "timestamp", "temperature", "unit", "product_id",
        "lane", "carrier",
    ),
}
_CHECK_NAMES = (
    "products_validation",
    "shipments_validation",
    "shipment_product_references",
    "readings_validation",
    "reading_shipment_references",
    "reading_product_references",
    "reading_metadata_consistency",
    "physical_temperature_range",
    "reading_deduplication",
)
_CELSIUS_QUANTUM = Decimal("0.0001")


class IngestionError(RuntimeError):
    """Raised when a source file cannot be safely read or imported."""


@dataclass(slots=True)
class _Check:
    name: str
    records_seen: int = 0
    failures: int = 0
    warnings: int = 0
    examples: list[str] = field(default_factory=list)

    def fail(self, record_number: int, reason: str) -> None:
        self.failures += 1
        if len(self.examples) < 20:
            self.examples.append(f"record {record_number}: {reason}")

    def warn(self, record_number: int, reason: str) -> None:
        self.warnings += 1
        if len(self.examples) < 20:
            self.examples.append(f"record {record_number}: {reason}")


@dataclass(frozen=True, slots=True)
class IngestionReport:
    """Counts and data-quality outcome for one Bronze dataset import."""

    products_inserted: int
    shipments_inserted: int
    readings_inserted: int
    exact_duplicate_readings: int
    conflicting_readings: int
    invalid_records: int
    data_quality_checks_written: int
    check_statuses: dict[str, str]
    resolved_quality_findings: int = 0

    @property
    def has_failures(self) -> bool:
        return any(status == "FAIL" for status in self.check_statuses.values())


def normalize_temperature(value: Decimal, unit: str) -> Decimal:
    """Return a Celsius value rounded to four places using ROUND_HALF_UP."""
    normalized_unit = unit.strip().upper()
    if not value.is_finite():
        raise ValueError("temperature must be a finite number")
    if normalized_unit == "C":
        celsius = value
    elif normalized_unit == "F":
        celsius = (value - Decimal("32")) * Decimal("5") / Decimal("9")
    else:
        raise ValueError("unit must be C or F")
    try:
        return celsius.quantize(_CELSIUS_QUANTUM, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("temperature cannot be represented to four decimal places") from exc


def _parse_decimal(value: str | None, field_name: str) -> Decimal:
    if value is None or not value.strip():
        raise ValueError(f"{field_name} is required")
    try:
        result = Decimal(value.strip())
    except InvalidOperation as exc:
        raise ValueError(f"{field_name} must be numeric") from exc
    if not result.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return result


def _parse_int(value: str | None, field_name: str) -> int:
    if value is None or not value.strip():
        raise ValueError(f"{field_name} is required")
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an integer") from exc


def _parse_product_id(value: str | None) -> int:
    product_id = _parse_int(value, "product_id")
    if not 0 < product_id <= 2_147_483_647:
        raise ValueError("product_id must fit a positive PostgreSQL integer")
    return product_id


def _fits_numeric(value: Decimal, precision: int, scale: int) -> bool:
    quantum = Decimal(1).scaleb(-scale)
    try:
        rounded = value.quantize(quantum)
    except InvalidOperation:
        return False
    maximum = (Decimal(10) ** (precision - scale)) - quantum
    return rounded == value and abs(value) <= maximum


def _required(row: dict[str | None, str | None], field_name: str) -> str:
    value = row.get(field_name)
    if value is None or not value.strip():
        raise ValueError(f"{field_name} is required")
    return value.strip()


def _parse_timestamp(value: str | None, field_name: str) -> datetime:
    if value is None or not value.strip():
        raise ValueError(f"{field_name} is required")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _records(path: Path, dataset: str):
    if not path.is_file():
        raise IngestionError(f"Required {dataset} CSV does not exist: {path}")
    try:
        handle = path.open("r", encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise IngestionError(f"Cannot open {dataset} CSV: {path}") from exc
    with handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames or []
        missing = [name for name in _REQUIRED_HEADERS[dataset] if name not in headers]
        if missing:
            raise IngestionError(
                f"{dataset} CSV is missing required headers: {', '.join(missing)}"
            )
        for record_number, row in enumerate(reader, start=1):
            if None in row:
                yield record_number, row, "row has more fields than the header"
            else:
                yield record_number, row, None


def _same_product(existing: Product, values: dict[str, Any]) -> bool:
    return all(getattr(existing, key) == value for key, value in values.items())


def _same_shipment(existing: Shipment, values: dict[str, Any]) -> bool:
    return all(getattr(existing, key) == value for key, value in values.items())


def _reading_signature(values: dict[str, Any]) -> tuple[Any, ...]:
    return (
        values["shipment_id"],
        values["recorded_at"],
        values["source_temperature"],
        values["source_unit"],
        values["temperature_celsius"],
    )


def _same_reading(existing: LoggerReading, values: dict[str, Any]) -> bool:
    return _reading_signature(
        {
            "shipment_id": existing.shipment_id,
            "recorded_at": existing.recorded_at,
            "source_temperature": existing.source_temperature,
            "source_unit": existing.source_unit,
            "temperature_celsius": existing.temperature_celsius,
        }
    ) == _reading_signature(values)


def _record_checks(
    session: Session,
    checks: dict[str, _Check],
    dataset_fingerprint: str,
    source_checksums: dict[str, str],
) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for name in _CHECK_NAMES:
        check = checks[name]
        status = "FAIL" if check.failures else "WARN" if check.warnings else "PASS"
        statuses[name] = status
        details = {
            "dataset_fingerprint": dataset_fingerprint,
            "source_file_sha256": source_checksums,
            "records_seen": check.records_seen,
            "failed_records": check.failures,
            "warnings": check.warnings,
            "examples": check.examples,
        }
        matching_checks = session.scalars(
            select(DataQualityCheck).where(
                DataQualityCheck.shipment_id.is_(None),
                DataQualityCheck.check_name == check.name,
            )
        ).all()
        existing = next(
            (
                item
                for item in matching_checks
                if item.details.get("dataset_fingerprint") == dataset_fingerprint
            ),
            None,
        )
        if existing is None:
            session.add(
                DataQualityCheck(
                    shipment_id=None,
                    check_name=check.name,
                    check_status=status,
                    failed_records_count=check.failures,
                    details=details,
                )
            )
        else:
            existing.check_status = status
            existing.failed_records_count = check.failures
            existing.details = details
            existing.checked_at = func.now()
    return statuses


def _product_values(row: dict[str | None, str | None]) -> dict[str, Any]:
    product_id = _parse_product_id(row.get("product_id"))
    product_name = _required(row, "product_name")
    minimum = _parse_decimal(row.get("min_temperature"), "min_temperature")
    maximum = _parse_decimal(row.get("max_temperature"), "max_temperature")
    description = row.get("description")
    if description is None:
        raise ValueError("description is required")
    if len(product_name) > 100:
        raise ValueError("product_name exceeds 100 characters")
    if minimum >= maximum:
        raise ValueError("min_temperature must be lower than max_temperature")
    if not _fits_numeric(minimum, 6, 2) or not _fits_numeric(maximum, 6, 2):
        raise ValueError("product temperature limits must fit Numeric(6, 2)")
    return {
        "product_id": product_id,
        "product_name": product_name,
        "min_temperature_c": minimum,
        "max_temperature_c": maximum,
        "description": description,
    }


def _shipment_values(row: dict[str | None, str | None]) -> dict[str, Any]:
    shipment_id = _required(row, "shipment_id")
    logger_id = _required(row, "logger_id")
    lane = _required(row, "lane")
    carrier = _required(row, "carrier")
    origin = _required(row, "origin")
    destination = _required(row, "destination")
    dispatch_time = _parse_timestamp(row.get("dispatch_time"), "dispatch_time")
    delivery_raw = row.get("delivery_time")
    delivery_time = (
        _parse_timestamp(delivery_raw, "delivery_time")
        if delivery_raw is not None and delivery_raw.strip()
        else None
    )
    if len(shipment_id) > 32 or len(logger_id) > 32:
        raise ValueError("shipment_id and logger_id must be at most 32 characters")
    if len(lane) > 100 or len(carrier) > 100:
        raise ValueError("lane and carrier must be at most 100 characters")
    if delivery_time is not None and delivery_time < dispatch_time:
        raise ValueError("delivery_time must not precede dispatch_time")
    return {
        "shipment_id": shipment_id,
        "product_id": _parse_product_id(row.get("product_id")),
        "logger_id": logger_id,
        "lane": lane,
        "carrier": carrier,
        "origin": origin,
        "destination": destination,
        "dispatch_time": dispatch_time,
        "delivery_time": delivery_time,
    }


def _iter_reading_values(
    path: Path,
    dataset_root: Path,
    checksum: str,
    shipment_cache: dict[str, Shipment],
    product_cache: dict[int, Product],
    session: Session,
    checks: dict[str, _Check],
    *,
    source_path_override: str | None = None,
    records=None,
):
    source_path = source_path_override or path.relative_to(dataset_root).as_posix()
    source_records = records if records is not None else _records(path, "temperature_readings")
    for record_number, row, structural_error in source_records:
        checks["readings_validation"].records_seen += 1
        if structural_error:
            checks["readings_validation"].fail(record_number, structural_error)
            continue
        try:
            shipment_id = _required(row, "shipment_id")
            logger_id = _required(row, "logger_id")
            lane = _required(row, "lane")
            carrier = _required(row, "carrier")
            product_id = _parse_product_id(row.get("product_id"))
            timestamp = _parse_timestamp(row.get("timestamp"), "timestamp")
            source_temperature = _parse_decimal(row.get("temperature"), "temperature")
            if not _fits_numeric(source_temperature, 7, 2):
                raise ValueError("temperature must fit Numeric(7, 2) without rounding")
            unit = _required(row, "unit").strip().upper()
            if unit not in {"C", "F"}:
                raise ValueError("unit must be C or F")
            normalized_exact = (
                source_temperature
                if unit == "C"
                else (source_temperature - Decimal("32")) * Decimal("5") / Decimal("9")
            )
            normalized = normalize_temperature(source_temperature, unit)
        except (ValueError, InvalidOperation) as exc:
            checks["readings_validation"].fail(record_number, str(exc))
            continue

        if not Decimal("-80") <= normalized_exact <= Decimal("60"):
            checks["physical_temperature_range"].records_seen += 1
            checks["physical_temperature_range"].fail(
                record_number, "normalized temperature is outside -80°C to 60°C"
            )
            continue
        checks["physical_temperature_range"].records_seen += 1

        shipment = shipment_cache.get(shipment_id)
        if shipment is None:
            shipment = session.get(Shipment, shipment_id)
            if shipment is not None:
                shipment_cache[shipment_id] = shipment
        checks["reading_shipment_references"].records_seen += 1
        if shipment is None:
            checks["reading_shipment_references"].fail(
                record_number, f"unknown shipment_id {shipment_id!r}"
            )
            continue

        product = product_cache.get(product_id)
        if product is None:
            product = session.get(Product, product_id)
            if product is not None:
                product_cache[product_id] = product
        checks["reading_product_references"].records_seen += 1
        if product is None:
            checks["reading_product_references"].fail(
                record_number, f"unknown product_id {product_id}"
            )
            continue
        if product_id != shipment.product_id:
            checks["reading_product_references"].fail(
                record_number,
                f"product_id {product_id} does not match shipment {shipment_id!r}",
            )
            continue

        checks["reading_metadata_consistency"].records_seen += 1
        if (
            logger_id != shipment.logger_id
            or lane != shipment.lane
            or carrier != shipment.carrier
        ):
            checks["reading_metadata_consistency"].fail(
                record_number, "duplicated logger, lane, or carrier disagrees with shipment"
            )
            continue

        yield record_number, {
            "shipment_id": shipment_id,
            "recorded_at": timestamp,
            "source_temperature": source_temperature,
            "source_unit": unit,
            "temperature_celsius": normalized,
            "source_file_path": source_path,
            "source_file_sha256": checksum,
            "source_record_number": record_number,
        }


def _insert_reading_batch(
    session: Session,
    batch: list[tuple[int, dict[str, Any]]],
    checks: dict[str, _Check],
) -> tuple[int, int, int]:
    """Insert a bounded batch, then classify every database uniqueness conflict."""
    in_batch: dict[tuple[str, datetime], tuple[int, dict[str, Any]]] = {}
    candidates: list[tuple[int, dict[str, Any]]] = []
    exact_duplicates = 0
    conflicts = 0
    duplicate_check = checks["reading_deduplication"]

    for record_number, values in batch:
        key = (values["shipment_id"], values["recorded_at"])
        previous = in_batch.get(key)
        if previous is None:
            in_batch[key] = (record_number, values)
            candidates.append((record_number, values))
        elif _reading_signature(previous[1]) == _reading_signature(values):
            exact_duplicates += 1
            duplicate_check.warnings += 1
            duplicate_check.records_seen += 1
            duplicate_check.warn(record_number, "exact duplicate of an earlier CSV record")
        else:
            conflicts += 1
            duplicate_check.fail(record_number, "conflicting values for shipment_id and timestamp")
            duplicate_check.records_seen += 1

    if not candidates:
        return 0, exact_duplicates, conflicts

    values_list = [values for _, values in candidates]
    statement = (
        pg_insert(LoggerReading)
        .values(values_list)
        .on_conflict_do_nothing()
        .returning(LoggerReading.source_file_sha256, LoggerReading.source_record_number)
    )
    inserted_keys = set(session.execute(statement).all())
    inserted_count = len(inserted_keys)
    duplicate_check.records_seen += inserted_count

    skipped = [
        (record_number, values)
        for record_number, values in candidates
        if (values["source_file_sha256"], values["source_record_number"]) not in inserted_keys
    ]
    if not skipped:
        return inserted_count, exact_duplicates, conflicts

    reading_keys = [(values["shipment_id"], values["recorded_at"]) for _, values in skipped]
    source_keys = [
        (values["source_file_sha256"], values["source_record_number"])
        for _, values in skipped
    ]
    existing_rows = session.scalars(
        select(LoggerReading).where(
            or_(
                tuple_(LoggerReading.shipment_id, LoggerReading.recorded_at).in_(reading_keys),
                tuple_(
                    LoggerReading.source_file_sha256,
                    LoggerReading.source_record_number,
                ).in_(source_keys),
            )
        )
    ).all()
    by_reading_key = {(row.shipment_id, row.recorded_at): row for row in existing_rows}
    by_source_key = {
        (row.source_file_sha256, row.source_record_number): row for row in existing_rows
    }

    for record_number, values in skipped:
        duplicate_check.records_seen += 1
        matches = {
            row.reading_id: row
            for row in (
                by_reading_key.get((values["shipment_id"], values["recorded_at"])),
                by_source_key.get(
                    (values["source_file_sha256"], values["source_record_number"])
                ),
            )
            if row is not None
        }
        if len(matches) == 1 and _same_reading(next(iter(matches.values())), values):
            exact_duplicates += 1
            duplicate_check.warnings += 1
            duplicate_check.warn(record_number, "exact duplicate of an existing Silver reading")
        else:
            conflicts += 1
            duplicate_check.fail(
                record_number,
                "database uniqueness conflict has different or ambiguous reading content",
            )
    return inserted_count, exact_duplicates, conflicts


def _utc_isoformat(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def _record_reading_gap_checks(
    session: Session,
    shipment_ids: list[str],
    dataset_fingerprint: str,
    source_checksums: dict[str, str],
    *,
    example_limit: int = 20,
) -> tuple[str, int]:
    """Detect and upsert per-shipment reading-gap checks without buffering readings."""
    normalized_ids = sorted(set(shipment_ids))
    if not normalized_ids:
        return "PASS", 0
    if example_limit < 1:
        raise ValueError("example_limit must be at least 1")

    row_counts = dict(
        session.execute(
            select(LoggerReading.shipment_id, func.count(LoggerReading.reading_id))
            .where(LoggerReading.shipment_id.in_(normalized_ids))
            .group_by(LoggerReading.shipment_id)
        ).all()
    )
    summaries: dict[str, dict[str, Any]] = {
        shipment_id: {"gap_count": 0, "gaps": []} for shipment_id in normalized_ids
    }
    ordered = (
        select(
            LoggerReading.shipment_id.label("shipment_id"),
            LoggerReading.recorded_at.label("reading_timestamp"),
            func.lag(LoggerReading.recorded_at)
            .over(
                partition_by=LoggerReading.shipment_id,
                order_by=(LoggerReading.recorded_at, LoggerReading.reading_id),
            )
            .label("previous_timestamp"),
        )
        .where(LoggerReading.shipment_id.in_(normalized_ids))
        .subquery()
    )
    gap_query = (
        select(
            ordered.c.shipment_id,
            ordered.c.previous_timestamp,
            ordered.c.reading_timestamp,
        )
        .where(
            ordered.c.previous_timestamp.is_not(None),
            ordered.c.reading_timestamp - ordered.c.previous_timestamp
            > literal_column("INTERVAL '15 minutes'"),
        )
        .order_by(ordered.c.shipment_id, ordered.c.reading_timestamp)
        .execution_options(stream_results=True, yield_per=1000)
    )
    for shipment_id, previous_timestamp, reading_timestamp in session.execute(
        gap_query
    ).yield_per(1000):
        summary = summaries[shipment_id]
        summary["gap_count"] += 1
        if len(summary["gaps"]) < example_limit:
            delta = reading_timestamp - previous_timestamp
            total_microseconds = (
                (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
            )
            gap_minutes = Decimal(total_microseconds) / Decimal(60_000_000)
            summary["gaps"].append(
                {
                    "from_timestamp": _utc_isoformat(previous_timestamp),
                    "to_timestamp": _utc_isoformat(reading_timestamp),
                    "gap_minutes": format(gap_minutes, "f"),
                }
            )

    existing_checks = session.scalars(
        select(DataQualityCheck).where(
            DataQualityCheck.check_name == "reading_gap_detection",
            DataQualityCheck.shipment_id.in_(normalized_ids),
            DataQualityCheck.details["dataset_fingerprint"].as_string()
            == dataset_fingerprint,
        )
    ).all()
    existing_by_shipment = {check.shipment_id: check for check in existing_checks}

    total_gaps = 0
    for shipment_id in normalized_ids:
        summary = summaries[shipment_id]
        gap_count = summary["gap_count"]
        total_gaps += gap_count
        status = "WARN" if gap_count else "PASS"
        details = {
            "dataset_fingerprint": dataset_fingerprint,
            "source_file_sha256": source_checksums,
            "records_seen": row_counts.get(shipment_id, 0),
            "gap_count": gap_count,
            "examples_truncated": gap_count > example_limit,
            "gaps": summary["gaps"],
        }
        existing = existing_by_shipment.get(shipment_id)
        if existing is None:
            session.add(
                DataQualityCheck(
                    shipment_id=shipment_id,
                    check_name="reading_gap_detection",
                    check_status=status,
                    failed_records_count=gap_count,
                    details=details,
                )
            )
        else:
            existing.check_status = status
            existing.failed_records_count = gap_count
            existing.details = details
            existing.checked_at = func.now()
    session.flush()
    return ("WARN" if total_gaps else "PASS"), len(normalized_ids)


def ingest_bronze_dataset(
    dataset_dir: Path | str,
    *,
    batch_size: int = 1000,
) -> IngestionReport:
    """Validate and import the three Bronze CSV files in one database transaction."""
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    root = Path(dataset_dir).resolve()
    files = {
        "products": root / "products" / "products.csv",
        "shipments": root / "shipments" / "shipments.csv",
        "temperature_readings": root / "temperature_readings" / "temperature_readings.csv",
    }
    checks = {name: _Check(name) for name in _CHECK_NAMES}
    products_inserted = shipments_inserted = readings_inserted = 0
    exact_duplicates = conflicting_readings = invalid_records = 0
    statuses: dict[str, str] = {}

    # Hash first and re-hash after parsing so a changing file cannot get a false lineage hash.
    checksums = {name: _sha256(path) for name, path in files.items()}
    fingerprint = hashlib.sha256(
        json.dumps(checksums, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    with session_scope() as session:
        product_cache: dict[int, Product] = {}
        shipment_cache: dict[str, Shipment] = {}
        product_rows: dict[int, dict[str, Any]] = {}
        product_names: dict[str, dict[str, Any]] = {}
        shipment_rows: dict[str, dict[str, Any]] = {}
        shipment_loggers: dict[str, dict[str, Any]] = {}

        for record_number, row, structural_error in _records(files["products"], "products"):
            check = checks["products_validation"]
            check.records_seen += 1
            if structural_error:
                check.fail(record_number, structural_error)
                continue
            try:
                values = _product_values(row)
            except (ValueError, InvalidOperation) as exc:
                check.fail(record_number, str(exc))
                continue
            product_id = values["product_id"]
            prior = product_rows.get(product_id)
            if prior is not None:
                if prior == values:
                    check.warn(record_number, "exact duplicate product row")
                else:
                    check.fail(record_number, f"conflicting product_id {product_id}")
                continue
            prior_name = product_names.get(values["product_name"])
            if prior_name is not None:
                check.fail(record_number, f"product_name conflicts with another product row")
                continue
            existing = session.get(Product, product_id)
            by_name = session.scalar(
                select(Product).where(Product.product_name == values["product_name"])
            )
            if existing is not None or by_name is not None:
                match = existing if existing is not None else by_name
                if match is not None and _same_product(match, values):
                    product_rows[product_id] = values
                    product_names[values["product_name"]] = values
                    product_cache[product_id] = match
                else:
                    check.fail(record_number, f"product key/name conflicts with existing data")
                continue
            product = Product(**values)
            session.add(product)
            product_rows[product_id] = values
            product_names[values["product_name"]] = values
            product_cache[product_id] = product
            products_inserted += 1
        session.flush()

        for record_number, row, structural_error in _records(files["shipments"], "shipments"):
            check = checks["shipments_validation"]
            check.records_seen += 1
            if structural_error:
                check.fail(record_number, structural_error)
                continue
            try:
                values = _shipment_values(row)
            except (ValueError, InvalidOperation) as exc:
                check.fail(record_number, str(exc))
                continue
            shipment_id = values["shipment_id"]
            product = product_cache.get(values["product_id"]) or session.get(
                Product, values["product_id"]
            )
            product_check = checks["shipment_product_references"]
            product_check.records_seen += 1
            if product is None:
                product_check.fail(
                    record_number, f"unknown product_id {values['product_id']}"
                )
                continue
            values["product"] = product
            prior = shipment_rows.get(shipment_id)
            if prior is not None:
                if {k: v for k, v in prior.items() if k != "product"} == {
                    k: v for k, v in values.items() if k != "product"
                }:
                    check.warn(record_number, "exact duplicate shipment row")
                else:
                    check.fail(record_number, f"conflicting shipment_id {shipment_id!r}")
                continue
            prior_logger = shipment_loggers.get(values["logger_id"])
            if prior_logger is not None:
                check.fail(record_number, f"logger_id {values['logger_id']!r} is assigned more than once")
                continue
            existing = session.get(Shipment, shipment_id)
            by_logger = session.scalar(
                select(Shipment).where(Shipment.logger_id == values["logger_id"])
            )
            comparable = {key: value for key, value in values.items() if key != "product"}
            if existing is not None or by_logger is not None:
                match = existing if existing is not None else by_logger
                if match is not None and _same_shipment(match, comparable):
                    shipment_rows[shipment_id] = values
                    shipment_loggers[values["logger_id"]] = values
                    shipment_cache[shipment_id] = match
                else:
                    check.fail(record_number, f"shipment/logger key conflicts with existing data")
                continue
            shipment = Shipment(**comparable)
            session.add(shipment)
            shipment_rows[shipment_id] = values
            shipment_loggers[values["logger_id"]] = values
            shipment_cache[shipment_id] = shipment
            shipments_inserted += 1
        session.flush()

        batch: list[tuple[int, dict[str, Any]]] = []
        for record_number, values in _iter_reading_values(
            files["temperature_readings"],
            root,
            checksums["temperature_readings"],
            shipment_cache,
            product_cache,
            session,
            checks,
        ):
            batch.append((record_number, values))
            if len(batch) >= batch_size:
                inserted, duplicates, conflicts = _insert_reading_batch(
                    session, batch, checks
                )
                readings_inserted += inserted
                exact_duplicates += duplicates
                conflicting_readings += conflicts
                batch.clear()
        if batch:
            inserted, duplicates, conflicts = _insert_reading_batch(session, batch, checks)
            readings_inserted += inserted
            exact_duplicates += duplicates
            conflicting_readings += conflicts

        for name, path in files.items():
            if _sha256(path) != checksums[name]:
                raise IngestionError(f"Source file changed during ingestion: {path}")

        invalid_records = sum(check.failures for check in checks.values())
        statuses = _record_checks(session, checks, fingerprint, checksums)
        gap_status, gap_checks_written = _record_reading_gap_checks(
            session,
            list(shipment_rows),
            fingerprint,
            checksums,
        )
        statuses["reading_gap_detection"] = gap_status

    return IngestionReport(
        products_inserted=products_inserted,
        shipments_inserted=shipments_inserted,
        readings_inserted=readings_inserted,
        exact_duplicate_readings=exact_duplicates,
        conflicting_readings=conflicting_readings,
        invalid_records=invalid_records,
        data_quality_checks_written=len(_CHECK_NAMES) + gap_checks_written,
        check_statuses=statuses,
    )


def ingest_uploaded_readings(
    session: Session,
    csv_path: Path | str,
    *,
    shipment_id: str,
    source_file_path: str,
    source_file_sha256: str,
    supersedes_upload_sha256: str | None = None,
    batch_size: int = 1000,
) -> IngestionReport:
    """Ingest one uploaded logger file using the Silver validation/insertion path.

    The caller supplies a normalized readings CSV and owns the transaction. The
    uploaded bytes remain a separate immutable Bronze object; this CSV is a
    temporary canonical representation used only by the existing Silver parser.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    path = Path(csv_path).resolve()
    if not re.fullmatch(r"[0-9a-f]{64}", source_file_sha256):
        raise ValueError("source_file_sha256 must be a lowercase SHA-256 digest")

    checks = {name: _Check(name) for name in _CHECK_NAMES}
    shipment = session.get(Shipment, shipment_id)
    if shipment is None:
        raise ValueError("shipment does not exist")
    product = session.get(Product, shipment.product_id)
    if product is None:
        raise ValueError("shipment product does not exist")
    shipment_cache = {shipment_id: shipment}
    product_cache = {product.product_id: product}
    inserted = duplicates = conflicts = 0
    batch: list[tuple[int, dict[str, Any]]] = []

    # An uploaded file is scoped to one shipment. Do not allow a row to route
    # itself into another shipment through duplicated CSV metadata.
    def scoped_records():
        for record_number, row, structural_error in _records(path, "temperature_readings"):
            if structural_error is None and row.get("shipment_id", "").strip() != shipment_id:
                structural_error = "record shipment_id does not match the upload shipment"
            yield record_number, row, structural_error

    # _iter_reading_values uses the established parser, normalization,
    # product/shipment checks, provenance fields and duplicate classifier.
    # Reuse the dataset importer's field, timestamp, unit, product and physical
    # validation, along with its bounded insertion and duplicate classification.
    for record_number, values in _iter_reading_values(
        path,
        path.parent,
        source_file_sha256,
        shipment_cache,
        product_cache,
        session,
        checks,
        source_path_override=source_file_path,
        records=scoped_records(),
    ):
        batch.append((record_number, values))
        if len(batch) >= batch_size:
            count, exact, conflicting = _insert_reading_batch(session, batch, checks)
            inserted += count
            duplicates += exact
            conflicts += conflicting
            batch.clear()
    if batch:
        count, exact, conflicting = _insert_reading_batch(session, batch, checks)
        inserted += count
        duplicates += exact
        conflicts += conflicting

    invalid = sum(check.failures for check in checks.values())
    fingerprint = hashlib.sha256(source_file_sha256.encode("ascii")).hexdigest()
    statuses = _record_upload_checks(
        session,
        shipment_id,
        checks,
        fingerprint,
        source_file_sha256,
        supersedes_upload_sha256,
    )
    resolved_findings = _resolve_upload_quality_findings(
        session,
        shipment_id,
        supersedes_upload_sha256,
        source_file_sha256,
        statuses,
    )
    _refresh_uploaded_gap_check(
        session, shipment_id, fingerprint, source_file_sha256
    )
    return IngestionReport(
        products_inserted=0,
        shipments_inserted=0,
        readings_inserted=inserted,
        exact_duplicate_readings=duplicates,
        conflicting_readings=conflicts,
        invalid_records=invalid,
        data_quality_checks_written=len(_CHECK_NAMES) + 1,
        check_statuses=statuses,
        resolved_quality_findings=resolved_findings,
    )


def _record_upload_checks(
    session: Session,
    shipment_id: str,
    checks: dict[str, _Check],
    fingerprint: str,
    source_checksum: str,
    supersedes_upload_sha256: str | None = None,
) -> dict[str, str]:
    """Persist per-upload Silver validation without multiplying global checks."""
    statuses: dict[str, str] = {}
    for name in _CHECK_NAMES:
        check = checks[name]
        status = "FAIL" if check.failures else "WARN" if check.warnings else "PASS"
        statuses[name] = status
        check_name = f"upload_{name}"
        details = {
            "dataset_fingerprint": fingerprint,
            "source_file_sha256": source_checksum,
            "records_seen": check.records_seen,
            "failed_records": check.failures,
            "warnings": check.warnings,
            "examples": check.examples,
        }
        if supersedes_upload_sha256 is not None:
            details["supersedes_upload_sha256"] = supersedes_upload_sha256
        existing = session.scalar(
            select(DataQualityCheck).where(
                DataQualityCheck.shipment_id == shipment_id,
                DataQualityCheck.check_name == check_name,
                DataQualityCheck.details["dataset_fingerprint"].as_string() == fingerprint,
            )
        )
        if existing is None:
            session.add(
                DataQualityCheck(
                    shipment_id=shipment_id,
                    check_name=check_name,
                    check_status=status,
                    failed_records_count=check.failures,
                    details=details,
                )
            )
        else:
            existing.check_status = status
            existing.failed_records_count = check.failures
            existing.details = details
            existing.checked_at = func.now()
    return statuses


def _resolve_upload_quality_findings(
    session: Session,
    shipment_id: str,
    superseded_checksum: str | None,
    correcting_checksum: str,
    current_statuses: dict[str, str],
) -> int:
    """Annotate explicitly superseded failures without deleting their DQ records.

    A prior failure is resolved only when the caller identifies its exact source
    checksum and the corresponding validation category passes for this upload.
    The old status and evidence remain intact as audit history.
    """
    if superseded_checksum is None:
        return 0
    prior_checks = session.scalars(
        select(DataQualityCheck).where(
            DataQualityCheck.shipment_id == shipment_id,
            DataQualityCheck.check_name.like("upload_%"),
            DataQualityCheck.details["source_file_sha256"].as_string()
            == superseded_checksum,
        )
    ).all()
    resolved = 0
    for prior in prior_checks:
        category = prior.check_name.removeprefix("upload_")
        if (
            prior.check_status == "PASS"
            or prior.details.get("resolution") is not None
            or current_statuses.get(category) != "PASS"
        ):
            continue
        details = dict(prior.details)
        details["resolution"] = {
            "resolved_by_upload_sha256": correcting_checksum,
            "resolution_type": "explicit_superseding_upload",
            "resolved_at": datetime.now(timezone.utc).isoformat(),
        }
        prior.details = details
        resolved += 1
    return resolved


def _refresh_uploaded_gap_check(
    session: Session,
    shipment_id: str,
    fingerprint: str,
    source_checksum: str,
) -> None:
    """Refresh the shipment's existing gap check after accepted upload readings."""
    rows = session.execute(
        select(LoggerReading.recorded_at)
        .where(LoggerReading.shipment_id == shipment_id)
        .order_by(LoggerReading.recorded_at)
        .execution_options(stream_results=True, yield_per=1000)
    )
    previous: datetime | None = None
    gap_examples: list[dict[str, str]] = []
    gap_count = 0
    records_seen = 0
    for (recorded_at,) in rows.yield_per(1000):
        records_seen += 1
        if previous is not None and recorded_at - previous > timedelta(minutes=15):
            gap_count += 1
            if len(gap_examples) < 20:
                delta = recorded_at - previous
                microseconds = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
                gap_examples.append(
                    {
                        "from_timestamp": _utc_isoformat(previous),
                        "to_timestamp": _utc_isoformat(recorded_at),
                        "gap_minutes": format(Decimal(microseconds) / Decimal(60_000_000), "f"),
                    }
                )
        previous = recorded_at

    existing_checks = session.scalars(
        select(DataQualityCheck)
        .where(
            DataQualityCheck.shipment_id == shipment_id,
            DataQualityCheck.check_name == "reading_gap_detection",
        )
        .order_by(DataQualityCheck.checked_at.desc(), DataQualityCheck.check_id.desc())
    ).all()
    details = {
        "dataset_fingerprint": fingerprint,
        "source_file_sha256": {"upload": source_checksum},
        "records_seen": records_seen,
        "gap_count": gap_count,
        "examples_truncated": gap_count > len(gap_examples),
        "gaps": gap_examples,
    }
    status = "WARN" if gap_count else "PASS"
    if existing_checks:
        check = existing_checks[0]
        check.check_status = status
        check.failed_records_count = gap_count
        check.details = details
        check.checked_at = func.now()
    else:
        session.add(
            DataQualityCheck(
                shipment_id=shipment_id,
                check_name="reading_gap_detection",
                check_status=status,
                failed_records_count=gap_count,
                details=details,
            )
        )
