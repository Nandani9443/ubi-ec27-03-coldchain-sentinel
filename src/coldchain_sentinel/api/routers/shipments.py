"""Shipment listing routes."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import joinedload
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import get_db_session
from coldchain_sentinel.api.schemas import (
    ExcursionResponse,
    ShipmentDetailResponse,
    ShipmentResponse,
    ShipmentSummaryResponse,
)
from coldchain_sentinel.database.models import Excursion, Shipment, ShipmentExcursionSummary

router = APIRouter(prefix="/shipments", tags=["shipments"])


@router.get("", response_model=list[ShipmentResponse])
def list_shipments(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_db_session),
) -> list[Shipment]:
    """Return shipments ordered by ID with bounded offset pagination."""
    query = (
        select(Shipment)
        .order_by(Shipment.shipment_id)
        .offset(skip)
        .limit(limit)
    )
    return list(session.scalars(query).all())


@router.get("/{shipment_id}", response_model=ShipmentDetailResponse)
def get_shipment(
    shipment_id: str,
    session: Session = Depends(get_db_session),
) -> Shipment:
    """Return persisted shipment details and its related product."""
    shipment = session.get(
        Shipment,
        shipment_id,
        options=(joinedload(Shipment.product),),
    )
    if shipment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shipment not found",
        )
    return shipment


@router.get(
    "/{shipment_id}/excursions",
    response_model=list[ExcursionResponse],
)
def get_shipment_excursions(
    shipment_id: str,
    session: Session = Depends(get_db_session),
) -> list[Excursion]:
    """Return persisted Gold episodes for a shipment, or an empty list."""
    if session.get(Shipment, shipment_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shipment not found",
        )
    query = (
        select(Excursion)
        .where(Excursion.shipment_id == shipment_id)
        .order_by(Excursion.start_time, Excursion.excursion_id)
    )
    return list(session.scalars(query).all())


@router.get(
    "/{shipment_id}/summary",
    response_model=ShipmentSummaryResponse,
)
def get_shipment_summary(
    shipment_id: str,
    session: Session = Depends(get_db_session),
) -> ShipmentExcursionSummary:
    """Return the persisted Gold summary for a shipment."""
    if session.get(Shipment, shipment_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shipment not found",
        )
    summary = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shipment summary not found",
        )
    return summary
