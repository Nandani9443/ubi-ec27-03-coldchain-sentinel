from __future__ import annotations

import csv
import hashlib
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import (
    DataQualityCheck,
    LoggerReading,
    Product,
    Shipment,
)
from coldchain_sentinel.generator import generate_dataset, get_profile_config
from coldchain_sentinel.pipeline import bronze_to_silver
from coldchain_sentinel.pipeline.bronze_to_silver import (
    ingest_bronze_dataset,
    normalize_temperature,
)

_SAMPLE = Path("data/bronze/v1.0.0/seed_42/sample")
_CHECKSUM_FIELDS = (
    "reading_id",
    "shipment_id",
    "recorded_at",
    "source_temperature",
    "source_unit",
    "temperature_celsius",
    "source_file_sha256",
    "source_file_path",
    "source_record_number",
)


@dataclass(frozen=True)
class _ReadingBlock:
    shipment_id: str
    block_number: int
    count: int
    sha256: str
    first_key: tuple[str, str, int]
    last_key: tuple[str, str, int]


@dataclass(frozen=True)
class _ReadingSnapshot:
    count: int
    sha256: str
    blocks: tuple[_ReadingBlock, ...]


def _canonical_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return {"decimal": format(value, "f")}
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise AssertionError("logger reading timestamp is unexpectedly timezone-naive")
        normalized = value.astimezone(timezone.utc)
        return {"timestamp_utc": normalized.isoformat(timespec="microseconds").replace("+00:00", "Z")}
    if isinstance(value, (str, int)):
        return value
    raise TypeError(f"Unsupported checksum field type: {type(value).__name__}")


