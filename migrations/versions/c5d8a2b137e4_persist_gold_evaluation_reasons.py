"""persist Gold product-rule evaluation reasons

Revision ID: c5d8a2b137e4
Revises: e3d6a7b91c42
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "c5d8a2b137e4"
down_revision: Union[str, None] = "e3d6a7b91c42"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "shipment_excursion_summary",
        sa.Column(
            "evaluation_reasons",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("shipment_excursion_summary", "evaluation_reasons")
