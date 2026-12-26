"""SQLAlchemy 2.0 mappings for ColdChain Sentinel database tables."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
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
from pgvector.sqlalchemy import Vector

from coldchain_sentinel.database.base import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('STANDARD_USER', 'APPROVER')",
            name="ck_users_role",
        ),
        Index("ix_users_email", "email", unique=True),
    )

    user_id: Mapped[int] = mapped_column(
        Integer, Identity(always=True), primary_key=True
    )
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    approvals: Mapped[list[Approval]] = relationship(back_populates="approver")
    audit_logs: Mapped[list[AuditLog]] = relationship(back_populates="actor")


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        CheckConstraint(
            "expires_at > created_at", name="ck_refresh_tokens_expiry_after_creation"
        ),
        CheckConstraint(
            "revoked_at IS NULL OR revoked_at >= created_at",
            name="ck_refresh_tokens_revoked_after_creation",
        ),
        Index("ix_refresh_tokens_token_hash", "token_hash", unique=True),
        Index("ix_refresh_tokens_family_id", "family_id"),
        Index("ix_refresh_tokens_user_id", "user_id"),
    )

    token_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.user_id", ondelete="RESTRICT", onupdate="RESTRICT"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    family_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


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
    dispositions: Mapped[list[Disposition]] = relationship(back_populates="shipment")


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
        CheckConstraint(
            "mkt_scope IS NULL OR mkt_scope IN "
            "('COMPLETE_SHIPMENT', 'OBSERVED_ONLY', 'NOT_EVALUATED')",
            name="ck_summary_mkt_scope",
        ),
        CheckConstraint(
            "mkt_scope IS NULL OR "
            "(mkt_scope = 'NOT_EVALUATED' AND mkt_celsius IS NULL) OR "
            "(mkt_scope IN ('COMPLETE_SHIPMENT', 'OBSERVED_ONLY') AND mkt_celsius IS NOT NULL)",
            name="ck_summary_mkt_value_matches_scope",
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
    mkt_scope: Mapped[str | None] = mapped_column(String(17), nullable=True)
    evaluation_reasons: Mapped[list[dict[str, str]] | None] = mapped_column(
        JSONB, nullable=True
    )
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


class Disposition(Base):
    __tablename__ = "dispositions"
    __table_args__ = (
        CheckConstraint(
            "recommended_action IN ('RELEASE', 'QUARANTINE', 'REJECT')",
            name="ck_dispositions_recommended_action",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED')",
            name="ck_dispositions_status",
        ),
        Index("ix_dispositions_shipment_created_at", "shipment_id", "created_at"),
        Index("ix_dispositions_status_created_at", "status", "created_at"),
    )

    disposition_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    shipment_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("shipments.shipment_id", ondelete="RESTRICT", onupdate="RESTRICT"),
        nullable=False,
    )
    recommended_action: Mapped[str] = mapped_column(String(12), nullable=False)
    reasoning: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default=text("'PENDING'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    shipment: Mapped[Shipment] = relationship(back_populates="dispositions")
    approval: Mapped[Approval | None] = relationship(
        back_populates="disposition", uselist=False
    )


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('APPROVE', 'REJECT')",
            name="ck_approvals_decision",
        ),
        CheckConstraint(
            "(decision = 'APPROVE' AND final_action IS NOT NULL "
            "AND final_action IN ('RELEASE', 'QUARANTINE', 'REJECT')) "
            "OR (decision = 'REJECT' AND final_action IS NULL)",
            name="ck_approvals_final_action_by_decision",
        ),
        UniqueConstraint("disposition_id", name="uq_approvals_disposition_id"),
        Index("ix_approvals_approver_decided_at", "approver_id", "decided_at"),
    )

    approval_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    disposition_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "dispositions.disposition_id", ondelete="RESTRICT", onupdate="RESTRICT"
        ),
        nullable=False,
    )
    approver_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.user_id", ondelete="RESTRICT", onupdate="RESTRICT"),
        nullable=False,
    )
    decision: Mapped[str] = mapped_column(String(8), nullable=False)
    final_action: Mapped[str | None] = mapped_column(String(12), nullable=True)
    comments: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    disposition: Mapped[Disposition] = relationship(back_populates="approval")
    approver: Mapped[User] = relationship(back_populates="approvals")


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_entity_created_at", "entity_type", "entity_id", "created_at"),
        Index("ix_audit_log_actor_created_at", "user_id", "created_at"),
        Index("ix_audit_log_action_created_at", "action", "created_at"),
    )

    audit_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.user_id", ondelete="RESTRICT", onupdate="RESTRICT"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    actor: Mapped[User | None] = relationship(back_populates="audit_logs")


class DocumentChunk(Base):
    """A versioned source document chunk and its 768-dimensional embedding."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        CheckConstraint("chunk_index >= 0", name="ck_document_chunks_index_nonnegative"),
        CheckConstraint(
            "content_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_document_chunks_checksum_sha256",
        ),
        UniqueConstraint(
            "source_path",
            "content_checksum",
            "chunk_index",
            name="uq_document_chunks_source_version_index",
        ),
        Index(
            "ix_document_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    chunk_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    section_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(768), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