def _canonical_reading(row) -> tuple[bytes, tuple[str, str, int]]:
    values = {field: row[field] for field in _CHECKSUM_FIELDS}
    timestamp = _canonical_value(values["recorded_at"])["timestamp_utc"]
    key = (values["shipment_id"], timestamp, values["reading_id"])
    payload = json.dumps(
        {field: _canonical_value(values[field]) for field in _CHECKSUM_FIELDS},
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return payload + b"\n", key


def _verify_reading_order_constraints(connection) -> None:
    inspector = inspect(connection)
    primary_key = inspector.get_pk_constraint("logger_readings").get("constrained_columns")
    assert primary_key == ["reading_id"]
    unique_sets = {
        frozenset(item["column_names"])
        for item in inspector.get_unique_constraints("logger_readings")
    }
    assert frozenset({"shipment_id", "recorded_at"}) in unique_sets
    assert frozenset({"source_file_sha256", "source_record_number"}) in unique_sets


def _reading_snapshot(connection, *, fetch_size: int = 4000) -> _ReadingSnapshot:
    """Hash every persisted reading using bounded PostgreSQL fetches."""
    _verify_reading_order_constraints(connection)
    global_hash = hashlib.sha256()
    blocks: list[_ReadingBlock] = []
    block_hash = hashlib.sha256()
    current_shipment: str | None = None
    block_number = 0
    block_count = 0
    first_key: tuple[str, str, int] | None = None
    last_key: tuple[str, str, int] | None = None
    record_count = 0

    def finish_block() -> None:
        nonlocal block_hash, block_count, block_number, first_key, last_key
        if block_count == 0 or current_shipment is None or first_key is None or last_key is None:
            return
        blocks.append(
            _ReadingBlock(
                current_shipment,
                block_number,
                block_count,
                block_hash.hexdigest(),
                first_key,
                last_key,
            )
        )
        block_number += 1
        block_hash = hashlib.sha256()
        block_count = 0
        first_key = None
        last_key = None

    with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
        statement = (
            select(*(getattr(LoggerReading, name) for name in _CHECKSUM_FIELDS))
            .order_by(
                LoggerReading.shipment_id,
                LoggerReading.recorded_at,
                LoggerReading.reading_id,
            )
            .execution_options(stream_results=True, yield_per=fetch_size)
        )
        result = session.execute(statement).yield_per(fetch_size)
        for row in result:
            record = row._mapping
            payload, key = _canonical_reading(record)
            shipment_id = key[0]
            if current_shipment != shipment_id:
                finish_block()
                current_shipment = shipment_id
                block_number = 0
            if block_count >= fetch_size:
                finish_block()
            if block_count == 0:
                first_key = key
            last_key = key
            global_hash.update(payload)
            block_hash.update(payload)
            block_count += 1
            record_count += 1
        finish_block()

    return _ReadingSnapshot(record_count, global_hash.hexdigest(), tuple(blocks))


def _checksum_diagnostics(before: _ReadingSnapshot, after: _ReadingSnapshot) -> str:
    before_blocks = {(b.shipment_id, b.block_number): b for b in before.blocks}
    after_blocks = {(b.shipment_id, b.block_number): b for b in after.blocks}
    changed = []
    for key in sorted(before_blocks.keys() | after_blocks.keys()):
        old = before_blocks.get(key)
        new = after_blocks.get(key)
        if old == new:
            continue
        changed.append(
            f"shipment/block {key}: before={old!r}; after={new!r}"
        )
        if len(changed) == 20:
            break
    if not changed:
        changed.append("No per-shipment block changed; inspect checksum serialization or ordering constraints.")
    return (
        f"before count/hash={before.count}/{before.sha256}; "
        f"after count/hash={after.count}/{after.sha256}; "
        + " | ".join(changed)
    )


def test_normalize_temperature_uses_decimal_and_four_places() -> None:
    assert normalize_temperature(Decimal("32.00"), "F") == Decimal("0.0000")
    assert normalize_temperature(Decimal("98.60"), "F") == Decimal("37.0000")
    assert normalize_temperature(Decimal("-1.23456"), "C") == Decimal("-1.2346")
    assert normalize_temperature(Decimal("41.45"), " f ") == Decimal("5.2500")
    assert normalize_temperature(Decimal("5.25"), " c ") == Decimal("5.2500")
    with pytest.raises(ValueError, match="unit must be C or F"):
        normalize_temperature(Decimal("5.25"), "kelvin")


def test_timestamp_parser_normalizes_offsets_to_the_same_utc_instant() -> None:
    first = bronze_to_silver._parse_timestamp(
        "2026-12-09T12:00:00+05:30", "timestamp"
    )
    same_instant = bronze_to_silver._parse_timestamp(
        "2026-12-09T06:30:00Z", "timestamp"
    )
    assert first == same_instant
    assert first.tzinfo == timezone.utc

    for invalid in (None, "", "2026-12-09T06:30:00", "not-a-timestamp"):
        with pytest.raises(ValueError):
            bronze_to_silver._parse_timestamp(invalid, "timestamp")


def test_checksum_canonicalization_is_stable_for_decimal_time_null_and_text() -> None:
    values = {
        "reading_id": 7,
        "shipment_id": "SHP-7",
        "recorded_at": datetime.fromisoformat("2026-12-09T12:00:00+05:30"),
        "source_temperature": Decimal("98.60"),
        "source_unit": "F",
        "temperature_celsius": Decimal("37.0000"),
        "source_file_sha256": "a" * 64,
        "source_file_path": "temperature_readings/readings.csv",
        "source_record_number": 1,
    }
    first, first_key = _canonical_reading(values)
    second, second_key = _canonical_reading(values)
    decoded = json.loads(first)

    assert first == second
    assert first_key == second_key
    assert decoded["source_temperature"] == {"decimal": "98.60"}
    assert decoded["recorded_at"] == {"timestamp_utc": "2026-12-09T06:30:00.000000Z"}
    assert _canonical_value(None) is None
    assert decoded["source_file_path"] == "temperature_readings/readings.csv"


@pytest.fixture
def isolated_database_session(
    isolated_postgres_connection, monkeypatch: pytest.MonkeyPatch
):
    """Use the guarded test PostgreSQL connection with rollback semantics."""
    connection = isolated_postgres_connection
    @contextmanager
    def test_session_scope():
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            with session.begin():
                yield session

    monkeypatch.setattr(bronze_to_silver, "session_scope", test_session_scope)
    yield connection


def _count(connection, model) -> int:
    return connection.execute(select(func.count()).select_from(model)).scalar_one()


def _count_where(connection, model, condition) -> int:
    return connection.execute(
        select(func.count()).select_from(model).where(condition)
    ).scalar_one()


def _dataset_fingerprint(dataset: Path) -> tuple[str, dict[str, str]]:
    paths = {
        "products": dataset / "products" / "products.csv",
        "shipments": dataset / "shipments" / "shipments.csv",
        "temperature_readings": (
            dataset / "temperature_readings" / "temperature_readings.csv"
        ),
    }
    checksums = {}
    for name, path in paths.items():
        with path.open("rb") as handle:
            checksums[name] = hashlib.file_digest(handle, "sha256").hexdigest()
    fingerprint = hashlib.sha256(
        json.dumps(checksums, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return fingerprint, checksums


def _verify_checksum_idempotency(connection, dataset: Path, expected_readings: int) -> None:
    _, checksums = _dataset_fingerprint(dataset)
    assert _count_where(
        connection,
        LoggerReading,
        LoggerReading.source_file_sha256 == checksums["temperature_readings"],
    ) == expected_readings

    before = _reading_snapshot(connection)
    checks_before = _count(connection, DataQualityCheck)
    second = ingest_bronze_dataset(dataset, batch_size=1000)
    after = _reading_snapshot(connection)

    assert not second.has_failures
    assert second.readings_inserted == 0
    assert second.exact_duplicate_readings == expected_readings
    assert before.count == after.count, _checksum_diagnostics(before, after)
    assert before.sha256 == after.sha256, _checksum_diagnostics(before, after)
    assert checks_before == _count(connection, DataQualityCheck)


def _prefix_full_dataset_ids(dataset: Path) -> None:
    """Give generated full-profile fixtures isolated product/shipment/logger keys."""
    suffix = uuid4().hex[:8]
    product_ids: dict[str, str] = {}
    products_path = dataset / "products" / "products.csv"
    temporary = products_path.with_suffix(".rewrite")
    with products_path.open("r", encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        with temporary.open("w", encoding="utf-8", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=reader.fieldnames, lineterminator="\n")
            writer.writeheader()
            for index, row in enumerate(reader, start=1):
                old_id = row["product_id"]
                row["product_id"] = str(1_500_000_000 + int(suffix, 16) % 400_000_000 + index)
                product_ids[old_id] = row["product_id"]
                row["product_name"] = f"TEST-{suffix}-{row['product_name']}"
                writer.writerow(row)
    temporary.replace(products_path)

    transforms = {
        "shipments/shipments.csv": ("shipment_id", "logger_id"),
        "temperature_readings/temperature_readings.csv": (
            "shipment_id", "logger_id", "product_id"
        ),
    }
    for relative_path, fields in transforms.items():
        path = dataset / relative_path
        temporary = path.with_suffix(".rewrite")
        with path.open("r", encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source)
            with temporary.open("w", encoding="utf-8", newline="") as target:
                writer = csv.DictWriter(
                    target, fieldnames=reader.fieldnames, lineterminator="\n"
                )
                writer.writeheader()
                for row in reader:
                    for field_name in fields:
                        if field_name == "product_id":
                            row[field_name] = product_ids[row[field_name]]
                        else:
                            row[field_name] = f"FULL-{suffix}-{row[field_name]}"
                    writer.writerow(row)
        temporary.replace(path)


def _copy_sample_with_unique_ids(source: Path, destination: Path) -> Path:
    """Copy the committed sample and remap keys so DB tests coexist with project data."""
    suffix = uuid4().hex[:8]
    product_ids: dict[str, str] = {}
    for directory in ("products", "shipments", "temperature_readings"):
        (destination / directory).mkdir(parents=True)
        for input_path in (source / directory).glob("*.csv"):
            output_path = destination / directory / input_path.name
            with input_path.open("r", encoding="utf-8", newline="") as input_file:
                reader = csv.DictReader(input_file)
                with output_path.open("w", encoding="utf-8", newline="") as output_file:
                    writer = csv.DictWriter(
                        output_file, fieldnames=reader.fieldnames, lineterminator="\n"
                    )
                    writer.writeheader()
                    for row in reader:
                        if directory == "products":
                            old_id = row["product_id"]
                            new_id = str(
                                1_500_000_000 + int(suffix, 16) % 400_000_000
                                + len(product_ids) + 1
                            )
                            product_ids[old_id] = new_id
                            row["product_id"] = new_id
                            row["product_name"] = f"TEST-{suffix}-{row['product_name']}"
                        else:
                            row["shipment_id"] = f"T{suffix}-{row['shipment_id']}"
                            row["logger_id"] = f"T{suffix}-{row['logger_id']}"
                            row["product_id"] = product_ids[row["product_id"]]
                        writer.writerow(row)
    return destination


def _write_gap_fixture_dataset(dataset: Path) -> tuple[list[str], int]:
    """Write a compact, deliberately unsorted dataset for persisted gap checks."""
    for directory in ("products", "shipments", "temperature_readings"):
        (dataset / directory).mkdir(parents=True)

    product_id = 2_000_000_000 + (uuid4().int % 147_000_000)
    product_path = dataset / "products" / "products.csv"
    with product_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "product_id", "product_name", "min_temperature", "max_temperature",
                "description",
            ),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerow({
            "product_id": product_id,
            "product_name": f"Gap-test-{uuid4().hex}",
            "min_temperature": "2.00",
            "max_temperature": "8.00",
            "description": "Synthetic integration-test product.",
        })

    suffix = uuid4().hex[:28]
    shipment_ids = [f"GA{suffix[:14]}", f"GB{suffix[14:]}" ]
    shipment_path = dataset / "shipments" / "shipments.csv"
    shipment_fields = (
        "shipment_id", "product_id", "logger_id", "lane", "carrier", "origin",
        "destination", "dispatch_time", "delivery_time",
    )
    with shipment_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=shipment_fields, lineterminator="\n")
        writer.writeheader()
        for index, shipment_id in enumerate(shipment_ids):
            writer.writerow({
                "shipment_id": shipment_id,
                "product_id": product_id,
                "logger_id": f"LG{suffix[index * 14:(index + 1) * 14]}",
                "lane": "test-lane",
                "carrier": "test-carrier",
                "origin": "test-origin",
                "destination": "test-destination",
                "dispatch_time": "2026-12-01T00:00:00Z",
                "delivery_time": "",
            })

    reading_fields = (
        "shipment_id", "logger_id", "timestamp", "temperature", "unit", "product_id",
        "lane", "carrier",
    )
    base = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    # Shipment A contains two 20-minute gaps; B contains one. Each sequence is
    # intentionally written out of timestamp order. B also has an exact 15-minute
    # interval, which must not be reported as a gap.
    offsets = {
        shipment_ids[0]: (0, 5, 20, 40, 60),
        shipment_ids[1]: (60, 65, 80, 100),
    }
    readings: list[dict[str, str]] = []
    for shipment_index, shipment_id in enumerate(shipment_ids):
        logger_id = f"LG{suffix[shipment_index * 14:(shipment_index + 1) * 14]}"
        shipment_base = base + timedelta(hours=shipment_index)
        sequence = offsets[shipment_id]
        for offset in reversed(sequence):
            stamp = shipment_base + timedelta(minutes=offset)
            readings.append({
                "shipment_id": shipment_id,
                "logger_id": logger_id,
                "timestamp": stamp.isoformat().replace("+00:00", "Z"),
                "temperature": "41.45" if len(readings) == 0 else "5.25",
                "unit": " f " if len(readings) == 0 else " c ",
                "product_id": str(product_id),
                "lane": "test-lane",
                "carrier": "test-carrier",
            })

    # Invalid units and timestamps must be rejected without affecting gap results.
    for timestamp, unit in (("2026-12-01T12:00:00Z", "K"), ("bad-time", "C"), ("", "C")):
        readings.append({
            "shipment_id": shipment_ids[0],
            "logger_id": f"LG{suffix[:14]}",
            "timestamp": timestamp,
            "temperature": "5.25",
            "unit": unit,
            "product_id": str(product_id),
            "lane": "test-lane",
            "carrier": "test-carrier",
        })

    readings_path = dataset / "temperature_readings" / "temperature_readings.csv"
    with readings_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=reading_fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(readings)
    return shipment_ids, len(readings) - 3


def _write_mixed_quality_dataset(dataset: Path) -> tuple[str, str]:
    """Create a compact fixture containing valid and intentionally bad readings."""
    for directory in ("products", "shipments", "temperature_readings"):
        (dataset / directory).mkdir(parents=True)

    product_id = 2_000_000_000 + (uuid4().int % 147_000_000)
    shipment_id = f"MX{uuid4().hex[:20]}"
    logger_id = f"LG{uuid4().hex[:20]}"
    with (dataset / "products" / "products.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "product_id", "product_name", "min_temperature", "max_temperature",
                "description",
            ),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerow({
            "product_id": product_id,
            "product_name": f"Mixed-test-{uuid4().hex}",
            "min_temperature": "2.00",
            "max_temperature": "8.00",
            "description": "Synthetic integration-test product.",
        })

    with (dataset / "shipments" / "shipments.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "shipment_id", "product_id", "logger_id", "lane", "carrier",
                "origin", "destination", "dispatch_time", "delivery_time",
            ),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerow({
            "shipment_id": shipment_id,
            "product_id": product_id,
            "logger_id": logger_id,
            "lane": "mixed-test-lane",
            "carrier": "test-carrier",
            "origin": "test-origin",
            "destination": "test-destination",
            "dispatch_time": "2026-12-01T00:00:00Z",
            "delivery_time": "",
        })

    common = {
        "shipment_id": shipment_id,
        "logger_id": logger_id,
        "product_id": str(product_id),
        "lane": "mixed-test-lane",
        "carrier": "test-carrier",
    }
    at_20 = {
        **common,
        "timestamp": "2026-12-01T00:20:00Z",
        "temperature": "6.00",
        "unit": "C",
    }
    rows = [
        {
            **common,
            "timestamp": "2026-12-01T00:00:00Z",
            "temperature": "41.45",
            "unit": "F",
        },
        {
            **common,
            "timestamp": "2026-12-01T00:05:00Z",
            "temperature": "15.00",  # outside product limit, inside physical range
            "unit": "C",
        },
        at_20,
        dict(at_20),  # exact duplicate
        {**at_20, "temperature": "7.00"},  # same identity, conflicting value
        {
            **common,
            "timestamp": "2026-12-01T00:25:00Z",
            "temperature": "not-a-number",
            "unit": "C",
        },
        {
            **common,
            "timestamp": "",
            "temperature": "7.00",
            "unit": "C",
        },
        {
            **common,
            "timestamp": "2026-12-01T00:50:00Z",
            "temperature": "7.00",
            "unit": "C",
        },
    ]
    with (dataset / "temperature_readings" / "temperature_readings.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "shipment_id", "logger_id", "timestamp", "temperature", "unit",
                "product_id", "lane", "carrier",
            ),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)
    return dataset, shipment_id


def test_sample_import_rerun_and_provenance(isolated_database_session, tmp_path: Path) -> None:
    connection = isolated_database_session
    dataset = _copy_sample_with_unique_ids(_SAMPLE, tmp_path / "isolated-sample")
    first = ingest_bronze_dataset(dataset, batch_size=127)

    assert first.data_quality_checks_written >= 5
    assert not first.has_failures
    assert first.products_inserted == 5
    assert first.shipments_inserted == 10
    assert first.readings_inserted == 1467

    with (dataset / "products" / "products.csv").open(
        "r", encoding="utf-8", newline=""
    ) as handle:
        product_ids = [int(row["product_id"]) for row in csv.DictReader(handle)]
    with (dataset / "shipments" / "shipments.csv").open(
        "r", encoding="utf-8", newline=""
    ) as handle:
        shipment_ids = [row["shipment_id"] for row in csv.DictReader(handle)]
    assert _count_where(connection, Product, Product.product_id.in_(product_ids)) == 5
    assert _count_where(connection, Shipment, Shipment.shipment_id.in_(shipment_ids)) == 10

    source_path = dataset / "temperature_readings" / "temperature_readings.csv"
    _, sample_checksums = _dataset_fingerprint(dataset)
    source_checksum = sample_checksums["temperature_readings"]
    assert _count_where(
        connection, LoggerReading, LoggerReading.source_file_sha256 == source_checksum
    ) == 1467

    celsius = connection.execute(
        select(
            LoggerReading.source_temperature,
            LoggerReading.temperature_celsius,
            LoggerReading.recorded_at,
            LoggerReading.source_file_sha256,
            LoggerReading.source_file_path,
            LoggerReading.source_record_number,
        )
        .where(
            LoggerReading.source_unit == "F",
            LoggerReading.source_file_sha256 == source_checksum,
        )
        .limit(1)
    ).one()
    assert celsius.temperature_celsius == normalize_temperature(
        celsius.source_temperature, "F"
    )
    assert celsius.recorded_at.tzinfo is not None
    assert celsius.recorded_at.utcoffset().total_seconds() == 0
    with source_path.open("rb") as handle:
        assert celsius.source_file_sha256 == hashlib.file_digest(handle, "sha256").hexdigest()
    assert celsius.source_file_path == "temperature_readings/temperature_readings.csv"
    with source_path.open("r", encoding="utf-8", newline="") as handle:
        source_reader = csv.DictReader(handle)
        source_row = next(
            row
            for number, row in enumerate(source_reader, start=1)
            if number == celsius.source_record_number
        )
    assert Decimal(source_row["temperature"]) == celsius.source_temperature
    assert source_row["unit"] == "F"

    _verify_checksum_idempotency(connection, dataset, expected_readings=1467)


def test_gap_checks_are_ordered_persisted_and_idempotent(
    isolated_database_session, tmp_path: Path
) -> None:
    connection = isolated_database_session
    dataset = tmp_path / "gap-dataset"
    shipment_ids, accepted_readings = _write_gap_fixture_dataset(dataset)

    first = ingest_bronze_dataset(dataset, batch_size=3)
    assert first.readings_inserted == accepted_readings == 9
    assert first.check_statuses["readings_validation"] == "FAIL"
    assert first.check_statuses["reading_gap_detection"] == "WARN"
    assert _count_where(
        connection, LoggerReading, LoggerReading.shipment_id.in_(shipment_ids)
    ) == accepted_readings  # gap detection does not synthesize rows

    fingerprint, _ = _dataset_fingerprint(dataset)
    persisted = connection.execute(
        select(
            DataQualityCheck.shipment_id,
            DataQualityCheck.check_status,
            DataQualityCheck.failed_records_count,
            DataQualityCheck.details,
        ).where(
            DataQualityCheck.check_name == "reading_gap_detection",
            DataQualityCheck.shipment_id.in_(shipment_ids),
        )
    ).all()
    checks = {row.shipment_id: row for row in persisted}
    assert set(checks) == set(shipment_ids)
    assert all(row.check_status == "WARN" for row in checks.values())
    assert [checks[shipment_id].failed_records_count for shipment_id in shipment_ids] == [2, 1]
    assert all(
        checks[shipment_id].details["dataset_fingerprint"] == fingerprint
        for shipment_id in shipment_ids
    )
    assert [
        gap["gap_minutes"] for gap in checks[shipment_ids[0]].details["gaps"]
    ] == ["20", "20"]
    assert [
        gap["gap_minutes"] for gap in checks[shipment_ids[1]].details["gaps"]
    ] == ["20"]  # the exact 15-minute interval is not flagged

    source_hash = _dataset_fingerprint(dataset)[1]["temperature_readings"]
    normalized_row = connection.execute(
        select(
            LoggerReading.source_temperature,
            LoggerReading.source_unit,
            LoggerReading.temperature_celsius,
            LoggerReading.recorded_at,
        ).where(
            LoggerReading.shipment_id == shipment_ids[0],
            LoggerReading.source_file_sha256 == source_hash,
            LoggerReading.source_unit == "F",
        )
    ).one()
    assert normalized_row.source_temperature == Decimal("41.45")
    assert normalized_row.source_unit == "F"
    assert normalized_row.temperature_celsius == Decimal("5.2500")
    assert normalized_row.recorded_at.utcoffset() == timedelta(0)

    dq_count_before = _count(connection, DataQualityCheck)
    gap_results_before = {
        shipment_id: (
            checks[shipment_id].check_status,
            checks[shipment_id].failed_records_count,
            checks[shipment_id].details,
        )
        for shipment_id in shipment_ids
    }
    second = ingest_bronze_dataset(dataset, batch_size=4)
    assert second.readings_inserted == 0
    assert second.exact_duplicate_readings == accepted_readings
    assert second.check_statuses["reading_gap_detection"] == "WARN"
    assert _count(connection, DataQualityCheck) == dq_count_before
    persisted_after = connection.execute(
        select(
            DataQualityCheck.shipment_id,
            DataQualityCheck.check_status,
            DataQualityCheck.failed_records_count,
            DataQualityCheck.details,
        ).where(
            DataQualityCheck.check_name == "reading_gap_detection",
            DataQualityCheck.shipment_id.in_(shipment_ids),
        )
    ).all()
    gap_results_after = {
        row.shipment_id: (row.check_status, row.failed_records_count, row.details)
        for row in persisted_after
    }
    assert gap_results_after == gap_results_before


def test_mixed_quality_dataset_ingests_and_reruns_idempotently(
    isolated_database_session, tmp_path: Path
) -> None:
    connection = isolated_database_session
    dataset, shipment_id = _write_mixed_quality_dataset(tmp_path / "mixed-dataset")
    source_fingerprint, source_checksums = _dataset_fingerprint(dataset)

    first = ingest_bronze_dataset(dataset, batch_size=20)

    assert first.products_inserted == 1
    assert first.shipments_inserted == 1
    assert first.readings_inserted == 4
    assert first.exact_duplicate_readings == 1
    assert first.conflicting_readings == 1
    assert first.invalid_records == 3  # two invalid rows plus the conflicting duplicate
    assert first.check_statuses["readings_validation"] == "FAIL"
    assert first.check_statuses["reading_deduplication"] == "FAIL"
    assert first.check_statuses["physical_temperature_range"] == "PASS"
    assert first.check_statuses["reading_gap_detection"] == "WARN"

    persisted = connection.execute(
        select(
            LoggerReading.reading_id,
            LoggerReading.recorded_at,
            LoggerReading.source_temperature,
            LoggerReading.source_unit,
            LoggerReading.temperature_celsius,
            LoggerReading.source_file_sha256,
            LoggerReading.source_file_path,
            LoggerReading.source_record_number,
        )
        .where(LoggerReading.shipment_id == shipment_id)
        .order_by(LoggerReading.recorded_at, LoggerReading.reading_id)
    ).all()
    assert len(persisted) == 4
    assert [row.source_record_number for row in persisted] == [1, 2, 3, 8]
    fahrenheit = persisted[0]
    assert fahrenheit.source_temperature == Decimal("41.45")
    assert fahrenheit.source_unit == "F"
    assert fahrenheit.temperature_celsius == Decimal("5.2500")
    assert fahrenheit.recorded_at == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert fahrenheit.source_file_sha256 == source_checksums["temperature_readings"]
    assert fahrenheit.source_file_path == "temperature_readings/temperature_readings.csv"

    # This valid physical reading exceeds the product's 2–8 C storage range and
    # remains in Silver; the ingestion pipeline applies the sensor physical range.
    excursion = persisted[1]
    assert excursion.recorded_at == datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc)
    assert excursion.temperature_celsius == Decimal("15.0000")
    assert _count_where(
        connection, LoggerReading, LoggerReading.shipment_id == shipment_id
    ) == 4

    dq_rows = connection.execute(
        select(
            DataQualityCheck.check_name,
            DataQualityCheck.check_status,
            DataQualityCheck.failed_records_count,
            DataQualityCheck.details,
        )
    ).all()
    source_dq = {
        row.check_name: row
        for row in dq_rows
        if row.details.get("dataset_fingerprint") == source_fingerprint
    }
    assert len(source_dq) == 10  # nine dataset checks and one shipment gap check
    assert source_dq["readings_validation"].check_status == "FAIL"
    assert source_dq["readings_validation"].failed_records_count == 2
    assert source_dq["reading_deduplication"].check_status == "FAIL"
    assert source_dq["reading_deduplication"].failed_records_count == 1
    assert source_dq["physical_temperature_range"].check_status == "PASS"
    assert source_dq["physical_temperature_range"].failed_records_count == 0
    gap_check = source_dq["reading_gap_detection"]
    assert gap_check.check_status == "WARN"
    assert gap_check.failed_records_count == 1
    assert gap_check.details["gaps"] == [{
        "from_timestamp": "2026-12-01T00:20:00.000000Z",
        "to_timestamp": "2026-12-01T00:50:00.000000Z",
        "gap_minutes": "30",
    }]

    readings_before = _reading_snapshot(connection)
    dq_count_before = _count(connection, DataQualityCheck)
    gap_result_before = (
        gap_check.check_status,
        gap_check.failed_records_count,
        gap_check.details,
    )
    second = ingest_bronze_dataset(dataset, batch_size=20)
    readings_after = _reading_snapshot(connection)

    assert second.readings_inserted == 0
    assert second.exact_duplicate_readings == 5  # one in-file duplicate and four stored rows
    assert second.conflicting_readings == 1
    assert second.invalid_records == 3
    assert readings_after.count == readings_before.count
    assert readings_after.sha256 == readings_before.sha256
    assert _count(connection, DataQualityCheck) == dq_count_before

    dq_rows_after = connection.execute(
        select(
            DataQualityCheck.check_name,
            DataQualityCheck.check_status,
            DataQualityCheck.failed_records_count,
            DataQualityCheck.details,
        )
    ).all()
    source_dq_after = {
        row.check_name: row
        for row in dq_rows_after
        if row.details.get("dataset_fingerprint") == source_fingerprint
    }
    assert len(source_dq_after) == 10  # the same DQ entries were updated, not duplicated
    assert source_dq_after["readings_validation"].check_status == "FAIL"
    assert source_dq_after["readings_validation"].failed_records_count == 2
    assert source_dq_after["reading_deduplication"].check_status == "FAIL"
    assert source_dq_after["reading_deduplication"].failed_records_count == 1
    gap_result_after = (
        source_dq_after["reading_gap_detection"].check_status,
        source_dq_after["reading_gap_detection"].failed_records_count,
        source_dq_after["reading_gap_detection"].details,
    )
    assert gap_result_after == gap_result_before


