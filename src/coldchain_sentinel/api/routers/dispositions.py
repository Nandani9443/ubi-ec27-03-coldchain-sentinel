"""Deterministic recommendation drafts and human QA approval endpoints."""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import (
    get_current_user,
    get_db_session,
    require_approver,
)
from coldchain_sentinel.api.disposition_schemas import (
    ApprovalRequest,
    ApprovalResponse,
    DispositionAgentTraceResponse,
    DispositionApprovalResponse,
    DispositionResponse,
)
from coldchain_sentinel.api.disposition_service import (
    DispositionAlreadyFinalizedError,
    DispositionNotFoundError,
    GoldSummaryNotFoundError,
    ShipmentNotFoundError,
    create_recommendation,
    get_pending_recommendation,
    record_approval,
)
from coldchain_sentinel.database.models import Disposition, User
from coldchain_sentinel.agent.service import (
    AgentResponseValidationError,
    InsufficientEvidenceError,
    create_agent_recommendation,
    get_disposition_agent_trace,
)
from coldchain_sentinel.rag.answering import AnswerGenerationError
from coldchain_sentinel.rag.config import RagConfigurationError
from coldchain_sentinel.agent.tools import GoldSummaryNotFoundError as AgentGoldSummaryNotFoundError
from coldchain_sentinel.agent.tools import ShipmentNotFoundError as AgentShipmentNotFoundError

router = APIRouter(prefix="/dispositions", tags=["dispositions"])
logger = logging.getLogger(__name__)


