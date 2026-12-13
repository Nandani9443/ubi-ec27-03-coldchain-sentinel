"""Automated pytest suite for the ColdChain Sentinel synthetic dataset generator."""

from __future__ import annotations

import csv
import hashlib
import json
import random
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from coldchain_sentinel.generator import (
    DATASET_VERSION,
    AnomalyConfig,
    DEFAULT_PRODUCTS,
    ExcursionScenarioConfig,
    GENERATOR_VERSION,
    GeneratorConfig,
    default_bronze_output_dir,
    generate_dataset,
    get_profile_config,
)
from coldchain_sentinel.generator.cli import main as cli_main
from coldchain_sentinel.generator.scenarios import build_excursion_windows


def _to_celsius(value: float, unit: str) -> float:
    if unit == "C":
        return value
    if unit == "F":
        return (value - 32.0) * 5.0 / 9.0
    raise ValueError(f"Unexpected unit: {unit}")


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _load_json(path: Path) -> object:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _count_excursion_runs(flags: list[bool]) -> int:
    runs = 0
    in_run = False
    for flag in flags:
        if flag and not in_run:
            runs += 1
            in_run = True
        elif not flag:
            in_run = False
    return runs


def test_default_bronze_folder_structure_reflects_version_seed_and_profile() -> None:
    """Verify default Bronze paths organize by dataset version, seed, and profile."""
    sample_42 = get_profile_config("sample", seed=42)
    sample_99 = get_profile_config("sample", seed=99)
    full_42 = get_profile_config("full", seed=42)

    assert sample_42.output_dir == Path(f"data/bronze/v{DATASET_VERSION}/seed_42/sample")
    assert sample_99.output_dir == Path(f"data/bronze/v{DATASET_VERSION}/seed_99/sample")
    assert full_42.output_dir == Path(f"data/bronze/v{DATASET_VERSION}/seed_42/full")
    assert default_bronze_output_dir("sample", 7) == Path(
        f"data/bronze/v{DATASET_VERSION}/seed_7/sample"
    )


def test_shipment_product_and_logger_cardinality(tmp_path: Path) -> None:
    """Confirm 1 product per shipment, 1 unique logger per shipment, and product reuse."""
    config = get_profile_config("sample", seed=42, output_dir=tmp_path / "sample")
    result = generate_dataset(config)

    products = _load_json(result.output_dir / "products" / "products.json")
    shipments = _load_json(result.output_dir / "shipments" / "shipments.json")
    assert isinstance(products, list)
    assert isinstance(shipments, list)

    product_ids = {p["product_id"] for p in products}
    assert len(product_ids) == 5

    assigned_products: list[int] = []
    assigned_loggers: list[str] = []
    for s in shipments:
        # Each shipment references exactly one scalar product_id and one logger_id
        assert isinstance(s["product_id"], int)
        assert s["product_id"] in product_ids
        assert isinstance(s["logger_id"], str) and s["logger_id"]
        assigned_products.append(s["product_id"])
        assigned_loggers.append(s["logger_id"])

    # Every shipment has a unique logger
    assert len(set(assigned_loggers)) == len(shipments)
    # Multiple shipments share products (product_id is NOT unique per shipment)
    counts_per_product = Counter(assigned_products)
    assert any(count > 1 for count in counts_per_product.values())


