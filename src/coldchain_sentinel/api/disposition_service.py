"""Transactional database operations for disposition and QA decisions."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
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


@dataclass(frozen=True, slots=True)
class AgentRecommendation:
    recommended_action: str
    reasoning: str
    product_rule_status: str
    trace: dict[str, object]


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
    mkt_scope = getattr(summary, "mkt_scope", None)
    if mkt_scope == "COMPLETE_SHIPMENT":
        mkt_description = f"complete-shipment MKT={_format_metric(summary.mkt_celsius)}"
    elif mkt_scope == "OBSERVED_ONLY":
        mkt_description = f"observed-only MKT={_format_metric(summary.mkt_celsius)}"
    elif mkt_scope == "NOT_EVALUATED":
        mkt_description = "MKT=not evaluated"
    else:
        mkt_description = "MKT scope unavailable for this historical summary"
    return (
        "Provisional deterministic project recommendation: "
        f"{explanation}. Persisted Gold product_rule_status="
        f"{summary.product_rule_status}; total_readings={summary.total_readings}; "
        f"excursion_count={summary.excursion_count}; "
        "total_time_out_of_range_minutes="
        f"{summary.total_time_out_of_range_minutes}; "
        f"peak_temperature_c={_format_metric(summary.peak_temperature_c)}; "
        f"{mkt_description}. "
        "This mapping is a project assumption, not validated pharmaceutical SOP "
        "guidance. This draft is not a final disposition; QA approval is required."
    )


def get_pending_recommendation(
    session: Session, shipment_id: str
) -> Disposition | None:
    """Read an existing draft without locking a shipment during LLM generation."""
    return session.scalar(
        select(Disposition)
        .where(
            Disposition.shipment_id == shipment_id,
            Disposition.status == "PENDING",
        )
        .order_by(Disposition.created_at.desc(), Disposition.disposition_id.desc())
        .limit(1)
    )


def create_recommendation(
    session: Session,
    shipment_id: str,
    actor_user_id: int,
    *,
    agent_proposal: AgentRecommendation | None = None,
) -> RecommendationResult:
    """Create/reuse one pending draft; optionally persist a validated agent proposal."""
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

        if agent_proposal is None:
            action, explanation = _recommendation_for_status(summary.product_rule_status)
            reasoning = _draft_reasoning(summary, explanation)
            trace: dict[str, object] = {}
        else:
            if agent_proposal.product_rule_status != summary.product_rule_status:
                raise ValueError("Agent proposal Gold status does not match persisted summary")
            action = agent_proposal.recommended_action
            expected_action, _ = _recommendation_for_status(summary.product_rule_status)
            if action != expected_action:
                raise ValueError(
                    "Agent recommendation action does not match the persisted Gold status"
                )
            reasoning = agent_proposal.reasoning
            trace = agent_proposal.trace
        disposition = Disposition(
            shipment_id=shipment_id,
            recommended_action=action,
            reasoning=reasoning,
            status="PENDING",
        )
        session.add(disposition)
        session.flush()
        persisted_trace: dict[str, object] = {}
        if agent_proposal is not None:
            persisted_trace = dict(trace)
            existing_draft_info = persisted_trace.get("draft_creation")
            draft_creation_details = (
                dict(existing_draft_info)
                if isinstance(existing_draft_info, dict)
                else {}
            )
            draft_creation_details.update(
                disposition_id=disposition.disposition_id,
                created=True,
                status=disposition.status,
                validated=True,
            )
            persisted_trace["draft_creation"] = draft_creation_details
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
                    **(
                        {"agent_trace": persisted_trace}
                        if agent_proposal is not None
                        else {}
                    ),
                },
            )
        )
        session.flush()

    session.commit()
    return RecommendationResult(disposition=disposition, created=True)


def record_failed_agent_run(
    session: Session,
    *,
    shipment_id: str,
    actor_user_id: int | None,
    failure_code: str,
    stage: str,
    trace: dict[str, object],
) -> bool:
    """Persist a failed agent run audit event without creating a disposition row."""
    if not isinstance(session, Session):
        return False
    try:
        with session.begin_nested():
            session.add(
                AuditLog(
                    user_id=actor_user_id,
                    action="AGENT_DISPOSITION_RUN_FAILED",
                    entity_type="shipment",
                    entity_id=shipment_id,
                    details={
                        "shipment_id": shipment_id,
                        "failure_code": failure_code,
                        "stage": stage,
                        "agent_trace": trace,
                    },
                )
            )
            session.flush()
        session.commit()
        return True
    except SQLAlchemyError:
        try:
            session.rollback()
        except SQLAlchemyError:
            pass
        return False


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
            "comments": approval.comments,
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
