"""SQLAlchemy 2.0 mappings for the initial six ColdChain Sentinel tables."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from coldchain_sentinel.database.base import Base


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("product_name", name="uq_products_product_name"),
        CheckConstraint(
            "min_temperature_c < max_temperature_c",
            name="ck_products_temperature_range",
        ),
    )

    product_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_name: Mapped[str] = mapped_column(String(100), nullable=False)
    min_temperature_c: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    max_temperature_c: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    shipments: Mapped[list[Shipment]] = relationship(back_populates="product")


class Shipment(Base):
    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("logger_id", name="uq_shipments_logger_id"),
        CheckConstraint(
            "delivery_time IS NULL OR delivery_time >= dispatch_time",
            name="ck_shipments_delivery_after_dispatch",
        ),
        Index("ix_shipments_product_id", "product_id"),
        Index("ix_shipments_lane_dispatch_time", "lane", "dispatch_time"),
    )

    shipment_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    product_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey(
            "products.product_id", ondelete="RESTRICT", onupdate="RESTRICT"
        ),
        nullable=False,
    )
    logger_id: Mapped[str] = mapped_column(String(32), nullable=False)
    lane: Mapped[str] = mapped_column(String(100), nullable=False)
    carrier: Mapped[str] = mapped_column(String(100), nullable=False)
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    destination: Mapped[str] = mapped_column(Text, nullable=False)
    dispatch_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivery_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    product: Mapped[Product] = relationship(back_populates="shipments")
    logger_readings: Mapped[list[LoggerReading]] = relationship(
        back_populates="shipment"
    )
    excursions: Mapped[list[Excursion]] = relationship(back_populates="shipment")
    summary: Mapped[ShipmentExcursionSummary | None] = relationship(
        back_populates="shipment", uselist=False
    )
    data_quality_checks: Mapped[list[DataQualityCheck]] = relationship(
        back_populates="shipment"
    )


class LoggerReading(Base):
    __tablename__ = "logger_readings"
    __table_args__ = (
        UniqueConstraint(
            "shipment_id", "recorded_at", name="uq_logger_readings_shipment_time"
        ),
        UniqueConstraint(
            "source_file_sha256",
            "source_record_number",
            name="uq_logger_readings_source_record",
        ),
        CheckConstraint("source_unit IN ('C', 'F')", name="ck_logger_readings_source_unit"),
        CheckConstraint(
            "source_record_number > 0", name="ck_logger_readings_source_record_number"
        ),
        CheckConstraint(
            "source_file_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_logger_readings_source_sha256",
        ),
    )

    reading_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    shipment_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey(
            "shipments.shipment_id", ondelete="RESTRICT", onupdate="RESTRICT"
        ),
        nullable=False,
    )
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_temperature: Mapped[Decimal] = mapped_column(Numeric(7, 2), nullable=False)
    source_unit: Mapped[str] = mapped_column(String(1), nullable=False)
    temperature_celsius: Mapped[Decimal] = mapped_column(Numeric(7, 4), nullable=False)
    source_file_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_record_number: Mapped[int] = mapped_column(BigInteger, nullable=False)

    shipment: Mapped[Shipment] = relationship(back_populates="logger_readings")


class Excursion(Base):
    __tablename__ = "excursions"
    __table_args__ = (
        CheckConstraint("end_time IS NULL OR end_time >= start_time", name="ck_excursions_end_after_start"),
        CheckConstraint("duration_minutes IS NULL OR duration_minutes >= 0", name="ck_excursions_duration_nonnegative"),
        CheckConstraint(
            "min_temperature_c <= max_temperature_c",
            name="ck_excursions_temperature_order",
        ),
        CheckConstraint(
            "excursion_type = 'OUT_OF_RANGE'", name="ck_excursions_type"
        ),
        CheckConstraint("episode_status IN ('COMPLETE', 'GAP_AFFECTED', 'INCOMPLETE')", name="ck_excursions_episode_status"),
        CheckConstraint("(episode_status = 'INCOMPLETE' AND end_time IS NULL AND duration_minutes IS NULL) OR (episode_status IN ('COMPLETE', 'GAP_AFFECTED') AND end_time IS NOT NULL AND duration_minutes IS NOT NULL)", name="ck_excursions_episode_values"),
        UniqueConstraint(
            "shipment_id",
            "start_time",
            "end_time",
            "excursion_type",
            name="uq_excursions_shipment_window_type",
        ),
        Index("ix_excursions_shipment_start_time", "shipment_id", "start_time"),
    )

    excursion_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    shipment_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey(
            "shipments.shipment_id", ondelete="RESTRICT", onupdate="RESTRICT"
        ),
        nullable=False,
    )
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_minutes: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    min_temperature_c: Mapped[Decimal] = mapped_column(Numeric(7, 4), nullable=False)
    max_temperature_c: Mapped[Decimal] = mapped_column(Numeric(7, 4), nullable=False)
    excursion_type: Mapped[str] = mapped_column(String(12), nullable=False)
    episode_status: Mapped[str] = mapped_column(String(12), nullable=False)

    shipment: Mapped[Shipment] = relationship(back_populates="excursions")


class ShipmentExcursionSummary(Base):
    __tablename__ = "shipment_excursion_summary"
    __table_args__ = (
        UniqueConstraint("shipment_id", name="uq_shipment_excursion_summary_shipment"),
        CheckConstraint("total_readings >= 0", name="ck_summary_total_readings_nonnegative"),
        CheckConstraint("excursion_count >= 0", name="ck_summary_excursion_count_nonnegative"),
        CheckConstraint(
            "total_time_out_of_range_minutes >= 0",
            name="ck_summary_out_of_range_nonnegative",
        ),
        CheckConstraint(
            "product_rule_status IN ('PASS', 'FAIL', 'NOT_EVALUATED')",
            name="ck_summary_product_rule_status",
        ),
        Index("ix_summary_product_rule_status", "product_rule_status"),
    )

    summary_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    shipment_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey(
            "shipments.shipment_id", ondelete="RESTRICT", onupdate="RESTRICT"
        ),
        nullable=False,
    )
    total_readings: Mapped[int] = mapped_column(Integer, nullable=False)
    excursion_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total_time_out_of_range_minutes: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False
    )
    peak_temperature_c: Mapped[Decimal | None] = mapped_column(Numeric(7, 4), nullable=True)
    mkt_celsius: Mapped[Decimal | None] = mapped_column(Numeric(7, 4), nullable=True)
    product_rule_status: Mapped[str] = mapped_column(String(13), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    shipment: Mapped[Shipment] = relationship(back_populates="summary")


class DataQualityCheck(Base):
    __tablename__ = "data_quality_checks"
    __table_args__ = (
        CheckConstraint(
            "check_status IN ('PASS', 'FAIL', 'WARN')", name="ck_data_quality_check_status"
        ),
        CheckConstraint(
            "failed_records_count >= 0", name="ck_data_quality_failed_count_nonnegative"
        ),
        Index("ix_data_quality_shipment_checked_at", "shipment_id", "checked_at"),
        Index("ix_data_quality_name_status", "check_name", "check_status"),
    )

    check_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    shipment_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey(
            "shipments.shipment_id", ondelete="RESTRICT", onupdate="RESTRICT"
        ),
    )
    check_name: Mapped[str] = mapped_column(String(100), nullable=False)
    check_status: Mapped[str] = mapped_column(String(8), nullable=False)
    failed_records_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    shipment: Mapped[Shipment | None] = relationship(back_populates="data_quality_checks")