def test_sample_profile_structure_and_associations(tmp_path: Path) -> None:
    """Verify folder layout, unique IDs, 5-min intervals, required fields, and units."""
    config = get_profile_config("sample", seed=42, output_dir=tmp_path / "sample")
    result = generate_dataset(config)

    products_dir = result.output_dir / "products"
    shipments_dir = result.output_dir / "shipments"
    readings_dir = result.output_dir / "temperature_readings"

    assert (products_dir / "products.csv").exists()
    assert (products_dir / "products.json").exists()
    assert (shipments_dir / "shipments.csv").exists()
    assert (shipments_dir / "shipments.json").exists()
    assert (readings_dir / "temperature_readings.csv").exists()
    assert (readings_dir / "temperature_readings.json").exists()
    assert (result.output_dir / "dataset_metadata.json").exists()
    assert list(result.output_dir.rglob("*.jsonl")) == []

    products = _load_json(products_dir / "products.json")
    shipments = _load_json(shipments_dir / "shipments.json")
    readings = _load_json(readings_dir / "temperature_readings.json")
    assert isinstance(products, list)
    assert isinstance(shipments, list)
    assert isinstance(readings, list)

    assert len(products) == 5
    assert len(shipments) == 10
    assert 1000 <= len(readings) <= 2000

    product_ids = [p["product_id"] for p in products]
    product_names = [p["product_name"] for p in products]
    assert len(set(product_ids)) == 5
    assert len(set(product_names)) == 5
    for p in products:
        assert p["min_temperature"] < p["max_temperature"]

    shipment_ids = [s["shipment_id"] for s in shipments]
    logger_ids = [s["logger_id"] for s in shipments]
    assert len(set(shipment_ids)) == len(shipments)
    assert len(set(logger_ids)) == len(shipments)

    product_by_id = {p["product_id"]: p for p in products}
    shipment_by_id = {s["shipment_id"]: s for s in shipments}
    for s in shipments:
        assert s["product_id"] in product_by_id
        assert s["dispatch_time"] <= s["delivery_time"]

    readings_by_shipment: dict[str, list[dict[str, object]]] = defaultdict(list)
    observed_units: set[str] = set()
    required_keys = {
        "shipment_id",
        "logger_id",
        "timestamp",
        "temperature",
        "unit",
        "product_id",
        "lane",
        "carrier",
    }

    for r in readings:
        assert set(r.keys()) == required_keys
        s = shipment_by_id[str(r["shipment_id"])]
        assert r["logger_id"] == s["logger_id"]
        assert r["product_id"] == s["product_id"]
        assert r["lane"] == s["lane"]
        assert r["carrier"] == s["carrier"]
        assert r["unit"] in {"C", "F"}
        observed_units.add(str(r["unit"]))
        readings_by_shipment[str(r["shipment_id"])].append(r)

    assert observed_units == {"C", "F"}

    for sid, s_readings in readings_by_shipment.items():
        s = shipment_by_id[sid]
        assert s_readings[0]["timestamp"] == s["dispatch_time"]
        assert s_readings[-1]["timestamp"] == s["delivery_time"]
        timestamps = [
            datetime.fromisoformat(str(item["timestamp"]).replace("Z", "+00:00"))
            for item in s_readings
        ]
        for prev_ts, next_ts in zip(timestamps, timestamps[1:]):
            assert next_ts - prev_ts == timedelta(minutes=5)


def test_injected_excursions_and_raw_fahrenheit_preservation(tmp_path: Path) -> None:
    """Verify actual excursions exist, include high/low/multiple, and keep raw F values."""
    config = get_profile_config("sample", seed=42, output_dir=tmp_path / "sample")
    result = generate_dataset(config)

    products_list = _load_json(result.output_dir / "products" / "products.json")
    shipments = _load_json(result.output_dir / "shipments" / "shipments.json")
    readings = _load_json(result.output_dir / "temperature_readings" / "temperature_readings.json")
    assert isinstance(products_list, list)
    assert isinstance(shipments, list)
    assert isinstance(readings, list)

    products = {p["product_id"]: p for p in products_list}
    readings_by_shipment: dict[str, list[dict[str, object]]] = defaultdict(list)
    for r in readings:
        readings_by_shipment[str(r["shipment_id"])].append(r)

    has_normal_shipment = False
    has_high_excursion = False
    has_low_excursion = False
    has_multiple_excursions = False
    has_raw_fahrenheit_above_c_limit = False
    ultracold_low_excursion = False

    for s in shipments:
        product = products[s["product_id"]]
        min_c = float(product["min_temperature"])
        max_c = float(product["max_temperature"])

        out_flags: list[bool] = []
        shipment_high = False
        shipment_low = False

        for r in readings_by_shipment[s["shipment_id"]]:
            raw_temp = float(r["temperature"])
            unit = str(r["unit"])
            temp_c = _to_celsius(raw_temp, unit)
            assert -80.0 <= temp_c <= 60.0

            if unit == "F" and min_c >= 0.0 and raw_temp > max_c:
                has_raw_fahrenheit_above_c_limit = True

            is_high = temp_c > max_c
            is_low = temp_c < min_c
            if s["product_id"] == 4 and is_low:
                ultracold_low_excursion = True
            shipment_high = shipment_high or is_high
            shipment_low = shipment_low or is_low
            out_flags.append(is_high or is_low)

        runs = _count_excursion_runs(out_flags)
        if runs == 0:
            has_normal_shipment = True
        if shipment_high:
            has_high_excursion = True
        if shipment_low:
            has_low_excursion = True
        if runs >= 2:
            has_multiple_excursions = True

    assert has_normal_shipment
    assert has_high_excursion
    assert has_low_excursion
    assert has_multiple_excursions
    assert has_raw_fahrenheit_above_c_limit
    assert ultracold_low_excursion is False


