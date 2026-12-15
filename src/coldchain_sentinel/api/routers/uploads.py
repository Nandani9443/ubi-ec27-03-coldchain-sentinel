"""Authenticated logger-file uploads into the Bronze layer and Silver pipeline."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import get_current_user, get_db_session
from coldchain_sentinel.api.schemas import UploadResponse
from coldchain_sentinel.api.upload_service import (
    DuplicateUploadError,
    ShipmentNotFoundError,
    UnsupportedUploadTypeError,
    UploadProcessingError,
    UploadValidationError,
    process_logger_upload,
)
from coldchain_sentinel.database.models import ShipmentExcursionSummary, User
from coldchain_sentinel.pipeline.gold_runner import run_gold

router = APIRouter(tags=["uploads"])
logger = logging.getLogger(__name__)


@router.post(
    "/uploads",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": UploadResponse, "description": "Identical file already processed"},
        401: {"description": "Authentication required"},
        404: {"description": "Shipment not found"},
        413: {"description": "Upload exceeds the file-size limit"},
        415: {"description": "Unsupported file type"},
        422: {"model": UploadResponse, "description": "File processing found invalid records"},
    },
)
def upload_logger_file(
    request: Request,
    file: UploadFile = File(..., description="CSV or JSON logger readings"),
    shipment_id: str | None = Form(
        default=None,
        description="Shipment ID when it is absent from the uploaded reading records",
    ),
    supersedes_upload_sha256: str | None = Form(
        default=None,
        description=(
            "Optional checksum of an earlier upload whose failed quality findings "
            "this valid upload explicitly corrects"
        ),
    ),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> UploadResponse | JSONResponse:
    """Store original bytes and process supported logger records for one shipment."""
    del user  # Authentication is required; both configured roles may upload.
    request_id = request.state.request_id
    original_filename = file.filename or ""
    file_format = Path(original_filename).suffix.lower().lstrip(".")
    try:
        resolved_id, file_format, checksum, report = process_logger_upload(
            session,
            file,
            shipment_id=shipment_id,
            supersedes_upload_sha256=supersedes_upload_sha256,
        )
    except DuplicateUploadError as exc:
        logger.info(
            "logger_upload_duplicate",
            extra={"request_id": request_id, "shipment_id": shipment_id, "sha256": exc.checksum},
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=UploadResponse(
                status="DUPLICATE_UPLOAD",
                shipment_id=exc.shipment_id,
                original_filename=original_filename,
                file_format=file_format,
                sha256=exc.checksum,
                message="This exact file content has already been stored and processed.",
                silver_status="DUPLICATE",
                gold_status="NOT_RUN",
            ).model_dump(),
        )
    except ShipmentNotFoundError:
        logger.warning(
            "logger_upload_shipment_not_found",
            extra={"request_id": request_id, "shipment_id": shipment_id},
        )
        raise HTTPException(status_code=404, detail="Shipment not found") from None
    except UnsupportedUploadTypeError as exc:
        logger.warning(
            "logger_upload_unsupported_type",
            extra={"request_id": request_id, "file_format": file_format},
        )
        raise HTTPException(status_code=415, detail=str(exc)) from None
    except UploadValidationError as exc:
        message = str(exc)
        code = 413 if "10 MiB size limit" in message else 422
        logger.warning(
            "logger_upload_rejected",
            extra={"request_id": request_id, "shipment_id": shipment_id, "status_code": code},
        )
        raise HTTPException(status_code=code, detail=message) from None
    except UploadProcessingError as exc:
        logger.error(
            "logger_upload_processing_failed",
            extra={
                "request_id": request_id,
                "shipment_id": exc.shipment_id or shipment_id,
                "error_type": type(exc).__name__,
            },
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=UploadResponse(
                status="PROCESSING_FAILED",
                shipment_id=exc.shipment_id or shipment_id or "",
                original_filename=original_filename,
                file_format=file_format,
                sha256=exc.checksum,
                message="The upload could not be processed. Use the request ID when contacting support.",
            ).model_dump(),
        )
    except Exception as exc:
        logger.error(
            "logger_upload_processing_failed",
            extra={
                "request_id": request_id,
                "shipment_id": shipment_id,
                "error_type": type(exc).__name__,
            },
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=UploadResponse(
                status="PROCESSING_FAILED",
                shipment_id=shipment_id or "",
                original_filename=original_filename,
                file_format=file_format,
                sha256="",
                message="The upload could not be processed. Use the request ID when contacting support.",
            ).model_dump(),
        )

    silver_failed = bool(
        report.invalid_records
        or report.conflicting_readings
        or "FAIL" in report.check_statuses.values()
    )
    silver_warned = "WARN" in report.check_statuses.values()
    silver_status = "PARTIAL" if silver_failed and report.readings_inserted else (
        "FAILED" if silver_failed else "WARN" if silver_warned else "PROCESSED"
    )
    outcome_status = (
        "PROCESSING_FAILED"
        if silver_failed
        else "PROCESSED_WITH_WARNINGS"
        if silver_warned
        else "PROCESSED"
    )
    try:
        gold_report = run_gold((resolved_id,))
        if gold_report.shipments_processed != 1:
            raise RuntimeError("Gold runner did not process the requested shipment")
        session.expire_all()
        product_rule_status = session.scalar(
            select(ShipmentExcursionSummary.product_rule_status).where(
                ShipmentExcursionSummary.shipment_id == resolved_id
            )
        )
    except Exception as exc:
        logger.error(
            "logger_upload_gold_failed",
            extra={
                "request_id": request_id,
                "shipment_id": resolved_id,
                "error_type": type(exc).__name__,
            },
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=UploadResponse(
                status="GOLD_FAILED",
                shipment_id=resolved_id,
                original_filename=original_filename,
                file_format=file_format,
                sha256=checksum,
                message=(
                    "Silver ingestion is committed, but Gold processing failed. "
                    "Existing Gold results were retained. Use the request ID for support."
                ),
                silver_status=silver_status,
                gold_status="FAILED",
                readings_inserted=report.readings_inserted,
                exact_duplicate_readings=report.exact_duplicate_readings,
                conflicting_readings=report.conflicting_readings,
                invalid_records=report.invalid_records,
                resolved_quality_findings=report.resolved_quality_findings,
            ).model_dump(),
        )

    if silver_failed:
        logger.warning(
            "logger_upload_validation_failed",
            extra={"request_id": request_id, "shipment_id": resolved_id, "sha256": checksum},
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=UploadResponse(
                status="PROCESSING_FAILED",
                shipment_id=resolved_id,
                original_filename=original_filename,
                file_format=file_format,
                sha256=checksum,
                message="Some records failed Silver validation; see persisted data-quality checks.",
                silver_status=silver_status,
                gold_status="PROCESSED",
                product_rule_status=product_rule_status,
                readings_inserted=report.readings_inserted,
                exact_duplicate_readings=report.exact_duplicate_readings,
                conflicting_readings=report.conflicting_readings,
                invalid_records=report.invalid_records,
                resolved_quality_findings=report.resolved_quality_findings,
            ).model_dump(),
        )

    logger.info(
        "logger_upload_processed",
        extra={"request_id": request_id, "shipment_id": resolved_id, "sha256": checksum},
    )
    return UploadResponse(
        status=outcome_status,
        shipment_id=resolved_id,
        original_filename=original_filename,
        file_format=file_format,
        sha256=checksum,
        message=(
            "Logger file stored and Silver/Gold processing completed."
            if not silver_warned
            else "Silver/Gold processing completed with Silver quality warnings."
        ),
        silver_status=silver_status,
        gold_status="PROCESSED",
        product_rule_status=product_rule_status,
        readings_inserted=report.readings_inserted,
        exact_duplicate_readings=report.exact_duplicate_readings,
        conflicting_readings=report.conflicting_readings,
        invalid_records=report.invalid_records,
        resolved_quality_findings=report.resolved_quality_findings,
    )
