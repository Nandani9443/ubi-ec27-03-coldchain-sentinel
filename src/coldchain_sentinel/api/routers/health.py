"""Health endpoints for the API process and its database dependency."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import get_db_session

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    """Report that the API process is responding."""
    return {"status": "ok"}


@router.get("/health/db")
def database_health(
    session: Session = Depends(get_db_session),
) -> dict[str, str]:
    """Check PostgreSQL connectivity using the shared SQLAlchemy session."""
    try:
        session.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from None
    return {"status": "ok", "database": "connected"}
