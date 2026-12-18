"""Database-backed dashboard aggregates."""

from fastapi import APIRouter, Depends
from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import get_db_session
from coldchain_sentinel.api.schemas import DashboardSummaryResponse, ProductStatusCount
from coldchain_sentinel.database.models import (
    Excursion,
    Product,
    Shipment,
    ShipmentExcursionSummary,
)

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
_STATUSES = ("PASS", "FAIL", "NOT_EVALUATED")


@router.get("/summary", response_model=DashboardSummaryResponse)
def dashboard_summary(session: Session = Depends(get_db_session)) -> DashboardSummaryResponse:
    """Aggregate complete shipment and Gold status counts in PostgreSQL."""
    total_shipments = session.scalar(select(func.count()).select_from(Shipment)) or 0
    shipments_with_excursions = session.scalar(
        select(func.count(distinct(Excursion.shipment_id)))
    ) or 0

    status_expr = func.coalesce(
        ShipmentExcursionSummary.product_rule_status, "NOT_EVALUATED"
    )
    status_rows = session.execute(
        select(status_expr, func.count(Shipment.shipment_id))
        .select_from(Shipment)
        .outerjoin(
            ShipmentExcursionSummary,
            ShipmentExcursionSummary.shipment_id == Shipment.shipment_id,
        )
        .group_by(status_expr)
    ).all()
    status_counts = {name: 0 for name in _STATUSES}
    status_counts.update({name: count for name, count in status_rows})

    product_rows = session.execute(
        select(
            Product.product_id,
            Product.product_name,
            status_expr,
            func.count(Shipment.shipment_id),
        )
        .select_from(Shipment)
        .join(Product, Product.product_id == Shipment.product_id)
        .outerjoin(
            ShipmentExcursionSummary,
            ShipmentExcursionSummary.shipment_id == Shipment.shipment_id,
        )
        .group_by(Product.product_id, Product.product_name, status_expr)
        .order_by(Product.product_name, status_expr)
    ).all()

    by_product: dict[int, dict[str, int | str]] = {}
    for product_id, product_name, product_status, count in product_rows:
        row = by_product.setdefault(
            product_id,
            {
                "product_id": product_id,
                "product_name": product_name,
                "total": 0,
                "PASS": 0,
                "FAIL": 0,
                "NOT_EVALUATED": 0,
            },
        )
        row["total"] = int(row["total"]) + count
        if product_status in _STATUSES:
            row[product_status] = count

    return DashboardSummaryResponse(
        total_shipments=total_shipments,
        status_counts=status_counts,
        shipments_with_excursions=shipments_with_excursions,
        by_product=[
            ProductStatusCount(
                product_id=int(row["product_id"]),
                product_name=str(row["product_name"]),
                total=int(row["total"]),
                pass_count=int(row["PASS"]),
                fail_count=int(row["FAIL"]),
                not_evaluated_count=int(row["NOT_EVALUATED"]),
            )
            for row in by_product.values()
        ],
    )
