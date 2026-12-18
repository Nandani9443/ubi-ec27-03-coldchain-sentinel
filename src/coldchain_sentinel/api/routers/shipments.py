"""Shipment listing routes."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import get_current_user, get_db_session
from coldchain_sentinel.api.schemas import (
    ExcursionResponse,
    ProductResponse,
    ShipmentFilterOptionsResponse,
    ShipmentDetailResponse,
    ShipmentPageResponse,
    ShipmentReadingPageResponse,
    ShipmentResponse,
    ShipmentSummaryResponse,
)
from coldchain_sentinel.database.models import (
    Excursion,
    LoggerReading,
    Product,
    Shipment,
    ShipmentExcursionSummary,
    User,
)

router = APIRouter(prefix="/shipments", tags=["shipments"])


@router.get("", response_model=list[ShipmentResponse] | ShipmentPageResponse)
def list_shipments(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    search: str | None = Query(default=None, max_length=200),
    product: int | None = Query(default=None, ge=1),
    status_filter: Literal["PASS", "FAIL", "NOT_EVALUATED"] | None = Query(
        default=None, alias="status"
    ),
    lane: str | None = Query(default=None, max_length=100),
    carrier: str | None = Query(default=None, max_length=100),
    has_excursions: bool | None = Query(default=None),
    excursion_status: Literal["COMPLETE", "GAP_AFFECTED", "INCOMPLETE"] | None = Query(
        default=None
    ),
    include_metadata: bool = Query(default=False),
    session: Session = Depends(get_db_session),
) -> list[ShipmentResponse] | ShipmentPageResponse:
    """Return filtered shipments; metadata is opt-in for legacy list compatibility."""
    conditions = []
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        conditions.append(
            or_(
                Shipment.shipment_id.ilike(pattern),
                Shipment.logger_id.ilike(pattern),
                Shipment.lane.ilike(pattern),
                Shipment.carrier.ilike(pattern),
                Shipment.origin.ilike(pattern),
                Shipment.destination.ilike(pattern),
            )
        )
    if product is not None:
        conditions.append(Shipment.product_id == product)
    if lane:
        conditions.append(Shipment.lane == lane)
    if carrier:
        conditions.append(Shipment.carrier == carrier)

    summary_exists = select(ShipmentExcursionSummary.summary_id).where(
        ShipmentExcursionSummary.shipment_id == Shipment.shipment_id
    ).exists()
    if status_filter == "NOT_EVALUATED":
        conditions.append(
            or_(
                ~summary_exists,
                select(ShipmentExcursionSummary.summary_id)
                .where(
                    ShipmentExcursionSummary.shipment_id == Shipment.shipment_id,
                    ShipmentExcursionSummary.product_rule_status == status_filter,
                )
                .exists(),
            )
        )
    elif status_filter:
        conditions.append(
            select(ShipmentExcursionSummary.summary_id)
            .where(
                ShipmentExcursionSummary.shipment_id == Shipment.shipment_id,
                ShipmentExcursionSummary.product_rule_status == status_filter,
            )
            .exists()
        )

    excursion_exists = select(Excursion.excursion_id).where(
        Excursion.shipment_id == Shipment.shipment_id
    ).exists()
    if has_excursions is True or excursion_status is not None:
        if has_excursions is False and excursion_status is not None:
            # Contradictory filters are a valid empty result rather than an error.
            conditions.append(False)
        else:
            exists_query = select(Excursion.excursion_id).where(
                Excursion.shipment_id == Shipment.shipment_id
            )
            if excursion_status:
                exists_query = exists_query.where(
                    Excursion.episode_status == excursion_status
                )
            conditions.append(exists_query.exists())
    elif has_excursions is False:
        conditions.append(~excursion_exists)

    base = select(Shipment).where(*conditions)
    rows = list(
        session.scalars(
            base.order_by(Shipment.shipment_id).offset(skip).limit(limit)
        ).all()
    )
    if not include_metadata:
        return [ShipmentResponse.model_validate(row) for row in rows]
    total = session.scalar(
        select(func.count()).select_from(Shipment).where(*conditions)
    )
    return ShipmentPageResponse(
        items=[ShipmentResponse.model_validate(row) for row in rows],
        skip=skip,
        limit=limit,
        total=total or 0,
    )


@router.get("/filter-options", response_model=ShipmentFilterOptionsResponse)
def shipment_filter_options(
    session: Session = Depends(get_db_session),
) -> ShipmentFilterOptionsResponse:
    """Return distinct lane, carrier and product values from the database."""
    lanes = list(session.scalars(select(Shipment.lane).distinct().order_by(Shipment.lane)).all())
    carriers = list(
        session.scalars(select(Shipment.carrier).distinct().order_by(Shipment.carrier)).all()
    )
    products = list(
        session.scalars(select(Product).order_by(Product.product_name)).all()
    )
    return ShipmentFilterOptionsResponse(
        lanes=lanes,
        carriers=carriers,
        products=[ProductResponse.model_validate(product_row) for product_row in products],
    )


@router.get(
    "/{shipment_id}/readings",
    response_model=ShipmentReadingPageResponse,
)
def get_shipment_readings(
    shipment_id: str,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=5000, ge=1, le=5000),
    _user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> ShipmentReadingPageResponse:
    """Return bounded, ordered normalized readings for a shipment."""
    if session.get(Shipment, shipment_id) is None:
        raise HTTPException(status_code=404, detail="Shipment not found")
    filters = LoggerReading.shipment_id == shipment_id
    items = list(
        session.scalars(
            select(LoggerReading)
            .where(filters)
            .order_by(LoggerReading.recorded_at, LoggerReading.reading_id)
            .offset(skip)
            .limit(limit)
        ).all()
    )
    total = session.scalar(
        select(func.count()).select_from(LoggerReading).where(filters)
    )
    return ShipmentReadingPageResponse(
        items=items, skip=skip, limit=limit, total=total or 0
    )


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
