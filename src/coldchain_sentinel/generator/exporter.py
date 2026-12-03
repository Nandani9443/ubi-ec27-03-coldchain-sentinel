"""Streaming CSV/JSON exporters, SHA-256 checksums, and dataset metadata writer."""

from __future__ import annotations

import csv
import hashlib
import json
import random
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from coldchain_sentinel.generator.config import (
    CSV_FIELDNAMES_PRODUCTS,
    CSV_FIELDNAMES_READINGS,
    CSV_FIELDNAMES_SHIPMENTS,
    DATASET_VERSION,
    GENERATOR_VERSION,
    GeneratorConfig,
)
from coldchain_sentinel.generator.generator import (
    build_product_records,
    build_shipment_plans,
    iter_shipment_readings,
)
from coldchain_sentinel.generator.models import GeneratedFileInfo, GenerationStats

_IO_BUFFER_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class GenerationResult:
    """Summary returned after generating and writing a complete dataset."""

    output_dir: Path
    metadata_path: Path
    metadata: dict[str, Any]
    files: tuple[GeneratedFileInfo, ...]


def compute_sha256(file_path: Path) -> str:
    """Compute the SHA-256 hex digest of a file using streaming reads."""
    with file_path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _write_csv_rows(
    file_path: Path,
    fieldnames: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> None:
    """Write a small list of dict records to CSV with deterministic LF line endings."""
    with file_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _write_json_file(file_path: Path, payload: Any) -> None:
    """Write a JSON payload with deterministic formatting and LF line endings."""
    with file_path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")


def _file_info(
    file_path: Path,
    output_dir: Path,
    file_format: str,
    record_count: int,
) -> GeneratedFileInfo:
    """Collect size, relative path, record count, and SHA-256 digest for a written file."""
    return GeneratedFileInfo(
        filename=file_path.name,
        relative_path=file_path.relative_to(output_dir).as_posix(),
        format=file_format,
        record_count=record_count,
        size_bytes=file_path.stat().st_size,
        sha256=compute_sha256(file_path),
    )


def generate_dataset(config: GeneratorConfig) -> GenerationResult:
    """Generate products, shipments, readings, checksums, and dataset_metadata.json."""
    output_dir = config.output_dir
    products_dir = output_dir / "products"
    shipments_dir = output_dir / "shipments"
    readings_dir = output_dir / "temperature_readings"

    for directory in (output_dir, products_dir, shipments_dir, readings_dir):
        directory.mkdir(parents=True, exist_ok=True)

    rng = random.Random(config.seed)
    products = build_product_records(config)
    product_map = {p.product_id: p for p in config.products}
    plans = build_shipment_plans(config, rng)

    stats = GenerationStats(
        products_count=len(products),
        shipments_count=len(plans),
    )

    product_dicts = [asdict(p) for p in products]
    shipment_dicts = [asdict(plan.shipment) for plan in plans]

    products_csv_path = products_dir / "products.csv"
    products_json_path = products_dir / "products.json"
    shipments_csv_path = shipments_dir / "shipments.csv"
    shipments_json_path = shipments_dir / "shipments.json"
    readings_csv_path = readings_dir / "temperature_readings.csv"
    readings_json_path = readings_dir / "temperature_readings.json"
    metadata_path = output_dir / "dataset_metadata.json"

    _write_csv_rows(products_csv_path, CSV_FIELDNAMES_PRODUCTS, product_dicts)
    _write_json_file(products_json_path, product_dicts)
    _write_csv_rows(shipments_csv_path, CSV_FIELDNAMES_SHIPMENTS, shipment_dicts)
    _write_json_file(shipments_json_path, shipment_dicts)

    # Stream temperature readings row-by-row to both CSV and standard JSON array in O(1) memory
    with (
        readings_csv_path.open("w", encoding="utf-8", newline="", buffering=_IO_BUFFER_BYTES) as csv_f,
        readings_json_path.open(
            "w", encoding="utf-8", newline="\n", buffering=_IO_BUFFER_BYTES
        ) as json_f,
    ):
        csv_writer = csv.writer(csv_f, lineterminator="\n")
        csv_writer.writerow(CSV_FIELDNAMES_READINGS)

        json_f.write("[\n")
        is_first_reading = True

        for plan in plans:
            product_cfg = product_map[plan.shipment.product_id]
            for reading in iter_shipment_readings(plan, product_cfg, config, rng, stats):
                csv_writer.writerow(
                    (
                        reading.shipment_id,
                        reading.logger_id,
                        reading.timestamp,
                        f"{reading.temperature:.2f}",
                        reading.unit,
                        reading.product_id,
                        reading.lane,
                        reading.carrier,
                    )
                )
                if not is_first_reading:
                    json_f.write(",\n")
                else:
                    is_first_reading = False
                json_f.write("  ")
                json_f.write(
                    json.dumps(
                        {
                            "shipment_id": reading.shipment_id,
                            "logger_id": reading.logger_id,
                            "timestamp": reading.timestamp,
                            "temperature": reading.temperature,
                            "unit": reading.unit,
                            "product_id": reading.product_id,
                            "lane": reading.lane,
                            "carrier": reading.carrier,
                        },
                        separators=(",", ":"),
                    )
                )

        json_f.write("\n]\n")

    data_files = (
        _file_info(products_csv_path, output_dir, "csv", stats.products_count),
        _file_info(products_json_path, output_dir, "json", stats.products_count),
        _file_info(shipments_csv_path, output_dir, "csv", stats.shipments_count),
        _file_info(shipments_json_path, output_dir, "json", stats.shipments_count),
        _file_info(readings_csv_path, output_dir, "csv", stats.readings_count),
        _file_info(readings_json_path, output_dir, "json", stats.readings_count),
    )

    metadata: dict[str, Any] = {
        "dataset_version": DATASET_VERSION,
        "generator_version": GENERATOR_VERSION,
        "profile": config.profile,
        "seed": config.seed,
        "deterministic": True,
        "reading_interval_minutes": config.interval_minutes,
        "counts": {
            "products": stats.products_count,
            "shipments": stats.shipments_count,
            "readings": stats.readings_count,
            "scenarios": dict(sorted(stats.scenario_counts.items())),
            "units": dict(sorted(stats.unit_counts.items())),
            "anomalies": {
                "enabled": config.anomalies.enabled,
                "missing_readings_injected": stats.missing_readings_injected,
                "duplicate_readings_injected": stats.duplicate_readings_injected,
                "invalid_units_injected": stats.invalid_units_injected,
            },
        },
        "output_formats": ["csv", "json"],
        "generation_config": config.to_serializable_dict(),
        "files": [asdict(info) for info in data_files],
    }

    _write_json_file(metadata_path, metadata)

    return GenerationResult(
        output_dir=output_dir,
        metadata_path=metadata_path,
        metadata=metadata,
        files=data_files,
    )
