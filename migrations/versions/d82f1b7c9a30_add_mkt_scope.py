"""preserve Gold MKT completeness scope

Revision ID: d82f1b7c9a30
Revises: c5d8a2b137e4
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d82f1b7c9a30"
down_revision: Union[str, None] = "c5d8a2b137e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "shipment_excursion_summary",
        sa.Column("mkt_scope", sa.String(length=17), nullable=True),
    )
    op.create_check_constraint(
        "ck_summary_mkt_scope",
        "shipment_excursion_summary",
        "mkt_scope IS NULL OR mkt_scope IN "
        "('COMPLETE_SHIPMENT', 'OBSERVED_ONLY', 'NOT_EVALUATED')",
    )
    op.create_check_constraint(
        "ck_summary_mkt_value_matches_scope",
        "shipment_excursion_summary",
        "mkt_scope IS NULL OR "
        "(mkt_scope = 'NOT_EVALUATED' AND mkt_celsius IS NULL) OR "
        "(mkt_scope IN ('COMPLETE_SHIPMENT', 'OBSERVED_ONLY') AND mkt_celsius IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_summary_mkt_value_matches_scope",
        "shipment_excursion_summary",
        type_="check",
    )
    op.drop_constraint(
        "ck_summary_mkt_scope", "shipment_excursion_summary", type_="check"
    )
    op.drop_column("shipment_excursion_summary", "mkt_scope")
