"""add disposition, approval, and audit persistence

Revision ID: f2a6c91d4e70
Revises: a7c1d9e4b602
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "f2a6c91d4e70"
down_revision: Union[str, None] = "a7c1d9e4b602"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "dispositions",
        sa.Column(
            "disposition_id", sa.BigInteger(), sa.Identity(always=True), nullable=False
        ),
        sa.Column("shipment_id", sa.String(length=32), nullable=False),
        sa.Column("recommended_action", sa.String(length=12), nullable=False),
        sa.Column("reasoning", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=10),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "recommended_action IN ('RELEASE', 'QUARANTINE', 'REJECT')",
            name="ck_dispositions_recommended_action",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED')",
            name="ck_dispositions_status",
        ),
        sa.ForeignKeyConstraint(
            ["shipment_id"],
            ["shipments.shipment_id"],
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("disposition_id"),
    )
    op.create_index(
        "ix_dispositions_shipment_created_at",
        "dispositions",
        ["shipment_id", "created_at"],
    )
    op.create_index(
        "ix_dispositions_status_created_at", "dispositions", ["status", "created_at"]
    )

    op.create_table(
        "approvals",
        sa.Column(
            "approval_id", sa.BigInteger(), sa.Identity(always=True), nullable=False
        ),
        sa.Column("disposition_id", sa.BigInteger(), nullable=False),
        sa.Column("approver_id", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=8), nullable=False),
        sa.Column("final_action", sa.String(length=12), nullable=True),
        sa.Column("comments", sa.Text(), nullable=True),
        sa.Column(
            "decided_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "decision IN ('APPROVE', 'REJECT')", name="ck_approvals_decision"
        ),
        sa.CheckConstraint(
            "(decision = 'APPROVE' AND final_action IS NOT NULL "
            "AND final_action IN ('RELEASE', 'QUARANTINE', 'REJECT')) "
            "OR (decision = 'REJECT' AND final_action IS NULL)",
            name="ck_approvals_final_action_by_decision",
        ),
        sa.ForeignKeyConstraint(
            ["approver_id"],
            ["users.user_id"],
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["disposition_id"],
            ["dispositions.disposition_id"],
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("approval_id"),
        sa.UniqueConstraint("disposition_id", name="uq_approvals_disposition_id"),
    )
    op.create_index(
        "ix_approvals_approver_decided_at", "approvals", ["approver_id", "decided_at"]
    )

    op.create_table(
        "audit_log",
        sa.Column("audit_id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("entity_type", sa.String(length=50), nullable=False),
        sa.Column("entity_id", sa.String(length=100), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("audit_id"),
    )
    op.create_index(
        "ix_audit_log_entity_created_at",
        "audit_log",
        ["entity_type", "entity_id", "created_at"],
    )
    op.create_index(
        "ix_audit_log_actor_created_at", "audit_log", ["user_id", "created_at"]
    )
    op.create_index(
        "ix_audit_log_action_created_at", "audit_log", ["action", "created_at"]
    )

    op.execute(
        """
        CREATE FUNCTION enforce_disposition_approval_consistency()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            target_disposition_id BIGINT;
            disposition_status TEXT;
            approval_decision TEXT;
            approval_approver_id INTEGER;
            approver_role TEXT;
            approval_exists BOOLEAN;
        BEGIN
            target_disposition_id := COALESCE(NEW.disposition_id, OLD.disposition_id);

            SELECT status INTO disposition_status
            FROM dispositions
            WHERE disposition_id = target_disposition_id;

            IF NOT FOUND THEN
                RETURN NULL;
            END IF;

            SELECT decision, approver_id
            INTO approval_decision, approval_approver_id
            FROM approvals
            WHERE disposition_id = target_disposition_id;
            approval_exists := FOUND;

            IF NOT approval_exists THEN
                IF disposition_status <> 'PENDING' THEN
                    RAISE EXCEPTION
                        'Disposition % must have an approval before finalization',
                        target_disposition_id
                        USING ERRCODE = '23514';
                END IF;
                RETURN NULL;
            END IF;

            SELECT role INTO approver_role
            FROM users
            WHERE user_id = approval_approver_id;

            IF approver_role IS DISTINCT FROM 'APPROVER' THEN
                RAISE EXCEPTION
                    'Approval for disposition % must be made by an APPROVER user',
                    target_disposition_id
                    USING ERRCODE = '23514';
            END IF;

            IF disposition_status = 'APPROVED' AND approval_decision <> 'APPROVE' THEN
                RAISE EXCEPTION
                    'APPROVED disposition % requires an APPROVE decision',
                    target_disposition_id
                    USING ERRCODE = '23514';
            ELSIF disposition_status = 'REJECTED' AND approval_decision <> 'REJECT' THEN
                RAISE EXCEPTION
                    'REJECTED disposition % requires a REJECT decision',
                    target_disposition_id
                    USING ERRCODE = '23514';
            ELSIF disposition_status = 'PENDING' THEN
                RAISE EXCEPTION
                    'Disposition % with an approval cannot remain PENDING',
                    target_disposition_id
                    USING ERRCODE = '23514';
            END IF;

            RETURN NULL;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER ct_dispositions_approval_consistency
        AFTER INSERT OR UPDATE ON dispositions
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION enforce_disposition_approval_consistency()
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER ct_approvals_disposition_consistency
        AFTER INSERT OR UPDATE OR DELETE ON approvals
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION enforce_disposition_approval_consistency()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER ct_approvals_disposition_consistency ON approvals")
    op.execute("DROP TRIGGER ct_dispositions_approval_consistency ON dispositions")
    op.execute("DROP FUNCTION enforce_disposition_approval_consistency()")
    op.drop_index("ix_audit_log_action_created_at", table_name="audit_log")
    op.drop_index("ix_audit_log_actor_created_at", table_name="audit_log")
    op.drop_index("ix_audit_log_entity_created_at", table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_index("ix_approvals_approver_decided_at", table_name="approvals")
    op.drop_table("approvals")
    op.drop_index("ix_dispositions_status_created_at", table_name="dispositions")
    op.drop_index("ix_dispositions_shipment_created_at", table_name="dispositions")
    op.drop_table("dispositions")