@pytest.mark.skipif(
    os.environ.get("COLDCHAIN_VERIFY_FULL_DATASET") != "1",
    reason="set COLDCHAIN_VERIFY_FULL_DATASET=1 to run the full-profile database checksum test",
)
def test_full_profile_checksum_idempotency(
    isolated_database_session, tmp_path: Path
) -> None:
    generated = generate_dataset(
        get_profile_config("full", seed=42, output_dir=tmp_path / "full-profile")
    )
    _prefix_full_dataset_ids(generated.output_dir)
    expected_readings = generated.metadata["counts"]["readings"]
    first = ingest_bronze_dataset(generated.output_dir, batch_size=5000)
    assert not first.has_failures
    assert first.readings_inserted in {0, expected_readings}

    _verify_checksum_idempotency(
        isolated_database_session,
        generated.output_dir,
        expected_readings=expected_readings,
    )


def test_exact_duplicate_is_skipped_and_conflicting_duplicate_is_reported(
    isolated_database_session, tmp_path: Path
) -> None:
    dataset = _copy_sample_with_unique_ids(_SAMPLE, tmp_path / "dataset")

    readings_path = dataset / "temperature_readings" / "temperature_readings.csv"
    with readings_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames
        rows = iter(reader)
        exact = next(rows)
        conflicting = next(rows)
    conflicting["temperature"] = str(Decimal(conflicting["temperature"]) + Decimal("1.00"))
    with readings_path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, lineterminator="\n")
        writer.writerow(exact)
        writer.writerow(conflicting)

    report = ingest_bronze_dataset(dataset, batch_size=101)
    assert report.readings_inserted + report.exact_duplicate_readings == 1468
    assert report.exact_duplicate_readings >= 1
    assert report.conflicting_readings == 1
    assert report.has_failures
    fingerprint, _ = _dataset_fingerprint(dataset)
    dq_rows = isolated_database_session.execute(
        select(DataQualityCheck.check_status, DataQualityCheck.details).where(
            DataQualityCheck.check_name == "reading_deduplication"
        )
    ).all()
    assert any(
        status == "FAIL" and details.get("dataset_fingerprint") == fingerprint
        for status, details in dq_rows
    )


