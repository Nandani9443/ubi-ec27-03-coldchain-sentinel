"""Pydantic response schemas for the public API."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class ShipmentResponse(BaseModel):
    """Shipment fields used by frontend shipment listings."""

    model_config = ConfigDict(from_attributes=True)

    shipment_id: str
    product_id: int
    logger_id: str
    lane: str
    carrier: str
    origin: str
    destination: str
    dispatch_time: datetime
    delivery_time: datetime | None


class ProductResponse(BaseModel):
    """Product information returned with a shipment detail response."""

    model_config = ConfigDict(from_attributes=True)

    product_id: int
    product_name: str
    min_temperature_c: Decimal
    max_temperature_c: Decimal
    description: str


class ShipmentDetailResponse(ShipmentResponse):
    """Shipment detail with its related product."""

    product: ProductResponse


class ExcursionResponse(BaseModel):
    """Persisted Gold continuous-episode record."""

    model_config = ConfigDict(from_attributes=True)

    excursion_id: int
    shipment_id: str
    start_time: datetime
    end_time: datetime | None
    duration_minutes: Decimal | None
    min_temperature_c: Decimal
    max_temperature_c: Decimal
    excursion_type: str
    episode_status: str


class ShipmentSummaryResponse(BaseModel):
    """Persisted Gold metrics and product-rule status for one shipment."""

    model_config = ConfigDict(from_attributes=True)

    summary_id: int
    shipment_id: str
    total_readings: int
    excursion_count: int
    total_time_out_of_range_minutes: Decimal
    peak_temperature_c: Decimal | None
    mkt_celsius: Decimal | None
    product_rule_status: str
    processed_at: datetime


class UploadResponse(BaseModel):
    """Outcome and safe processing counts for an uploaded logger file."""

    status: str
    shipment_id: str
    original_filename: str
    file_format: str
    sha256: str
    message: str
    silver_status: str = "NOT_RUN"
    gold_status: str = "NOT_RUN"
    product_rule_status: str | None = None
    readings_inserted: int = 0
    exact_duplicate_readings: int = 0
    conflicting_readings: int = 0
    invalid_records: int = 0
    resolved_quality_findings: int = 0
