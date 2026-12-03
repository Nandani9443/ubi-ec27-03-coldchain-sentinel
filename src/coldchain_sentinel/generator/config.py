"""Configuration models and profile presets for the synthetic dataset generator."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DATASET_VERSION = "1.0.0"
GENERATOR_VERSION = "1.0.0"

CSV_FIELDNAMES_PRODUCTS = (
    "product_id",
    "product_name",
    "min_temperature",
    "max_temperature",
    "description",
)

CSV_FIELDNAMES_SHIPMENTS = (
    "shipment_id",
    "product_id",
    "logger_id",
    "lane",
    "carrier",
    "origin",
    "destination",
    "dispatch_time",
    "delivery_time",
)

CSV_FIELDNAMES_READINGS = (
    "shipment_id",
    "logger_id",
    "timestamp",
    "temperature",
    "unit",
    "product_id",
    "lane",
    "carrier",
)


@dataclass(frozen=True, slots=True)
class ProductConfig:
    """Configuration for a fictional vaccine product and its Celsius storage range."""

    product_id: int
    product_name: str
    min_temperature: float
    max_temperature: float
    description: str

    def __post_init__(self) -> None:
        if self.product_id <= 0:
            raise ValueError(f"product_id must be positive, got {self.product_id}")
        if not self.product_name.strip():
            raise ValueError("product_name must not be empty")
        if self.min_temperature >= self.max_temperature:
            raise ValueError(
                f"min_temperature ({self.min_temperature}) must be lower than "
                f"max_temperature ({self.max_temperature}) for {self.product_name}"
            )


@dataclass(frozen=True, slots=True)
class LaneConfig:
    """Shipping lane metadata pairing lane code with origin and destination."""

    lane: str
    origin: str
    destination: str


@dataclass(frozen=True, slots=True)
class ExcursionScenarioConfig:
    """Configuration controlling synthetic temperature excursion mix and severity."""

    scenario_weights: dict[str, float] = field(
        default_factory=lambda: {
            "normal": 0.40,
            "short_high": 0.15,
            "long_high": 0.15,
            "short_low": 0.10,
            "long_low": 0.10,
            "multiple": 0.10,
        }
    )
    short_min_readings: int = 3
    short_max_readings: int = 6
    long_min_readings: int = 16
    long_max_readings: int = 42
    multiple_min_events: int = 2
    multiple_max_events: int = 3
    short_min_delta_c: float = 2.0
    short_max_delta_c: float = 5.5
    long_min_delta_c: float = 3.5
    long_max_delta_c: float = 10.5

    def __post_init__(self) -> None:
        allowed = {"normal", "short_high", "long_high", "short_low", "long_low", "multiple"}
        unknown = set(self.scenario_weights) - allowed
        if unknown:
            raise ValueError(f"Unsupported excursion scenario names: {sorted(unknown)}")
        if not self.scenario_weights or sum(self.scenario_weights.values()) <= 0:
            raise ValueError("scenario_weights must have a positive sum")
        if any(w < 0 for w in self.scenario_weights.values()):
            raise ValueError("scenario_weights cannot contain negative weights")
        if self.short_min_readings < 1 or self.short_max_readings < self.short_min_readings:
            raise ValueError("Invalid short excursion reading bounds")
        if self.long_min_readings < 1 or self.long_max_readings < self.long_min_readings:
            raise ValueError("Invalid long excursion reading bounds")
        if self.multiple_min_events < 2 or self.multiple_max_events < self.multiple_min_events:
            raise ValueError("Invalid multiple excursion event bounds")


@dataclass(frozen=True, slots=True)
class AnomalyConfig:
    """Optional data-quality anomaly injection settings (disabled by default)."""

    enabled: bool = False
    missing_reading_rate: float = 0.0
    duplicate_reading_rate: float = 0.0
    invalid_unit_rate: float = 0.0
    invalid_units: tuple[str, ...] = ("K", "CELSIUS", "UNKNOWN", "")

    def __post_init__(self) -> None:
        for name, rate in (
            ("missing_reading_rate", self.missing_reading_rate),
            ("duplicate_reading_rate", self.duplicate_reading_rate),
            ("invalid_unit_rate", self.invalid_unit_rate),
        ):
            if not 0.0 <= rate < 1.0:
                raise ValueError(f"{name} must be in [0.0, 1.0), got {rate}")
        if self.enabled and not self.invalid_units:
            raise ValueError("invalid_units must not be empty when anomalies are enabled")


DEFAULT_PRODUCTS: tuple[ProductConfig, ...] = (
    ProductConfig(
        product_id=1,
        product_name="VaxGuard-Alpha",
        min_temperature=2.0,
        max_temperature=8.0,
        description="Refrigerated viral-vector vaccine requiring standard 2 C to 8 C cold chain.",
    ),
    ProductConfig(
        product_id=2,
        product_name="ImmunoShield-Beta",
        min_temperature=2.0,
        max_temperature=8.0,
        description="Adjuvanted recombinant protein vaccine stored between 2 C and 8 C.",
    ),
    ProductConfig(
        product_id=3,
        product_name="CryoVax-Gamma",
        min_temperature=-25.0,
        max_temperature=-15.0,
        description="Frozen mRNA suspension vaccine maintained at -25 C to -15 C.",
    ),
    ProductConfig(
        product_id=4,
        product_name="UltraCold-Delta",
        min_temperature=-80.0,
        max_temperature=-60.0,
        description="Ultra-cold lyophilized mRNA vaccine requiring -80 C to -60 C dry-ice transit.",
    ),
    ProductConfig(
        product_id=5,
        product_name="AeroMune-Epsilon",
        min_temperature=2.0,
        max_temperature=8.0,
        description="Pediatric conjugate vaccine requiring strict freeze protection at 2 C to 8 C.",
    ),
)

DEFAULT_LANES: tuple[LaneConfig, ...] = (
    LaneConfig("US-EWR -> DE-FRA", "Newark, NJ (EWR)", "Frankfurt, Germany (FRA)"),
    LaneConfig("BE-BRU -> US-ORD", "Brussels, Belgium (BRU)", "Chicago, IL (ORD)"),
    LaneConfig("CH-ZRH -> SG-SIN", "Zurich, Switzerland (ZRH)", "Singapore (SIN)"),
    LaneConfig("IN-HYD -> GB-LHR", "Hyderabad, India (HYD)", "London, UK (LHR)"),
    LaneConfig("DE-FRA -> JP-NRT", "Frankfurt, Germany (FRA)", "Tokyo, Japan (NRT)"),
    LaneConfig("US-IND -> CA-YYZ", "Indianapolis, IN (IND)", "Toronto, Canada (YYZ)"),
    LaneConfig("NL-AMS -> AU-SYD", "Amsterdam, Netherlands (AMS)", "Sydney, Australia (SYD)"),
    LaneConfig("IE-DUB -> BR-GRU", "Dublin, Ireland (DUB)", "Sao Paulo, Brazil (GRU)"),
)

DEFAULT_CARRIERS: tuple[str, ...] = (
    "AeroCold Logistics",
    "PolarFreight Express",
    "MedLine Air Cargo",
    "CryoTransit Global",
    "VaxCourier International",
)


def default_bronze_output_dir(
    profile: str,
    seed: int,
    dataset_version: str = DATASET_VERSION,
) -> Path:
    """Build the default Bronze directory path partitioned by version, seed, and profile."""
    return Path("data") / "bronze" / f"v{dataset_version}" / f"seed_{seed}" / profile


@dataclass(frozen=True, slots=True)
class GeneratorConfig:
    """Top-level configuration for synthetic ColdChain Sentinel dataset generation."""

    profile: str = "sample"
    seed: int = 42
    num_shipments: int = 10
    min_readings_per_shipment: int = 120
    max_readings_per_shipment: int = 180
    interval_minutes: int = 5
    fahrenheit_shipment_ratio: float = 0.30
    base_start_time: str = "2026-10-01T00:00:00Z"
    output_dir: Path = field(default_factory=lambda: default_bronze_output_dir("sample", 42))
    products: tuple[ProductConfig, ...] = DEFAULT_PRODUCTS
    lanes: tuple[LaneConfig, ...] = DEFAULT_LANES
    carriers: tuple[str, ...] = DEFAULT_CARRIERS
    excursions: ExcursionScenarioConfig = field(default_factory=ExcursionScenarioConfig)
    anomalies: AnomalyConfig = field(default_factory=AnomalyConfig)

    def __post_init__(self) -> None:
        if self.num_shipments < 1:
            raise ValueError("num_shipments must be at least 1")
        if self.min_readings_per_shipment < 10:
            raise ValueError("min_readings_per_shipment must be at least 10")
        if self.max_readings_per_shipment < self.min_readings_per_shipment:
            raise ValueError("max_readings_per_shipment must be >= min_readings_per_shipment")
        if self.interval_minutes <= 0:
            raise ValueError("interval_minutes must be positive")
        if not 0.0 <= self.fahrenheit_shipment_ratio <= 1.0:
            raise ValueError("fahrenheit_shipment_ratio must be in [0.0, 1.0]")
        if not self.products:
            raise ValueError("At least one product must be configured")
        product_ids = [p.product_id for p in self.products]
        product_names = [p.product_name for p in self.products]
        if len(set(product_ids)) != len(product_ids):
            raise ValueError("Configured products must have unique product_id values")
        if len(set(product_names)) != len(product_names):
            raise ValueError("Configured products must have unique product_name values")
        if not self.lanes:
            raise ValueError("At least one shipping lane must be configured")
        if not self.carriers:
            raise ValueError("At least one carrier must be configured")

    def to_serializable_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of the configuration."""
        data = asdict(self)
        data["output_dir"] = self.output_dir.as_posix()
        return data


