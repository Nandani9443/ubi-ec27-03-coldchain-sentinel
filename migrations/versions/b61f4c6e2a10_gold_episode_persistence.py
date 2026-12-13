"""support continuous Gold episodes and incomplete values

Revision ID: b61f4c6e2a10
Revises: 92ac9b1689a5
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b61f4c6e2a10"
down_revision: Union[str, None] = "92ac9b1689a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("ck_excursions_end_after_start", "excursions", type_="check")
    op.drop_constraint("ck_excursions_duration_nonnegative", "excursions", type_="check")
    op.drop_constraint("ck_excursions_type", "excursions", type_="check")
    op.drop_constraint("uq_excursions_shipment_window_type", "excursions", type_="unique")
    op.alter_column("excursions", "end_time", existing_type=sa.DateTime(timezone=True), nullable=True)
    op.alter_column("excursions", "duration_minutes", existing_type=sa.Numeric(10, 2), nullable=True)
    op.alter_column("excursions", "excursion_type", existing_type=sa.String(8), type_=sa.String(12), existing_nullable=False)
    op.execute("UPDATE excursions SET excursion_type = 'OUT_OF_RANGE'")
    op.add_column("excursions", sa.Column("episode_status", sa.String(12), nullable=True))
    op.execute("UPDATE excursions SET episode_status = 'COMPLETE'")
    op.alter_column("excursions", "episode_status", nullable=False)
    op.create_check_constraint("ck_excursions_end_after_start", "excursions", "end_time IS NULL OR end_time >= start_time")
    op.create_check_constraint("ck_excursions_duration_nonnegative", "excursions", "duration_minutes IS NULL OR duration_minutes >= 0")
    op.create_check_constraint("ck_excursions_type", "excursions", "excursion_type = 'OUT_OF_RANGE'")
    op.create_check_constraint("ck_excursions_episode_status", "excursions", "episode_status IN ('COMPLETE', 'GAP_AFFECTED', 'INCOMPLETE')")
    op.create_check_constraint("ck_excursions_episode_values", "excursions", "(episode_status = 'INCOMPLETE' AND end_time IS NULL AND duration_minutes IS NULL) OR (episode_status IN ('COMPLETE', 'GAP_AFFECTED') AND end_time IS NOT NULL AND duration_minutes IS NOT NULL)")
    op.create_unique_constraint("uq_excursions_shipment_window_type", "excursions", ["shipment_id", "start_time", "end_time", "excursion_type"])


def downgrade() -> None:
    op.drop_constraint("uq_excursions_shipment_window_type", "excursions", type_="unique")
    op.drop_constraint("ck_excursions_episode_values", "excursions", type_="check")
    op.drop_constraint("ck_excursions_episode_status", "excursions", type_="check")
    op.drop_constraint("ck_excursions_type", "excursions", type_="check")
    op.drop_constraint("ck_excursions_duration_nonnegative", "excursions", type_="check")
    op.drop_constraint("ck_excursions_end_after_start", "excursions", type_="check")
    op.drop_column("excursions", "episode_status")
    op.alter_column("excursions", "excursion_type", existing_type=sa.String(11), type_=sa.String(8), existing_nullable=False)
    op.alter_column("excursions", "duration_minutes", existing_type=sa.Numeric(10, 2), nullable=False)
    op.alter_column("excursions", "end_time", existing_type=sa.DateTime(timezone=True), nullable=False)
    op.create_check_constraint("ck_excursions_end_after_start", "excursions", "end_time >= start_time")
    op.create_check_constraint("ck_excursions_duration_nonnegative", "excursions", "duration_minutes >= 0")
    op.create_check_constraint("ck_excursions_type", "excursions", "excursion_type IN ('HIGH', 'LOW')")
    op.create_unique_constraint("uq_excursions_shipment_window_type", "excursions", ["shipment_id", "start_time", "end_time", "excursion_type"])
