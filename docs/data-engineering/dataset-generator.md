# ColdChain Sentinel — Synthetic Dataset Generator

## 1. Overview

The synthetic dataset generator produces reproducible Bronze-layer vaccine cold-chain datasets (`products`, `shipments`, `temperature_readings`, and `dataset_metadata.json`) in **CSV** and **standard JSON** (valid JSON array) formats.

Source package: `src/coldchain_sentinel/generator/`

- `config.py` — Dataclass configurations (`ProductConfig`, `ExcursionScenarioConfig`, `AnomalyConfig`, `GeneratorConfig`), dynamic Bronze path helper (`default_bronze_output_dir`), and named presets (`sample`, `full`).
- `models.py` — Typed, slotted record dataclasses (`ProductRecord`, `ShipmentRecord`, `TemperatureReading`, `ShipmentPlan`, `GeneratedFileInfo`, `GenerationStats`).
- `scenarios.py` — Deterministic scenario allocation, unit assignment, excursion window placement, and Celsius temperature simulation.
- `generator.py` — Shipment planning and streaming 5-minute reading generation.
- `exporter.py` — Streaming CSV and standard JSON array export, SHA-256 checksum computation, and `dataset_metadata.json` serialization.
- `cli.py` / `__main__.py` — Command-line interface.

---

## 2. Alignment with Project Assumptions