def test_ultracold_low_only_assignment_becomes_short_high(tmp_path: Path) -> None:
    """A forbidden LOW scenario retains its short-event shape as HIGH."""
    config = GeneratorConfig(
        profile="custom",
        seed=42,
        num_shipments=3,
        min_readings_per_shipment=60,
        max_readings_per_shipment=60,
        products=(DEFAULT_PRODUCTS[3],),
        excursions=ExcursionScenarioConfig(scenario_weights={"short_low": 1.0}),
        output_dir=tmp_path / "ultracold",
    )

    result = generate_dataset(config)

    assert result.metadata["counts"]["scenarios"] == {"short_high": 3}
    readings = _load_json(result.output_dir / "temperature_readings" / "temperature_readings.json")
    assert isinstance(readings, list)
    celsius_values = [_to_celsius(float(row["temperature"]), str(row["unit"])) for row in readings]
    assert all(value >= -80.0 for value in celsius_values)
    assert any(value > -60.0 for value in celsius_values)


def test_multiple_scenario_respects_product_permitted_directions() -> None:
    windows = build_excursion_windows(
        "multiple",
        180,
        ExcursionScenarioConfig(),
        random.Random(42),
        permitted_directions=("high",),
    )

    assert len(windows) >= 2
    assert {window.direction for window in windows} == {"high"}


def test_multiple_scenario_with_only_low_permitted_uses_low_windows() -> None:
    windows = build_excursion_windows(
        "multiple",
        180,
        ExcursionScenarioConfig(),
        random.Random(42),
        permitted_directions=("low",),
    )

    assert len(windows) >= 2
    assert {window.direction for window in windows} == {"low"}


def test_multiple_scenario_with_both_directions_permitted_uses_only_them() -> None:
    permitted_directions = ("high", "low")
    windows = build_excursion_windows(
        "multiple",
        180,
        ExcursionScenarioConfig(),
        random.Random(42),
        permitted_directions=permitted_directions,
    )

    assert len(windows) >= 2
    assert {window.direction for window in windows} <= set(permitted_directions)


def test_csv_json_consistency_and_metadata_checksums(tmp_path: Path) -> None:
    """Verify CSV and standard JSON exports match record-for-record and checksums validate."""
    config = get_profile_config("sample", seed=42, output_dir=tmp_path / "sample")
    result = generate_dataset(config)

    # Products consistency
    prod_csv = _read_csv(result.output_dir / "products" / "products.csv")
    prod_json = _load_json(result.output_dir / "products" / "products.json")
    assert isinstance(prod_json, list)
    assert len(prod_csv) == len(prod_json)
    for row_csv, row_json in zip(prod_csv, prod_json):
        assert int(row_csv["product_id"]) == row_json["product_id"]
        assert row_csv["product_name"] == row_json["product_name"]
        assert float(row_csv["min_temperature"]) == row_json["min_temperature"]
        assert float(row_csv["max_temperature"]) == row_json["max_temperature"]
        assert row_csv["description"] == row_json["description"]

    # Shipments consistency
    ship_csv = _read_csv(result.output_dir / "shipments" / "shipments.csv")
    ship_json = _load_json(result.output_dir / "shipments" / "shipments.json")
    assert isinstance(ship_json, list)
    assert len(ship_csv) == len(ship_json)
    for row_csv, row_json in zip(ship_csv, ship_json):
        assert row_csv["shipment_id"] == row_json["shipment_id"]
        assert int(row_csv["product_id"]) == row_json["product_id"]
        assert row_csv["logger_id"] == row_json["logger_id"]
        assert row_csv["lane"] == row_json["lane"]
        assert row_csv["carrier"] == row_json["carrier"]
        assert row_csv["origin"] == row_json["origin"]
        assert row_csv["destination"] == row_json["destination"]
        assert row_csv["dispatch_time"] == row_json["dispatch_time"]
        assert row_csv["delivery_time"] == row_json["delivery_time"]

    # Readings consistency
    read_csv = _read_csv(result.output_dir / "temperature_readings" / "temperature_readings.csv")
    read_json = _load_json(result.output_dir / "temperature_readings" / "temperature_readings.json")
    assert isinstance(read_json, list)
    assert len(read_csv) == len(read_json)
    for row_csv, row_json in zip(read_csv, read_json):
        assert row_csv["shipment_id"] == row_json["shipment_id"]
        assert row_csv["logger_id"] == row_json["logger_id"]
        assert row_csv["timestamp"] == row_json["timestamp"]
        assert float(row_csv["temperature"]) == row_json["temperature"]
        assert row_csv["unit"] == row_json["unit"]
        assert int(row_csv["product_id"]) == row_json["product_id"]
        assert row_csv["lane"] == row_json["lane"]
        assert row_csv["carrier"] == row_json["carrier"]

    # Metadata & SHA-256 checksums
    metadata = _load_json(result.metadata_path)
    assert isinstance(metadata, dict)
    assert metadata["output_formats"] == ["csv", "json"]
    assert metadata["counts"]["products"] == len(prod_json)
    assert metadata["counts"]["shipments"] == len(ship_json)
    assert metadata["counts"]["readings"] == len(read_json)
    assert len(metadata["files"]) == 6

    for entry in metadata["files"]:
        assert entry["format"] in {"csv", "json"}
        file_path = result.output_dir / entry["relative_path"]
        assert file_path.exists()
        with file_path.open("rb") as handle:
            actual_sha = hashlib.file_digest(handle, "sha256").hexdigest()
        assert actual_sha == entry["sha256"]
        assert file_path.stat().st_size == entry["size_bytes"]


