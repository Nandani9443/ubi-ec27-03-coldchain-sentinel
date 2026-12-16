"""Deterministic recommendation drafts and human QA approval endpoints."""

from __future__ import annotations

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
    DispositionApprovalResponse,
    DispositionResponse,
)
from coldchain_sentinel.api.disposition_service import (
    DispositionAlreadyFinalizedError,
    DispositionNotFoundError,
    GoldSummaryNotFoundError,
    ShipmentNotFoundError,
    create_recommendation,
    record_approval,
)
from coldchain_sentinel.database.models import User

router = APIRouter(prefix="/dispositions", tags=["dispositions"])
logger = logging.getLogger(__name__)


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