def get_profile_config(
    profile: str,
    *,
    seed: int = 42,
    output_dir: Path | None = None,
    anomalies: AnomalyConfig | None = None,
) -> GeneratorConfig:
    """Build a GeneratorConfig for a named generation profile ('sample' or 'full')."""
    normalized = profile.strip().lower()
    anomaly_cfg = anomalies if anomalies is not None else AnomalyConfig()

    if normalized == "sample":
        return GeneratorConfig(
            profile="sample",
            seed=seed,
            num_shipments=10,
            min_readings_per_shipment=120,
            max_readings_per_shipment=180,
            interval_minutes=5,
            fahrenheit_shipment_ratio=0.30,
            output_dir=(
                output_dir
                if output_dir is not None
                else default_bronze_output_dir("sample", seed)
            ),
            anomalies=anomaly_cfg,
        )
    if normalized == "full":
        return GeneratorConfig(
            profile="full",
            seed=seed,
            num_shipments=500,
            min_readings_per_shipment=2880,
            max_readings_per_shipment=3120,
            interval_minutes=5,
            fahrenheit_shipment_ratio=0.30,
            output_dir=(
                output_dir
                if output_dir is not None
                else default_bronze_output_dir("full", seed)
            ),
            anomalies=anomaly_cfg,
        )
    raise ValueError(f"Unknown profile '{profile}'. Expected 'sample' or 'full'.")
