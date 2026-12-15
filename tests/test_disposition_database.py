"""PostgreSQL integration tests for disposition and QA decision persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import (
    Approval,
    AuditLog,
    Disposition,
    Product,
    Shipment,
    User,
)


@pytest.fixture
def disposition_db(isolated_postgres_connection):
    connection = isolated_postgres_connection
    required = {"dispositions", "approvals", "audit_log", "users", "shipments"}
    if not required.issubset(set(inspect(connection).get_table_names())):
        pytest.fail(
            "Isolated test database lacks migration f2a6c91d4e70; "
            "apply Alembic migrations to the documented test URL first."
        )

    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    suffix = uuid4().hex[:16]
    product = Product(
        product_id=1_000_000 + int(suffix[:6], 16),
        product_name=f"Disposition test {suffix}",
        min_temperature_c=2,
        max_temperature_c=8,
        description="Synthetic test product",
    )
    shipment = Shipment(
        shipment_id=f"D-{suffix}",
        product_id=product.product_id,
        logger_id=f"DL-{suffix}",
        lane="test-lane",
        carrier="test-carrier",
        origin="A",
        destination="B",
        dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
        delivery_time=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    standard_user = User(
        full_name="Standard Test User",
        email=f"standard-{suffix}@example.test",
        password_hash="test-only-hash",
        role="STANDARD_USER",
        is_active=True,
    )
    approver = User(
        full_name="Approver Test User",
        email=f"approver-{suffix}@example.test",
        password_hash="test-only-hash",
        role="APPROVER",
        is_active=True,
    )
    session.add_all([product, shipment, standard_user, approver])
    session.commit()
    try:
        yield session, shipment.shipment_id, standard_user, approver
    finally:
        session.close()


def _pending(session: Session, shipment_id: str) -> Disposition:
    disposition = Disposition(
        shipment_id=shipment_id,
        recommended_action="QUARANTINE",
        reasoning="Synthetic QA review scenario",
    )
    session.add(disposition)
    session.flush()
    return disposition


def _check_deferred_constraints(session: Session) -> None:
    # Flush all rows before forcing deferred triggers: SET CONSTRAINTS itself is
    # issued as textual SQL and does not reliably trigger ORM autoflush.
    session.flush()
    session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


def test_model_constraints_and_foreign_keys(disposition_db) -> None:
    session, shipment_id, _standard, approver = disposition_db
    assert {fk.target_fullname for fk in Disposition.__table__.foreign_keys} == {
        "shipments.shipment_id"
    }
    assert {fk.target_fullname for fk in Approval.__table__.foreign_keys} == {
        "dispositions.disposition_id",
        "users.user_id",
    }
    assert any(
        constraint.name == "uq_approvals_disposition_id"
        for constraint in Approval.__table__.constraints
    )

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                Disposition(
                    shipment_id=f"MISSING-{uuid4().hex[:12]}",
                    recommended_action="RELEASE",
                    reasoning="Invalid shipment reference",
                )
            )
            session.flush()

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                Disposition(
                    shipment_id=shipment_id,
                    recommended_action="DISCARD",
                    reasoning="Invalid action",
                )
            )
            session.flush()

    disposition = _pending(session, shipment_id)
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                Approval(
                    disposition_id=disposition.disposition_id,
                    approver_id=approver.user_id,
                    decision="REJECT",
                    final_action="RELEASE",
                )
            )
            session.flush()

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                Approval(
                    disposition_id=disposition.disposition_id,
                    approver_id=approver.user_id,
                    decision="APPROVE",
                    final_action=None,
                )
            )
            session.flush()


def test_pending_disposition_can_be_created(disposition_db) -> None:
    session, shipment_id, _standard, _approver = disposition_db

    disposition = _pending(session, shipment_id)
    _check_deferred_constraints(session)
    session.commit()

    saved = session.get(Disposition, disposition.disposition_id)
    assert saved is not None
    assert saved.status == "PENDING"
    assert saved.approval is None


def test_approval_and_finalization_succeed_in_one_transaction(disposition_db) -> None:
    session, shipment_id, _standard, approver = disposition_db

    disposition = _pending(session, shipment_id)
    session.add(
        Approval(
            disposition_id=disposition.disposition_id,
            approver_id=approver.user_id,
            decision="APPROVE",
            final_action="RELEASE",
            comments="Evidence reviewed",
        )
    )
    session.add(
        AuditLog(
            user_id=approver.user_id,
            action="DISPOSITION_APPROVED",
            entity_type="disposition",
            entity_id=str(disposition.disposition_id),
            details={"final_action": "RELEASE"},
        )
    )
    disposition.status = "APPROVED"
    _check_deferred_constraints(session)
    session.commit()

    saved = session.scalar(
        select(Disposition).where(Disposition.disposition_id == disposition.disposition_id)
    )
    assert saved is not None and saved.status == "APPROVED"
    assert saved.approval is not None
    assert saved.approval.decision == "APPROVE"
    assert saved.approval.final_action == "RELEASE"
    audit = session.scalar(select(AuditLog).where(AuditLog.entity_id == str(disposition.disposition_id)))
    assert audit is not None
    assert audit.user_id == approver.user_id
    assert audit.action == "DISPOSITION_APPROVED"
    assert audit.created_at is not None


def test_rejection_records_approver_without_finalizing_recommendation(
    disposition_db,
) -> None:
    session, shipment_id, _standard, approver = disposition_db

    disposition = _pending(session, shipment_id)
    session.add(
        Approval(
            disposition_id=disposition.disposition_id,
            approver_id=approver.user_id,
            decision="REJECT",
            final_action=None,
            comments="Recommendation rejected; no final action selected",
        )
    )
    disposition.status = "REJECTED"
    _check_deferred_constraints(session)
    session.commit()

    saved = session.get(Disposition, disposition.disposition_id)
    assert saved is not None and saved.status == "REJECTED"
    assert saved.approval is not None
    assert saved.approval.decision == "REJECT"
    assert saved.approval.final_action is None


def test_finalization_without_approval_is_rejected_by_database(disposition_db) -> None:
    session, shipment_id, _standard, _approver = disposition_db
    disposition = _pending(session, shipment_id)
    session.commit()

    disposition.status = "APPROVED"
    session.flush()
    with pytest.raises(IntegrityError, match="approval before finalization"):
        _check_deferred_constraints(session)
    session.rollback()

    saved = session.get(Disposition, disposition.disposition_id)
    assert saved is not None and saved.status == "PENDING"
    assert saved.approval is None


def test_standard_user_cannot_be_recorded_as_approver(disposition_db) -> None:
    session, shipment_id, standard_user, _approver = disposition_db
    disposition = _pending(session, shipment_id)
    session.add(
        Approval(
            disposition_id=disposition.disposition_id,
            approver_id=standard_user.user_id,
            decision="APPROVE",
            final_action="RELEASE",
        )
    )
    disposition.status = "APPROVED"
    session.flush()

    with pytest.raises(IntegrityError, match="APPROVER user"):
        _check_deferred_constraints(session)
    session.rollback()


def test_transaction_rollback_leaves_no_partial_approval_or_audit(disposition_db) -> None:
    session, shipment_id, _standard, approver = disposition_db
    disposition = _pending(session, shipment_id)
    session.commit()

    with pytest.raises(RuntimeError, match="force rollback"):
        with session.begin_nested():
            session.add(
                Approval(
                    disposition_id=disposition.disposition_id,
                    approver_id=approver.user_id,
                    decision="APPROVE",
                    final_action="QUARANTINE",
                )
            )
            session.add(
                AuditLog(
                    user_id=approver.user_id,
                    action="DISPOSITION_APPROVED",
                    entity_type="disposition",
                    entity_id=str(disposition.disposition_id),
                    details={"final_action": "QUARANTINE"},
                )
            )
            disposition.status = "APPROVED"
            session.flush()
            _check_deferred_constraints(session)
            raise RuntimeError("force rollback")

    session.expire_all()
    saved = session.get(Disposition, disposition.disposition_id)
    assert saved is not None and saved.status == "PENDING"
    assert session.scalar(
        select(Approval.approval_id).where(
            Approval.disposition_id == disposition.disposition_id
        )
    ) is None
    assert session.scalar(
        select(AuditLog.audit_id).where(
            AuditLog.entity_id == str(disposition.disposition_id)
        )
    ) is None
