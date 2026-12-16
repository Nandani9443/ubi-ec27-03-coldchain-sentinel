"""Transactional database operations for disposition and QA decisions."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import (
    Approval,
    AuditLog,
    Disposition,
    Shipment,
    ShipmentExcursionSummary,
)


class ShipmentNotFoundError(LookupError):
    """The requested shipment does not exist."""


class GoldSummaryNotFoundError(LookupError):
    """The shipment has not been processed by Gold."""


class DispositionNotFoundError(LookupError):
    """The requested disposition does not exist."""


class DispositionAlreadyFinalizedError(ValueError):
    """A QA decision has already finalized the disposition."""


@dataclass(frozen=True, slots=True)
class RecommendationResult:
    disposition: Disposition
    created: bool


def _format_metric(value: object) -> str:
    return "not available" if value is None else str(value)


def _recommendation_for_status(product_rule_status: str) -> tuple[str, str]:
    if product_rule_status == "PASS":
        return "RELEASE", "all evaluated product rules passed"
    if product_rule_status == "FAIL":
        return "QUARANTINE", "at least one evaluated product rule failed"
    if product_rule_status == "NOT_EVALUATED":
        return "QUARANTINE", "available evidence is insufficient for evaluation"
    raise ValueError(f"Unsupported Gold product_rule_status: {product_rule_status}")


def _draft_reasoning(summary: ShipmentExcursionSummary, explanation: str) -> str:
    return (
        "Provisional deterministic project recommendation: "
        f"{explanation}. Persisted Gold product_rule_status="
        f"{summary.product_rule_status}; total_readings={summary.total_readings}; "
        f"excursion_count={summary.excursion_count}; "
        "total_time_out_of_range_minutes="
        f"{summary.total_time_out_of_range_minutes}; "
        f"peak_temperature_c={_format_metric(summary.peak_temperature_c)}; "
        f"mkt_celsius={_format_metric(summary.mkt_celsius)}. "
        "This mapping is a project assumption, not validated pharmaceutical SOP "
        "guidance. This draft is not a final disposition; QA approval is required."
    )


def create_recommendation(
    session: Session,
    shipment_id: str,
    actor_user_id: int,
) -> RecommendationResult:
    """Create one pending draft per shipment, serializing requests on shipment."""
    with session.begin_nested():
        shipment = session.scalar(
            select(Shipment)
            .where(Shipment.shipment_id == shipment_id)
            .with_for_update()
        )
        if shipment is None:
            raise ShipmentNotFoundError(shipment_id)

        summary = session.scalar(
            select(ShipmentExcursionSummary).where(
                ShipmentExcursionSummary.shipment_id == shipment_id
            )
        )
        if summary is None:
            raise GoldSummaryNotFoundError(shipment_id)

        existing = session.scalar(
            select(Disposition)
            .where(
                Disposition.shipment_id == shipment_id,
                Disposition.status == "PENDING",
            )
            .order_by(Disposition.created_at.desc(), Disposition.disposition_id.desc())
            .limit(1)
        )
        if existing is not None:
            return RecommendationResult(disposition=existing, created=False)

        action, explanation = _recommendation_for_status(summary.product_rule_status)
        disposition = Disposition(
            shipment_id=shipment_id,
            recommended_action=action,
            reasoning=_draft_reasoning(summary, explanation),
            status="PENDING",
        )
        session.add(disposition)
        session.flush()
        session.add(
            AuditLog(
                user_id=actor_user_id,
                action="DISPOSITION_DRAFT_CREATED",
                entity_type="disposition",
                entity_id=str(disposition.disposition_id),
                details={
                    "shipment_id": shipment_id,
                    "recommended_action": action,
                    "product_rule_status": summary.product_rule_status,
                    "summary_id": summary.summary_id,
                },
            )
        )
        session.flush()

    session.commit()
    return RecommendationResult(disposition=disposition, created=True)


def _approval_audit_entry(
    *,
    approver_id: int,
    disposition: Disposition,
    approval: Approval,
) -> AuditLog:
    return AuditLog(
        user_id=approver_id,
        action=(
            "DISPOSITION_APPROVED"
            if approval.decision == "APPROVE"
            else "DISPOSITION_REJECTED"
        ),
        entity_type="disposition",
        entity_id=str(disposition.disposition_id),
        details={
            "decision": approval.decision,
            "final_action": approval.final_action,
            "recommended_action": disposition.recommended_action,
            "status": disposition.status,
        },
    )


def record_approval(
    session: Session,
    disposition_id: int,
    approver_id: int,
    *,
    decision: str,
    final_action: str | None,
    comments: str | None,
) -> tuple[Disposition, Approval]:
    """Record a decision, final status and audit event atomically."""
    with session.begin_nested():
        disposition = session.scalar(
            select(Disposition)
            .where(Disposition.disposition_id == disposition_id)
            .with_for_update()
        )
        if disposition is None:
            raise DispositionNotFoundError(disposition_id)
        if disposition.status != "PENDING":
            raise DispositionAlreadyFinalizedError(disposition_id)

        approval = Approval(
            disposition_id=disposition_id,
            approver_id=approver_id,
            decision=decision,
            final_action=final_action,
            comments=comments,
        )
        disposition.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
        session.add(approval)
        session.flush()

        session.add(
            _approval_audit_entry(
                approver_id=approver_id,
                disposition=disposition,
                approval=approval,
            )
        )
        session.flush()
        # Validate PostgreSQL's deferred cross-table trigger before returning;
        # it remains part of this transaction and rolls back with either write.
        session.execute(
            text(
                "SET CONSTRAINTS "
                "ct_dispositions_approval_consistency, "
                "ct_approvals_disposition_consistency IMMEDIATE"
            )
        )

    session.commit()
    return disposition, approval
