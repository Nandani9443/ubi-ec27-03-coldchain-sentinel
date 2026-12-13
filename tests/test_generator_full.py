"""Opt-in, bounded-memory validation for the 1.5M-reading generator profile."""

from __future__ import annotations

import csv
import json
import os
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

from coldchain_sentinel.generator import generate_dataset, get_profile_config
from coldchain_sentinel.generator.exporter import compute_sha256
from coldchain_sentinel.pipeline.excursion_detection import classify_temperature
from coldchain_sentinel.product_stability import load_product_stability_rules

_RUN_FULL_VALIDATION = "COLDCHAIN_RUN_FULL_GENERATOR_VALIDATION"
_PHYSICAL_MIN_C = Decimal("-80")
_PHYSICAL_MAX_C = Decimal("60")


def _celsius(value: str, unit: str) -> Decimal:
    temperature = Decimal(value)
    if unit == "C":
        return temperature
    if unit == "F":
        return (temperature - Decimal("32")) * Decimal("5") / Decimal("9")
    raise AssertionError(f"Unexpected generated unit: {unit!r}")


def _json_array_line_count(path: Path) -> int:
    """Count the exporter's one-object-per-line JSON array without loading it."""
    with path.open("r", encoding="utf-8") as handle:
        return sum(1 for line in handle if line.startswith("  {"))


@pytest.mark.skipif(
    os.environ.get(_RUN_FULL_VALIDATION) != "1",
    reason=f"Set {_RUN_FULL_VALIDATION}=1 to run the resource-intensive full-profile check.",
)
def test_full_profile_streaming_validation_and_reproducibility(tmp_path: Path) -> None:
    config = get_profile_config("full", seed=42, output_dir=tmp_path / "full_seed_42")

    first = generate_dataset(config)
    first_hashes = {item.relative_path: item.sha256 for item in first.files}
    second = generate_dataset(config)
    second_hashes = {item.relative_path: item.sha256 for item in second.files}

    assert first_hashes == second_hashes
    assert first.metadata == second.metadata

    products = json.loads((second.output_dir / "products" / "products.json").read_text())
    shipments = json.loads((second.output_dir / "shipments" / "shipments.json").read_text())
    product_ids = {int(product["product_id"]) for product in products}
    shipment_by_id = {str(row["shipment_id"]): int(row["product_id"]) for row in shipments}
    assert len(shipments) == 500
    assert len(product_ids) == 5

    rules = load_product_stability_rules()
    rules_by_id = {rule.product_id: rule for rule in rules.products}
    reading_counts: Counter[str] = Counter()
    direction_counts: dict[int, Counter[str]] = {
        product_id: Counter() for product_id in product_ids
    }
    current_shipment: str | None = None
    current_product_id: int | None = None
    current_rule = None
    current_direction: str | None = None
    event_reading_count = 0
    event_all_permitted = True
    short_event_count = 0
    long_event_count = 0
    within_limit_event_count = 0
    over_limit_event_count = 0
    permitted_event_count = 0
    out_of_band_event_count = 0
    ultracold_low_reading_count = 0

    def finish_event() -> None:
        nonlocal event_reading_count, event_all_permitted
        nonlocal short_event_count, long_event_count
        nonlocal within_limit_event_count, over_limit_event_count
        nonlocal permitted_event_count, out_of_band_event_count
        if current_direction is None or current_rule is None or not event_reading_count:
            return
        if 3 <= event_reading_count <= 6:
            short_event_count += 1
        if 16 <= event_reading_count <= 42:
            long_event_count += 1
        duration_minutes = Decimal(event_reading_count * 5)
        limit = current_rule.maximum_single_event
        within_limit = (
            duration_minutes <= limit.minutes
            if limit.inclusive
            else duration_minutes < limit.minutes
        )
        within_limit_event_count += int(within_limit)
        over_limit_event_count += int(not within_limit)
        permitted_event_count += int(event_all_permitted)
        out_of_band_event_count += int(not event_all_permitted)
        event_reading_count = 0
        event_all_permitted = True

    readings_csv = second.output_dir / "temperature_readings" / "temperature_readings.csv"
    with readings_csv.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            shipment_id = row["shipment_id"]
            product_id = shipment_by_id[shipment_id]
            rule = rules_by_id[product_id]
            temperature_c = _celsius(row["temperature"], row["unit"])
            assert _PHYSICAL_MIN_C <= temperature_c <= _PHYSICAL_MAX_C
            classification = classify_temperature(temperature_c, rule)
            direction = (
                classification.direction.value
                if classification.direction is not None
                else None
            )

            if product_id == 4 and direction == "LOW":
                ultracold_low_reading_count += 1

            reading_counts[shipment_id] += 1
            if shipment_id != current_shipment:
                finish_event()
                current_shipment = shipment_id
                current_product_id = product_id
                current_rule = rule
                current_direction = None
            assert current_product_id == product_id

            if direction != current_direction:
                finish_event()
                current_direction = direction
            if direction is not None:
                event_reading_count += 1
                event_all_permitted = (
                    event_all_permitted
                    and classification.within_permitted_band is True
                )
                direction_counts[product_id][direction] += 1

    finish_event()

    assert len(reading_counts) == 500
    assert all(2_880 <= count <= 3_120 for count in reading_counts.values())
    total_readings = sum(reading_counts.values())
    assert 1_440_000 <= total_readings <= 1_560_000
    assert ultracold_low_reading_count == 0
    for product_id in product_ids - {4}:
        assert direction_counts[product_id]["HIGH"] > 0
        assert direction_counts[product_id]["LOW"] > 0
    assert short_event_count > 0
    assert long_event_count > 0
    assert within_limit_event_count > 0
    assert over_limit_event_count > 0
    assert permitted_event_count > 0
    assert out_of_band_event_count > 0

    readings_json = second.output_dir / "temperature_readings" / "temperature_readings.json"
    assert _json_array_line_count(readings_json) == total_readings
    assert second.metadata["counts"]["shipments"] == 500
    assert second.metadata["counts"]["readings"] == total_readings
    assert second.metadata["output_formats"] == ["csv", "json"]
    for file_info in second.metadata["files"]:
        file_path = second.output_dir / file_info["relative_path"]
        assert compute_sha256(file_path) == file_info["sha256"]
    reading_file_counts = [
        file_info["record_count"]
        for file_info in second.metadata["files"]
        if file_info["relative_path"].startswith("temperature_readings/")
    ]
    assert reading_file_counts == [total_readings, total_readings]
