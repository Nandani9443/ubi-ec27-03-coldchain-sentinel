"""SQLAlchemy declarative base for ColdChain Sentinel database models."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base class shared by the initial relational models."""