The generator strictly follows [assumption.md](file:///c:/Users/risha/OneDrive/Desktop/ColdChainSentinel/docs/database/assumption.md), [ER-diagram.md](file:///c:/Users/risha/OneDrive/Desktop/ColdChainSentinel/docs/database/ER-diagram.md), and [HLD.md](file:///c:/Users/risha/OneDrive/Desktop/ColdChainSentinel/docs/architecture/HLD.md):

- **One product per shipment:** Each shipment carries exactly one `product_id`, while a product may be carried by multiple shipments.
- **One unique logger per shipment:** Each shipment is paired 1:1 with a unique `logger_id`.
- **Required raw reading fields:** Every reading emits `shipment_id`, `logger_id`, `timestamp`, `temperature`, `unit`, `product_id`, `lane`, and `carrier`.
- **Celsius limits, raw mixed units:** Product `min_temperature` and `max_temperature` limits are defined in Celsius (`°C`). Raw readings are emitted in either `C` or `F` (~70% `C` / ~30% `F` by default). Fahrenheit readings are **not** converted back to Celsius during generation; unit normalization belongs to the Silver layer.
- **Raw excursion injection:** Excursions are injected directly into the raw reading stream rather than pre-computing Gold metrics.
- **Memory-efficient streaming:** Temperature readings are streamed shipment-by-shipment directly to `temperature_readings.csv` and `temperature_readings.json` (written incrementally as a valid JSON array with `[\n`, comma-delimited objects, and `\n]\n`) using buffered file I/O, so 1.5M+ readings never need to remain in memory.

---

## 3. Generation Logic & Scenarios

### 3.1 Fictional Vaccine Products

Five configurable vaccine products (`product_id` `1`–`5`) represent varied cold-chain stability bands:

| `product_id` | `product_name` | `min_temperature` (°C) | `max_temperature` (°C) | Profile |
|---:|---|---:|---:|---|
| 1 | `VaxGuard-Alpha` | 2.0 | 8.0 | Standard refrigerated (2–8 °C) |
| 2 | `ImmunoShield-Beta` | 2.0 | 8.0 | Standard refrigerated (2–8 °C) |
| 3 | `CryoVax-Gamma` | -25.0 | -15.0 | Frozen (-20 °C nominal) |
| 4 | `UltraCold-Delta` | -80.0 | -60.0 | Ultra-cold (-70 °C nominal) |
| 5 | `AeroMune-Epsilon` | 2.0 | 8.0 | Standard refrigerated (2–8 °C) |

### 3.2 Reading Cadence & Excursion Injection

- **Interval:** Readings are generated every `5` minutes (`interval_minutes = 5`) from `dispatch_time` through `delivery_time`.
- **Scenario allocation:** Shipments are assigned scenarios via deterministic largest-remainder allocation and seeded shuffling across six scenarios:
  - `normal` (default weight `0.40`): Temperature stays strictly inside `[min_temperature, max_temperature]` with bounded Gaussian variation around the midpoint.
  - `short_high` (`0.15`): A single brief high-temperature excursion window (3–6 readings, 15–30 min).
  - `long_high` (`0.15`): A sustained high-temperature excursion window (16–42 readings in full runs; bounded proportionally for shorter sample shipments).
  - `short_low` (`0.10`): A single brief low-temperature excursion below `min_temperature`, only for products whose G1 rules permit LOW excursions.
  - `long_low` (`0.10`): A sustained low-temperature excursion below `min_temperature`, only for products whose G1 rules permit LOW excursions.
  - `multiple` (`0.10`): Two to three non-overlapping excursion windows within the same shipment; each direction is selected from that product's permitted G1 excursion directions.
- **Smooth excursion curve:** Inside an excursion window, temperatures follow a sine-shaped ramp-up, peak, and ramp-down curve strictly outside the product's Celsius limits (at least `0.85 °C` beyond the breached threshold).
- **Product-specific directions:** The generator loads `config/product_stability_rules.json`; it does not duplicate those rules. UltraCold-Delta has no LOW band, so LOW-only scenarios are reassigned to the same HIGH short/long shape and its multiple-event windows use HIGH only. Duration limits do not shorten or remove generated excursions.
- **Physical range:** Normal sample and full datasets remain within Silver's existing `-80 °C` to `60 °C` physical range. The generator does not clip readings or emit deliberate invalid-temperature records; invalid-temperature cases belong in separate, opt-in Silver test fixtures.

### 3.3 Optional Data-Quality Anomalies

Data-quality anomalies are **disabled by default** (`AnomalyConfig(enabled=False)`). When enabled via configuration or `--enable-anomalies`, the generator can inject:
- **Missing readings** (`--missing-rate`): Drops interior readings to simulate logger gaps.
- **Duplicate readings** (`--duplicate-rate`): Emits duplicate consecutive records.
- **Invalid units** (`--invalid-unit-rate`): Replaces `"C"`/`"F"` with invalid values (`"K"`, `"CELSIUS"`, `"UNKNOWN"`, `""`).

---

## 4. Reproducibility, Seeds, and Checksums

- **Isolated RNG:** All randomness flows through an isolated `random.Random(seed)` instance (never Python's global `random` state).
- **Deterministic timestamps:** Dispatch times are anchored to `GeneratorConfig.base_start_time` (`2026-10-01T00:00:00Z`), avoiding wall-clock `datetime.now()` calls.
- **Deterministic serialization:** All CSV and JSON files are written in UTF-8 with explicit LF (`\n`) line endings so outputs are byte-for-byte identical across platforms for the same seed and configuration.
- **SHA-256 checksums & metadata:** Each run computes streaming SHA-256 digests (`hashlib.file_digest`) and byte sizes for all exported CSV and JSON files and records them in `dataset_metadata.json` alongside:
  - `dataset_version` and `generator_version`
  - `seed` and `profile`
  - `counts` (`products`, `shipments`, `readings`, scenario breakdown, unit breakdown, anomaly counts)
  - `output_formats` (`["csv", "json"]`)
  - `generation_config`
  - `files` (`filename`, `relative_path`, `format`, `record_count`, `size_bytes`, `sha256`)
- **Generator version:** Product-aware direction generation is generator version `1.1.0`. The existing checked-in sample files are preserved as generated data from their recorded version; regeneration with changed logic may produce different data. Use a separate `--output-dir` when generating a replacement sample so the existing sample directory is not overwritten.

---

## 5. Final Bronze Folder Structure

By default, generated files are organized dynamically under `data/bronze/v<dataset_version>/seed_<seed>/<profile>/`:

```text
data/
└── bronze/
    └── v1.0.0/
        └── seed_42/
            └── sample/
                ├── products/
                │   ├── products.csv
                │   └── products.json
                ├── shipments/
                │   ├── shipments.csv
                │   └── shipments.json
                ├── temperature_readings/
                │   ├── temperature_readings.csv
                │   └── temperature_readings.json
                └── dataset_metadata.json
```

Passing `--output-dir <path>` overrides the root folder while preserving the `products/`, `shipments/`, `temperature_readings/`, and `dataset_metadata.json` layout inside it.

---

## 6. Execution Commands

### Sample Profile (5 products, 10 shipments, ~1,000–2,000 readings)

```powershell
$env:PYTHONPATH = "src"
python -m coldchain_sentinel.generator --profile sample --seed 42
```

### Full Profile (5 products, 500 shipments, ~1.5M readings)

```powershell
$env:PYTHONPATH = "src"
python -m coldchain_sentinel.generator --profile full --seed 42
```

### Custom Output Directory Override

```powershell
$env:PYTHONPATH = "src"
python -m coldchain_sentinel.generator --profile sample --seed 42 --output-dir data/bronze/custom_run
```

### Sample Regeneration Without Replacing the Existing Sample

```powershell
$env:PYTHONPATH = "src"
python -m coldchain_sentinel.generator --profile sample --seed 42 --output-dir data/bronze/v1.0.0/seed_42/sample-generator-1.1.0
```

### Optional Anomaly Injection Example

```powershell
$env:PYTHONPATH = "src"
python -m coldchain_sentinel.generator --profile sample --seed 42 --enable-anomalies --missing-rate 0.01 --duplicate-rate 0.01 --invalid-unit-rate 0.005
```

### Running Tests

```powershell
python -m pytest -v
```

### Opt-in Full-Profile Validation

The ordinary test run skips the resource-intensive full-profile validation. This check generates the full profile twice into a temporary test directory, compares file hashes, and streams CSV/JSON counts and temperature checks without loading the readings into memory.

```powershell
$env:COLDCHAIN_RUN_FULL_GENERATOR_VALIDATION = "1"
python -m pytest tests/test_generator_full.py -q
Remove-Item Env:\COLDCHAIN_RUN_FULL_GENERATOR_VALIDATION
```