def test_reproducibility_same_seed_and_different_seeds(tmp_path: Path) -> None:
    """Same seed produces identical bytes; different seeds produce different outputs."""
    out_a = tmp_path / "run_a"
    out_b = tmp_path / "run_b"
    out_c = tmp_path / "run_c"

    res_a = generate_dataset(get_profile_config("sample", seed=42, output_dir=out_a))
    res_b = generate_dataset(get_profile_config("sample", seed=42, output_dir=out_b))
    res_c = generate_dataset(get_profile_config("sample", seed=99, output_dir=out_c))

    assert res_a.metadata["generator_version"] == GENERATOR_VERSION
    assert res_b.metadata["generator_version"] == GENERATOR_VERSION
    assert res_c.metadata["generator_version"] == GENERATOR_VERSION

    for file_a, file_b in zip(res_a.files, res_b.files):
        assert file_a.relative_path == file_b.relative_path
        assert file_a.sha256 == file_b.sha256
        assert (out_a / file_a.relative_path).read_bytes() == (
            out_b / file_b.relative_path
        ).read_bytes()

    sha_map_a = {f.relative_path: f.sha256 for f in res_a.files}
    sha_map_c = {f.relative_path: f.sha256 for f in res_c.files}
    assert (
        sha_map_a["temperature_readings/temperature_readings.csv"]
        != sha_map_c["temperature_readings/temperature_readings.csv"]
    )
    assert (
        sha_map_a["temperature_readings/temperature_readings.json"]
        != sha_map_c["temperature_readings/temperature_readings.json"]
    )
    assert sha_map_a["shipments/shipments.csv"] != sha_map_c["shipments/shipments.csv"]


def test_optional_data_quality_anomalies(tmp_path: Path) -> None:
    """Verify optional anomalies are off by default and work when explicitly enabled."""
    clean_res = generate_dataset(
        get_profile_config("sample", seed=42, output_dir=tmp_path / "clean")
    )
    assert clean_res.metadata["counts"]["anomalies"]["enabled"] is False
    assert clean_res.metadata["counts"]["anomalies"]["missing_readings_injected"] == 0
    assert clean_res.metadata["counts"]["anomalies"]["duplicate_readings_injected"] == 0
    assert clean_res.metadata["counts"]["anomalies"]["invalid_units_injected"] == 0

    anomaly_cfg = AnomalyConfig(
        enabled=True,
        missing_reading_rate=0.05,
        duplicate_reading_rate=0.05,
        invalid_unit_rate=0.05,
    )
    dirty_cfg = GeneratorConfig(
        profile="custom",
        seed=42,
        num_shipments=5,
        min_readings_per_shipment=60,
        max_readings_per_shipment=80,
        output_dir=tmp_path / "dirty",
        anomalies=anomaly_cfg,
    )
    dirty_res = generate_dataset(dirty_cfg)
    anomaly_stats = dirty_res.metadata["counts"]["anomalies"]
    assert anomaly_stats["enabled"] is True
    assert anomaly_stats["missing_readings_injected"] > 0
    assert anomaly_stats["duplicate_readings_injected"] > 0
    assert anomaly_stats["invalid_units_injected"] > 0


def test_full_profile_configuration_targets() -> None:
    """Validate full profile configuration meets >=500 shipments and ~1.5M reading target."""
    full_cfg = get_profile_config("full", seed=42)
    assert full_cfg.num_shipments >= 500
    assert full_cfg.interval_minutes == 5
    avg_readings = (
        full_cfg.min_readings_per_shipment + full_cfg.max_readings_per_shipment
    ) / 2.0
    expected_total = full_cfg.num_shipments * avg_readings
    assert 1_400_000 <= expected_total <= 1_600_000


def test_cli_sample_execution(tmp_path: Path) -> None:
    """Smoke-test the CLI entry point with the sample profile."""
    out_dir = tmp_path / "cli_sample"
    exit_code = cli_main(["--profile", "sample", "--seed", "42", "--output-dir", str(out_dir)])
    assert exit_code == 0
    assert (out_dir / "dataset_metadata.json").exists()
    assert (out_dir / "products" / "products.csv").exists()
    assert (out_dir / "products" / "products.json").exists()
    assert (out_dir / "shipments" / "shipments.csv").exists()
    assert (out_dir / "shipments" / "shipments.json").exists()
    assert (out_dir / "temperature_readings" / "temperature_readings.csv").exists()
    assert (out_dir / "temperature_readings" / "temperature_readings.json").exists()