@router.post(
    "/{shipment_id}/agent-recommend",
    response_model=DispositionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"model": DispositionResponse}, 401: {}, 404: {}, 409: {}, 503: {}},
)
def recommend_disposition_with_agent(
    shipment_id: str,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> DispositionResponse:
    """Generate a cited agent draft; approval remains a separate approver action."""
    try:
        pending = get_pending_recommendation(session, shipment_id)
    except SQLAlchemyError as exc:
        logger.error(
            "agent_disposition_pending_lookup_failed request_id=%s shipment_id=%s "
            "error_type=%s",
            request.state.request_id,
            shipment_id,
            type(exc).__name__,
            extra={
                "request_id": request.state.request_id,
                "shipment_id": shipment_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="Agent draft could not be created",
        ) from None
    if pending is not None:
        pending_response = DispositionResponse.model_validate(pending)
        response.status_code = status.HTTP_200_OK
        return pending_response
    # This preflight SELECT takes no shipment row lock. Final persistence rechecks
    # under the existing shipment lock after model generation has completed.
    try:
        result = create_agent_recommendation(
            shipment_id, session, user.user_id
        )
    except AgentShipmentNotFoundError:
        raise HTTPException(status_code=404, detail="Shipment not found") from None
    except AgentGoldSummaryNotFoundError as exc:
        logger.error(
            "agent_disposition_evidence_insufficient request_id=%s shipment_id=%s "
            "error_type=%s failure_code=%s",
            request.state.request_id,
            shipment_id,
            type(exc).__name__,
            "gold_summary_not_found",
        )
        raise HTTPException(status_code=409, detail="Evidence is insufficient for an agent draft") from None
    except InsufficientEvidenceError as exc:
        logger.error(
            "agent_disposition_evidence_insufficient request_id=%s shipment_id=%s "
            "error_type=%s failure_code=%s diagnostics=%s",
            request.state.request_id,
            shipment_id,
            type(exc).__name__,
            exc.failure_code,
            json.dumps(exc.diagnostics, separators=(",", ":"), default=str),
            extra={
                "request_id": request.state.request_id,
                "shipment_id": shipment_id,
                "error_type": type(exc).__name__,
                "failure_code": exc.failure_code,
                "diagnostics": exc.diagnostics,
            },
        )
        raise HTTPException(status_code=409, detail="Evidence is insufficient for an agent draft") from None
    except (
        AnswerGenerationError,
        AgentResponseValidationError,
        RagConfigurationError,
    ) as exc:
        error_type = type(exc).__name__
        default_failure_code = (
            "rag_configuration_invalid"
            if isinstance(exc, RagConfigurationError)
            else "agent_generation_failed"
        )
        failure_code = getattr(exc, "failure_code", default_failure_code)
        diagnostics = getattr(exc, "diagnostics", {})
        logger.error(
            "agent_disposition_generation_failed request_id=%s shipment_id=%s "
            "error_type=%s failure_code=%s diagnostics=%s",
            request.state.request_id,
            shipment_id,
            error_type,
            failure_code,
            json.dumps(diagnostics, separators=(",", ":"), default=str),
            extra={
                "request_id": request.state.request_id,
                "shipment_id": shipment_id,
                "error_type": error_type,
                "failure_code": failure_code,
                "diagnostics": diagnostics,
            },
        )
        raise HTTPException(
            status_code=503,
            detail="The agent recommendation is temporarily unavailable.",
        ) from None
    except SQLAlchemyError:
        logger.exception("agent_disposition_draft_failed")
        raise HTTPException(status_code=500, detail="Agent draft could not be created") from None
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return DispositionResponse.model_validate(result.disposition)


@router.post(
    "/{shipment_id}/recommend",
    response_model=DispositionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": DispositionResponse, "description": "Existing pending draft"},
        401: {"description": "Authentication required"},
        404: {"description": "Shipment not found"},
        409: {"description": "Gold summary not available"},
    },
)
def recommend_disposition(
    shipment_id: str,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> DispositionResponse:
    """Create or return the shipment's one pending deterministic draft."""
    try:
        result = create_recommendation(session, shipment_id, user.user_id)
    except ShipmentNotFoundError:
        raise HTTPException(status_code=404, detail="Shipment not found") from None
    except GoldSummaryNotFoundError:
        raise HTTPException(
            status_code=409,
            detail="Gold summary is not available for this shipment",
        ) from None
    except SQLAlchemyError as exc:
        logger.error(
            "disposition_recommendation_failed",
            extra={
                "request_id": request.state.request_id,
                "shipment_id": shipment_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="The recommendation draft could not be created",
        ) from None
    except Exception as exc:
        logger.error(
            "disposition_recommendation_failed",
            extra={
                "request_id": request.state.request_id,
                "shipment_id": shipment_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="The recommendation draft could not be created",
        ) from None

    if not result.created:
        response.status_code = status.HTTP_200_OK
    return DispositionResponse.model_validate(result.disposition)


@router.post(
    "/{disposition_id}/approve",
    response_model=DispositionApprovalResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Approver role required"},
        404: {"description": "Disposition not found"},
        409: {"description": "Disposition already finalized"},
    },
)
def approve_disposition(
    disposition_id: int,
    body: ApprovalRequest,
    request: Request,
    approver: User = Depends(require_approver),
    session: Session = Depends(get_db_session),
) -> DispositionApprovalResponse:
    """Record an approver decision and its audit event in one transaction."""
    try:
        disposition, approval = record_approval(
            session,
            disposition_id,
            approver.user_id,
            decision=body.decision.value,
            final_action=(body.final_action.value if body.final_action else None),
            comments=body.comments,
        )
    except DispositionNotFoundError:
        raise HTTPException(status_code=404, detail="Disposition not found") from None
    except DispositionAlreadyFinalizedError:
        raise HTTPException(
            status_code=409,
            detail="Disposition has already been finalized",
        ) from None
    except IntegrityError:
        logger.warning(
            "disposition_approval_conflict",
            extra={
                "request_id": request.state.request_id,
                "disposition_id": disposition_id,
                "error_type": "IntegrityError",
            },
        )
        raise HTTPException(
            status_code=409,
            detail="The disposition decision conflicts with its current state",
        ) from None
    except SQLAlchemyError as exc:
        logger.error(
            "disposition_approval_failed",
            extra={
                "request_id": request.state.request_id,
                "disposition_id": disposition_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="The disposition decision could not be recorded",
        ) from None
    except Exception as exc:
        logger.error(
            "disposition_approval_failed",
            extra={
                "request_id": request.state.request_id,
                "disposition_id": disposition_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="The disposition decision could not be recorded",
        ) from None

    return DispositionApprovalResponse(
        disposition=DispositionResponse.model_validate(disposition),
        approval=ApprovalResponse.model_validate(approval),
    )


@router.get(
    "/{disposition_id}/agent-trace",
    response_model=DispositionAgentTraceResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Approver role required"},
        404: {"description": "Disposition not found"},
        500: {"description": "Trace lookup failed"},
    },
)
def read_disposition_agent_trace(
    disposition_id: int,
    request: Request,
    _approver: User = Depends(require_approver),
    session: Session = Depends(get_db_session),
) -> DispositionAgentTraceResponse:
    """Return the sanitized AC-13 agent audit trace for a disposition (APPROVER only)."""
    try:
        disposition = session.get(Disposition, disposition_id)
        if disposition is None:
            raise HTTPException(status_code=404, detail="Disposition not found")
        raw_trace = get_disposition_agent_trace(session, disposition_id)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        logger.error(
            "disposition_agent_trace_lookup_failed",
            extra={
                "request_id": request.state.request_id,
                "disposition_id": disposition_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="The disposition agent trace could not be loaded",
        ) from None

    if not isinstance(raw_trace, dict):
        return DispositionAgentTraceResponse(
            disposition_id=disposition_id,
            available=False,
            shipment_id=disposition.shipment_id,
        )

    return DispositionAgentTraceResponse.model_validate(
        {
            **raw_trace,
            "disposition_id": disposition_id,
            "available": True,
            "shipment_id": raw_trace.get("shipment_id") or disposition.shipment_id,
        }
    )
