"""Isolated PostgreSQL API tests for recommendation and approval endpoints."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import String, delete, func, inspect, select
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import get_db_session
from coldchain_sentinel.api.main import app
from coldchain_sentinel.api.security import create_access_token
from coldchain_sentinel.database.models import (
    Approval,
    AuditLog,
    Disposition,
    Product,
    Shipment,
    ShipmentExcursionSummary,
    User,
)

_JWT_SECRET = "test-only-secret-key-that-is-at-least-32-bytes-long"


@pytest.fixture
def disposition_client(isolated_postgres_connection, monkeypatch):  # noqa: ANN001
    monkeypatch.setenv("JWT_SECRET_KEY", _JWT_SECRET)
    connection = isolated_postgres_connection
    required = {"dispositions", "approvals", "audit_log", "shipment_excursion_summary"}
    if not required.issubset(set(inspect(connection).get_table_names())):
        pytest.fail(
            "Isolated test database lacks migration f2a6c91d4e70; "
            "migrate the guarded test URL before running disposition API tests."
        )

    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    suffix = uuid4().hex[:16]
    product_id = 2_000_000 + int(suffix[:6], 16)
    shipment_id = f"DAPI-{suffix}"
    product = Product(
        product_id=product_id,
        product_name=f"Disposition API product {suffix}",
        min_temperature_c=2,
        max_temperature_c=8,
        description="Synthetic API test product",
    )
    shipment = Shipment(
        shipment_id=shipment_id,
        product_id=product_id,
        logger_id=f"DL-{suffix}",
        lane="test-lane",
        carrier="test-carrier",
        origin="A",
        destination="B",
        dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
        delivery_time=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    standard = User(
        full_name="Disposition Standard User",
        email=f"standard-{suffix}@example.test",
        password_hash="test-only-hash",
        role="STANDARD_USER",
        is_active=True,
    )
    approver = User(
        full_name="Disposition Approver",
        email=f"approver-{suffix}@example.test",
        password_hash="test-only-hash",
        role="APPROVER",
        is_active=True,
    )
    summary = ShipmentExcursionSummary(
        shipment_id=shipment_id,
        total_readings=10,
        excursion_count=1,
        total_time_out_of_range_minutes=5,
        peak_temperature_c=9,
        mkt_celsius=5,
        product_rule_status="PASS",
    )
    session.add_all([product, shipment, standard, approver, summary])
    session.flush()
    standard_token = create_access_token(standard.user_id)
    approver_token = create_access_token(approver.user_id)

    def override_session() -> Iterator[Session]:
        yield session

    app.dependency_overrides[get_db_session] = override_session
    try:
        with TestClient(app) as client:
            yield client, session, shipment_id, standard_token, approver_token
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        session.close()


def _recommend(client: TestClient, token: str, shipment_id: str):
    return client.post(
        f"/dispositions/{shipment_id}/recommend",
        headers={"Authorization": f"Bearer {token}"},
    )


def _approve(
    client: TestClient,
    token: str,
    disposition_id: int,
    payload: dict[str, object],
):
    return client.post(
        f"/dispositions/{disposition_id}/approve",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )


@pytest.mark.parametrize(
    ("product_rule_status", "expected_action"),
    [
        ("PASS", "RELEASE"),
        ("FAIL", "QUARANTINE"),
        ("NOT_EVALUATED", "QUARANTINE"),
    ],
)
def test_recommendation_is_deterministic_and_persisted_with_audit(
    disposition_client, product_rule_status, expected_action
) -> None:
    client, session, shipment_id, standard_token, _approver_token = disposition_client
    summary = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    assert summary is not None
    summary.product_rule_status = product_rule_status
    session.flush()

    response = _recommend(client, standard_token, shipment_id)

    assert response.status_code == 201
    body = response.json()
    assert body["shipment_id"] == shipment_id
    assert body["recommended_action"] == expected_action
    assert body["status"] == "PENDING"
    assert product_rule_status in body["reasoning"]
    assert "QA approval is required" in body["reasoning"]
    assert "not validated pharmaceutical SOP guidance" in body["reasoning"]
    disposition = session.get(Disposition, body["disposition_id"])
    assert disposition is not None
    audit = session.scalar(
        select(AuditLog).where(
            AuditLog.entity_type == "disposition",
            AuditLog.entity_id == str(disposition.disposition_id),
        )
    )
    assert audit is not None
    assert audit.user_id is not None
    assert audit.action == "DISPOSITION_DRAFT_CREATED"
    assert audit.details["product_rule_status"] == product_rule_status


def test_recommendation_requires_existing_shipment_and_gold_summary(
    disposition_client,
) -> None:
    client, session, shipment_id, token, _approver_token = disposition_client

    missing_shipment = _recommend(client, token, "MISSING-SHIPMENT")
    assert missing_shipment.status_code == 404

    summary = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    assert summary is not None
    session.delete(summary)
    session.flush()
    missing_summary = _recommend(client, token, shipment_id)
    assert missing_summary.status_code == 409


def test_repeat_recommendation_returns_existing_pending_without_overwriting(
    disposition_client,
) -> None:
    client, session, shipment_id, token, _approver_token = disposition_client
    first = _recommend(client, token, shipment_id)
    assert first.status_code == 201
    first_body = first.json()
    first_reasoning = first_body["reasoning"]

    summary = session.scalar(
        select(ShipmentExcursionSummary).where(
            ShipmentExcursionSummary.shipment_id == shipment_id
        )
    )
    assert summary is not None
    summary.product_rule_status = "FAIL"
    session.flush()
    second = _recommend(client, token, shipment_id)

    assert second.status_code == 200
    assert second.json()["disposition_id"] == first_body["disposition_id"]
    assert second.json()["recommended_action"] == "RELEASE"
    assert second.json()["reasoning"] == first_reasoning
    assert session.scalar(
        select(func.count(Disposition.disposition_id)).where(
            Disposition.shipment_id == shipment_id,
            Disposition.status == "PENDING",
        )
    ) == 1
    assert session.scalar(
        select(func.count(AuditLog.audit_id)).where(
            AuditLog.action == "DISPOSITION_DRAFT_CREATED"
        )
    ) == 1


def test_recommendation_requires_authentication(disposition_client) -> None:
    client, _session, shipment_id, _standard_token, _approver_token = disposition_client
    response = client.post(f"/dispositions/{shipment_id}/recommend")
    assert response.status_code == 401


def test_approval_requires_authentication(disposition_client) -> None:
    client, _session, _shipment_id, _standard_token, _approver_token = disposition_client
    response = client.post(
        "/dispositions/1/approve",
        json={"decision": "APPROVE", "final_action": "RELEASE"},
    )
    assert response.status_code == 401


def test_standard_user_cannot_approve(disposition_client) -> None:
    client, _session, shipment_id, standard_token, _approver_token = disposition_client
    draft = _recommend(client, standard_token, shipment_id)
    response = _approve(
        client,
        standard_token,
        draft.json()["disposition_id"],
        {"decision": "APPROVE", "final_action": "RELEASE"},
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("decision", "final_action", "expected_status", "expected_final_action"),
    [
        ("APPROVE", "QUARANTINE", "APPROVED", "QUARANTINE"),
        ("APPROVE", "REJECT", "APPROVED", "REJECT"),
        ("REJECT", None, "REJECTED", None),
    ],
)
def test_approver_can_approve_or_reject_transactionally(
    disposition_client, decision, final_action, expected_status, expected_final_action
) -> None:
    client, session, shipment_id, standard_token, approver_token = disposition_client
    draft = _recommend(client, standard_token, shipment_id)
    disposition_id = draft.json()["disposition_id"]
    payload: dict[str, object] = {"decision": decision}
    if final_action is not None:
        payload["final_action"] = final_action

    response = _approve(client, approver_token, disposition_id, payload)

    assert response.status_code == 200
    body = response.json()
    assert body["disposition"]["status"] == expected_status
    assert body["approval"]["decision"] == decision
    assert body["approval"]["final_action"] == expected_final_action
    assert body["approval"]["approver_id"]
    assert body["approval"]["decided_at"]
    audit = session.scalar(
        select(AuditLog).where(
            AuditLog.entity_id == str(disposition_id),
            AuditLog.action.in_(
                ["DISPOSITION_APPROVED", "DISPOSITION_REJECTED"]
            ),
        )
    )
    assert audit is not None
    assert audit.user_id == body["approval"]["approver_id"]


@pytest.mark.parametrize(
    "payload",
    [
        {"decision": "APPROVE"},
        {"decision": "APPROVE", "final_action": "INVALID"},
        {"decision": "REJECT", "final_action": "RELEASE"},
        {"decision": "MAYBE", "final_action": "RELEASE"},
    ],
)
def test_invalid_approval_decision_and_action_combinations_return_422(
    disposition_client, payload
) -> None:
    client, _session, shipment_id, standard_token, approver_token = disposition_client
    draft = _recommend(client, standard_token, shipment_id)
    response = _approve(
        client, approver_token, draft.json()["disposition_id"], payload
    )
    assert response.status_code == 422


def test_unknown_or_finalized_disposition_returns_404_or_409(disposition_client) -> None:
    client, _session, shipment_id, standard_token, approver_token = disposition_client
    missing = _approve(
        client,
        approver_token,
        9_999_999_999,
        {"decision": "APPROVE", "final_action": "RELEASE"},
    )
    assert missing.status_code == 404

    draft = _recommend(client, standard_token, shipment_id)
    disposition_id = draft.json()["disposition_id"]
    first = _approve(
        client,
        approver_token,
        disposition_id,
        {"decision": "APPROVE", "final_action": "RELEASE"},
    )
    second = _approve(
        client,
        approver_token,
        disposition_id,
        {"decision": "REJECT"},
    )
    assert first.status_code == 200
    assert second.status_code == 409


def test_new_recommendation_can_follow_a_finalized_disposition(
    disposition_client,
) -> None:
    client, _session, shipment_id, standard_token, approver_token = disposition_client
    first = _recommend(client, standard_token, shipment_id)
    assert first.status_code == 201
    first_id = first.json()["disposition_id"]
    decision = _approve(
        client,
        approver_token,
        first_id,
        {"decision": "REJECT"},
    )
    assert decision.status_code == 200

    second = _recommend(client, standard_token, shipment_id)
    assert second.status_code == 201
    assert second.json()["disposition_id"] != first_id
    assert second.json()["status"] == "PENDING"


def test_approval_failure_rolls_back_status_approval_and_audit(
    disposition_client, monkeypatch
) -> None:
    from coldchain_sentinel.api import disposition_service

    client, session, shipment_id, standard_token, approver_token = disposition_client
    draft = _recommend(client, standard_token, shipment_id)
    disposition_id = draft.json()["disposition_id"]

    def fail_audit(*_args, **_kwargs):
        raise RuntimeError("injected audit write failure")

    monkeypatch.setattr(disposition_service, "_approval_audit_entry", fail_audit)
    response = _approve(
        client,
        approver_token,
        disposition_id,
        {"decision": "APPROVE", "final_action": "RELEASE"},
    )

    assert response.status_code == 500
    session.expire_all()
    disposition = session.get(Disposition, disposition_id)
    assert disposition is not None and disposition.status == "PENDING"
    assert session.scalar(
        select(Approval.approval_id).where(
            Approval.disposition_id == disposition_id
        )
    ) is None
    assert session.scalar(
        select(AuditLog.audit_id).where(
            AuditLog.entity_id == str(disposition_id),
            AuditLog.action == "DISPOSITION_APPROVED",
        )
    ) is None


def test_concurrent_duplicate_recommendations_create_one_pending_draft(
    isolated_postgres_connection, monkeypatch
) -> None:
    """Use separate real PostgreSQL sessions to exercise the shipment lock."""
    from sqlalchemy import create_engine

    monkeypatch.setenv("JWT_SECRET_KEY", _JWT_SECRET)
    engine = create_engine(isolated_postgres_connection.engine.url, pool_pre_ping=True)
    suffix = uuid4().hex[:16]
    product_id = 3_000_000 + int(suffix[:6], 16)
    shipment_id = f"RACE-{suffix}"
    user = User(
        full_name="Concurrent Recommendation User",
        email=f"race-{suffix}@example.test",
        password_hash="test-only-hash",
        role="STANDARD_USER",
        is_active=True,
    )
    user_email = user.email
    user_id: int | None = None
    try:
        with Session(engine) as seed:
            seed.add_all(
                [
                    Product(
                        product_id=product_id,
                        product_name=f"Concurrent product {suffix}",
                        min_temperature_c=2,
                        max_temperature_c=8,
                        description="Synthetic concurrency test product",
                    ),
                    user,
                ]
            )
            seed.flush()
            user_id = user.user_id
            seed.add(
                Shipment(
                    shipment_id=shipment_id,
                    product_id=product_id,
                    logger_id=f"RL-{suffix}",
                    lane="test-lane",
                    carrier="test-carrier",
                    origin="A",
                    destination="B",
                    dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
                    delivery_time=None,
                )
            )
            seed.add(
                ShipmentExcursionSummary(
                    shipment_id=shipment_id,
                    total_readings=1,
                    excursion_count=0,
                    total_time_out_of_range_minutes=0,
                    peak_temperature_c=5,
                    mkt_celsius=5,
                    product_rule_status="PASS",
                )
            )
            seed.commit()

        assert user_id is not None
        token = create_access_token(user_id)

        def isolated_session() -> Iterator[Session]:
            with Session(engine) as request_session:
                yield request_session

        app.dependency_overrides[get_db_session] = isolated_session
        barrier = Barrier(2)
        with TestClient(app) as client:
            def send_request():
                barrier.wait()
                return _recommend(client, token, shipment_id)

            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(lambda _index: send_request(), range(2)))

        assert sorted(response.status_code for response in responses) == [200, 201]
        disposition_ids = {response.json()["disposition_id"] for response in responses}
        assert len(disposition_ids) == 1
        with Session(engine) as verify:
            assert verify.scalar(
                select(func.count(Disposition.disposition_id)).where(
                    Disposition.shipment_id == shipment_id,
                    Disposition.status == "PENDING",
                )
            ) == 1
            assert verify.scalar(
                select(func.count(AuditLog.audit_id)).where(
                    AuditLog.entity_type == "disposition",
                    AuditLog.entity_id == str(next(iter(disposition_ids))),
                )
            ) == 1
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        with Session(engine) as cleanup:
            disposition_ids = select(Disposition.disposition_id).where(
                Disposition.shipment_id == shipment_id
            )
            cleanup.execute(
                delete(AuditLog).where(
                    AuditLog.entity_type == "disposition",
                    AuditLog.entity_id.in_(
                        select(Disposition.disposition_id.cast(String)).where(
                            Disposition.shipment_id == shipment_id
                        )
                    ),
                )
            )
            cleanup.execute(delete(Approval).where(Approval.disposition_id.in_(disposition_ids)))
            cleanup.execute(delete(Disposition).where(Disposition.shipment_id == shipment_id))
            cleanup.execute(
                delete(ShipmentExcursionSummary).where(
                    ShipmentExcursionSummary.shipment_id == shipment_id
                )
            )
            cleanup.execute(delete(Shipment).where(Shipment.shipment_id == shipment_id))
            cleanup.execute(delete(Product).where(Product.product_id == product_id))
            cleanup.execute(delete(User).where(User.email == user_email))
            cleanup.commit()
        engine.dispose()
