"""Typed data models for synthetic ColdChain Sentinel records and generation metadata."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ProductRecord:
    """Serializable vaccine product record aligned with the PRODUCTS entity."""

    product_id: int
    product_name: str
    min_temperature: float
    max_temperature: float
    description: str


@dataclass(frozen=True, slots=True)
class ShipmentRecord:
    """Serializable shipment record aligned with the SHIPMENTS entity."""

    shipment_id: str
    product_id: int
    logger_id: str
    lane: str
    carrier: str
    origin: str
    destination: str
    dispatch_time: str
    delivery_time: str


@dataclass(frozen=True, slots=True)
class TemperatureReading:
    """Serializable raw temperature reading aligned with Bronze dataset requirements."""

    shipment_id: str
    logger_id: str
    timestamp: str
    temperature: float
    unit: str
    product_id: int
    lane: str
    carrier: str


@dataclass(frozen=True, slots=True)
class ExcursionWindow:
    """Planned temperature excursion interval within a shipment's reading sequence."""

    start_index: int
    end_index: int  # exclusive
    direction: str  # "high" or "low"
    peak_delta_c: float


@dataclass(frozen=True, slots=True)
class ShipmentPlan:
    """Internal generation plan for one shipment and its reading stream."""

    shipment: ShipmentRecord
    num_readings: int
    scenario: str
    unit: str
    permitted_directions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GeneratedFileInfo:
    """Checksum and size details for a single generated output file."""

    filename: str
    relative_path: str
    format: str
    record_count: int
    size_bytes: int
    sha256: str


@dataclass(slots=True)
class GenerationStats:
    """Mutable counters accumulated while streaming dataset generation."""

    products_count: int = 0
    shipments_count: int = 0
    readings_count: int = 0
    scenario_counts: dict[str, int] = field(default_factory=dict)
    unit_counts: dict[str, int] = field(default_factory=dict)
    missing_readings_injected: int = 0
    duplicate_readings_injected: int = 0
    invalid_units_injected: int = 0