def test_physical_range_and_unknown_shipment_are_persisted_as_quality_failures(
    isolated_database_session, tmp_path: Path
) -> None:
    dataset = _copy_sample_with_unique_ids(_SAMPLE, tmp_path / "dataset")

    readings_path = dataset / "temperature_readings" / "temperature_readings.csv"
    with readings_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames
        rows = iter(reader)
        outside_range = next(rows)
        unknown_shipment = next(rows)
    outside_range["unit"] = "C"
    outside_range["temperature"] = "61.00"
    unknown_shipment["shipment_id"] = "UNKNOWN-SHIPMENT"
    with readings_path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, lineterminator="\n")
        writer.writerow(outside_range)
        writer.writerow(unknown_shipment)

    report = ingest_bronze_dataset(dataset, batch_size=89)
    assert report.readings_inserted + report.exact_duplicate_readings == 1467
    assert report.check_statuses["physical_temperature_range"] == "FAIL"
    assert report.check_statuses["reading_shipment_references"] == "FAIL"
    fingerprint, _ = _dataset_fingerprint(dataset)
    persisted = isolated_database_session.execute(
        select(
            DataQualityCheck.check_name,
            DataQualityCheck.check_status,
            DataQualityCheck.details,
        )
    ).all()
    checks_for_source = {
        name: status
        for name, status, details in persisted
        if details.get("dataset_fingerprint") == fingerprint
    }
    assert checks_for_source["physical_temperature_range"] == "FAIL"
    assert checks_for_source["reading_shipment_references"] == "FAIL"


def test_database_exception_rolls_back_import(isolated_database_session, monkeypatch) -> None:
    connection = isolated_database_session
    counts_before = tuple(
        _count(connection, model)
        for model in (Product, Shipment, LoggerReading, DataQualityCheck)
    )

    @contextmanager
    def failing_session_scope():
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            with session.begin():
                yield session
                raise RuntimeError("forced rollback verification")

    monkeypatch.setattr(bronze_to_silver, "session_scope", failing_session_scope)
    with pytest.raises(RuntimeError, match="forced rollback"):
        ingest_bronze_dataset(_SAMPLE, batch_size=200)

    counts_after = tuple(
        _count(connection, model)
        for model in (Product, Shipment, LoggerReading, DataQualityCheck)
    )
    assert counts_after == counts_before
