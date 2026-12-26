"""Isolated PostgreSQL API tests for recommendation and approval endpoints."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import String, delete, func, inspect, select
from sqlalchemy.orm import Session

from coldchain_sentinel.agent import service as agent_service
from coldchain_sentinel.agent.service import get_disposition_agent_trace
from coldchain_sentinel.api.dependencies import get_db_session
from coldchain_sentinel.api.disposition_service import (
    AgentRecommendation,
    create_recommendation,
)
from coldchain_sentinel.api.main import app
from coldchain_sentinel.api.routers import dispositions as dispositions_router
from coldchain_sentinel.api.security import create_access_token
from coldchain_sentinel.database.models import (
    Approval,
    AuditLog,
    Disposition,
    DocumentChunk,
    Product,
    Shipment,
    ShipmentExcursionSummary,
    User,
)
from coldchain_sentinel.product_stability import load_product_stability_rules
from coldchain_sentinel.rag.answering import AgentToolTurn
from coldchain_sentinel.rag.embeddings import EMBEDDING_DIMENSIONS, OllamaEmbedder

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
            AuditLog.entity_type == "disposition",
            AuditLog.entity_id == str(first_body["disposition_id"]),
            AuditLog.action == "DISPOSITION_DRAFT_CREATED",
        )
    ) == 1


def test_agent_recommendation_reuses_pending_draft_without_model_generation(
    disposition_client, monkeypatch
) -> None:
    client, session, shipment_id, token, _approver_token = disposition_client
    initial = _recommend(client, token, shipment_id)
    assert initial.status_code == 201
    existing_id = initial.json()["disposition_id"]
    existing_reasoning = initial.json()["reasoning"]
    audit_count = session.scalar(
        select(func.count(AuditLog.audit_id)).where(
            AuditLog.action == "DISPOSITION_DRAFT_CREATED"
        )
    )

    def unexpected_generation(*_args, **_kwargs):
        pytest.fail("Agent generation must not run when a pending draft already exists")

    monkeypatch.setattr(
        dispositions_router, "create_agent_recommendation", unexpected_generation
    )
    response = client.post(
        f"/dispositions/{shipment_id}/agent-recommend",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["disposition_id"] == existing_id
    assert response.json()["reasoning"] == existing_reasoning
    assert session.scalar(
        select(func.count(AuditLog.audit_id)).where(
            AuditLog.action == "DISPOSITION_DRAFT_CREATED"
        )
    ) == audit_count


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


def test_agent_draft_requires_and_persists_human_approver_decision(
    disposition_client, monkeypatch
) -> None:
    client, session, shipment_id, standard_token, approver_token = disposition_client
    proposal = AgentRecommendation(
        recommended_action="RELEASE",
        reasoning="The persisted Gold status is PASS; QA approval is required.",
        product_rule_status="PASS",
        trace={
            "recommendation": {
                "proposed_action": "RELEASE",
                "gold_status": "PASS",
                "rationale": "Persisted Gold status is PASS.",
                "findings": "Configured checks passed.",
                "citations": [
                    {
                        "citation_id": "C1",
                        "source_name": "demo_sop.md",
                        "source_path": "docs/sop/demo_sop.md",
                        "section_title": "Gold Evaluation",
                    }
                ],
            },
            "validation": {"response_valid": True},
        },
    )

    def create_valid_agent_draft(requested_shipment_id, db_session, actor_user_id):
        return create_recommendation(
            db_session,
            requested_shipment_id,
            actor_user_id,
            agent_proposal=proposal,
        )

    monkeypatch.setattr(
        dispositions_router, "create_agent_recommendation", create_valid_agent_draft
    )
    response = client.post(
        f"/dispositions/{shipment_id}/agent-recommend",
        headers={"Authorization": f"Bearer {standard_token}"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "PENDING"
    assert body["recommended_action"] == "RELEASE"
    disposition_id = body["disposition_id"]
    draft_audit = session.scalar(
        select(AuditLog).where(
            AuditLog.entity_type == "disposition",
            AuditLog.entity_id == str(disposition_id),
            AuditLog.action == "DISPOSITION_DRAFT_CREATED",
        )
    )
    assert draft_audit is not None
    assert draft_audit.details["agent_trace"]["recommendation"]["gold_status"] == "PASS"
    assert (
        draft_audit.details["agent_trace"]["recommendation"]["citations"][0]["source_path"]
        == "docs/sop/demo_sop.md"
    )

    denied = _approve(
        client,
        standard_token,
        disposition_id,
        {"decision": "APPROVE", "final_action": "RELEASE"},
    )
    assert denied.status_code == 403
    assert session.get(Disposition, disposition_id).status == "PENDING"
    assert session.scalar(
        select(func.count(Approval.approval_id)).where(
            Approval.disposition_id == disposition_id
        )
    ) == 0

    approved = _approve(
        client,
        approver_token,
        disposition_id,
        {"decision": "APPROVE", "final_action": "RELEASE"},
    )
    assert approved.status_code == 200
    assert approved.json()["disposition"]["status"] == "APPROVED"
    approval = session.scalar(
        select(Approval).where(Approval.disposition_id == disposition_id)
    )
    assert approval is not None
    assert approval.decision == "APPROVE"
    assert approval.final_action == "RELEASE"
    assert session.get(Disposition, disposition_id).status == "APPROVED"
    approval_audit = session.scalar(
        select(AuditLog).where(
            AuditLog.entity_type == "disposition",
            AuditLog.entity_id == str(disposition_id),
            AuditLog.action == "DISPOSITION_APPROVED",
        )
    )
    assert approval_audit is not None
    assert approval_audit.user_id == approval.approver_id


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
    comments = f"QA note for {decision.lower()}"
    payload: dict[str, object] = {"decision": decision, "comments": comments}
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
    approval = session.scalar(select(Approval).where(Approval.approval_id == body["approval"]["approval_id"]))
    assert approval is not None
    assert approval.comments == comments
    assert audit.details["comments"] == approval.comments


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


def _select_configured_product(session: Session):
    """Find or create a configured stability product in PostgreSQL."""
    rules = load_product_stability_rules().products
    for rule in rules:
        existing = session.get(Product, rule.product_id)
        if existing is not None and existing.product_name == rule.product_name:
            return existing, False
        if existing is None:
            created = Product(
                product_id=rule.product_id,
                product_name=rule.product_name,
                min_temperature_c=rule.normal_minimum_c.value,
                max_temperature_c=rule.normal_maximum_c.value,
                description=f"Synthetic API integration product {rule.product_name}",
            )
            session.add(created)
            session.flush()
            return created, True
    pytest.fail("No configured product ID 1..5 could be matched or inserted for test")


class _PostgresAgentChat:
    """Stateless mocked OllamaChatClient driving native tools from message history."""

    def __init__(
        self,
        *,
        shipment_id: str,
        target_chunk_id: int,
        proposed_action: str = "RELEASE",
        reason_code: str = "CUMULATIVE_WITHIN_LIMIT",
    ) -> None:
        self.shipment_id = shipment_id
        self.target_chunk_id = target_chunk_id
        self.proposed_action = proposed_action
        self.reason_code = reason_code

    def agent_tool_turn(self, messages, _tool_definitions, *, timeout_seconds=None):
        called = []
        metrics = None
        citation_id = "C1"
        for msg in messages:
            if msg.get("role") != "tool":
                continue
            tool_name = msg.get("tool_name")
            called.append(tool_name)
            payload = json.loads(msg["content"])
            if tool_name == "get_excursion_metrics":
                metrics = payload["persisted_gold_metrics"]
            elif tool_name == "search_sop":
                for item in payload.get("eligible_evidence", []):
                    if item["chunk_id"] == self.target_chunk_id:
                        citation_id = item["citation_id"]
                        break
                else:
                    if payload.get("eligible_evidence"):
                        citation_id = payload["eligible_evidence"][0]["citation_id"]

        if "get_excursion_metrics" not in called:
            call = {
                "function": {
                    "name": "get_excursion_metrics",
                    "arguments": {"shipment_id": self.shipment_id},
                }
            }
            return AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": [call]},
                (call,),
            )
        if "get_product_limits" not in called:
            call = {
                "function": {
                    "name": "get_product_limits",
                    "arguments": {"product_id": metrics["product_id"]},
                }
            }
            return AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": [call]},
                (call,),
            )
        if "search_sop" not in called:
            call = {
                "function": {
                    "name": "search_sop",
                    "arguments": {
                        "query": f"{metrics['product_name']} excursion cumulative limit QA"
                    },
                }
            }
            return AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": [call]},
                (call,),
            )
        call = {
            "function": {
                "name": "create_disposition_draft",
                "arguments": {
                    "proposed_action": self.proposed_action,
                    "interpretations": [
                        {
                            "gold_reason_code": self.reason_code,
                            "text": (
                                "Observed cumulative temperature exposure remained within "
                                "the configured limit under SOP review."
                            ),
                            "citation_ids": [citation_id],
                        }
                    ],
                    "evidence_references": [
                        {"citation_id": citation_id, "candidate_index": 0}
                    ],
                    "abstain": False,
                },
            }
        }
        return AgentToolTurn(
            {"role": "assistant", "content": "", "tool_calls": [call]},
            (call,),
        )


def test_agent_recommend_happy_path_persists_draft_trace_and_requires_qa_approval(
    disposition_client, monkeypatch
) -> None:
    client, session, _base_shipment, standard_token, approver_token = disposition_client
    if "document_chunks" not in set(inspect(session.connection()).get_table_names()):
        pytest.fail("Isolated test database lacks document_chunks migration")

    suffix = uuid4().hex[:12]
    product, _ = _select_configured_product(session)
    shipment_id = f"AGOK-{suffix}"
    chunk_text = (
        "All temperature excursions must be reviewed under QA policy before shipment release."
    )
    vector = [1.0] + [0.0] * (EMBEDDING_DIMENSIONS - 1)
    chunk = DocumentChunk(
        source_path=f"docs/sop/api_agent_it_{suffix}.md",
        source_name=f"api_agent_it_{suffix}.md",
        content_checksum=hashlib.sha256(chunk_text.encode("utf-8")).hexdigest(),
        chunk_index=0,
        section_title="Disposition Policy",
        chunk_text=chunk_text,
        embedding=vector,
    )
    shipment = Shipment(
        shipment_id=shipment_id,
        product_id=product.product_id,
        logger_id=f"AGL-{suffix}",
        lane="test-lane",
        carrier="test-carrier",
        origin="A",
        destination="B",
        dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
        delivery_time=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    summary = ShipmentExcursionSummary(
        shipment_id=shipment_id,
        total_readings=12,
        excursion_count=0,
        total_time_out_of_range_minutes=0,
        peak_temperature_c=5,
        mkt_celsius=5,
        mkt_scope="COMPLETE_SHIPMENT",
        evaluation_reasons=[
            {
                "code": "CUMULATIVE_WITHIN_LIMIT",
                "explanation": "Complete cumulative exposure is within the configured limit.",
            }
        ],
        product_rule_status="PASS",
    )
    session.add_all([chunk, shipment, summary])
    session.flush()

    monkeypatch.setattr(
        OllamaEmbedder,
        "embed_texts",
        lambda _self, texts: [list(vector) for _ in texts],
    )
    monkeypatch.setattr(
        agent_service,
        "OllamaChatClient",
        lambda *_args, **_kwargs: _PostgresAgentChat(
            shipment_id=shipment_id,
            target_chunk_id=chunk.chunk_id,
            proposed_action="RELEASE",
        ),
    )

    response = client.post(
        f"/dispositions/{shipment_id}/agent-recommend",
        headers={"Authorization": f"Bearer {standard_token}"},
    )

    assert response.status_code == 201
    body = response.json()
    disposition_id = body["disposition_id"]
    assert body["shipment_id"] == shipment_id
    assert body["status"] == "PENDING"
    assert body["recommended_action"] == "RELEASE"

    trace = get_disposition_agent_trace(session, disposition_id)
    assert trace is not None
    assert trace["run_id"].startswith("agent-run-")
    assert [item["tool"] for item in trace["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "create_disposition_draft",
    ]
    assert trace["draft_creation"] == {
        "validated": True,
        "persisted": True,
        "status": "PENDING",
        "disposition_id": disposition_id,
        "created": True,
    }
    assert trace["recommendation"]["evidence_quotes"][0]["chunk_id"] == chunk.chunk_id
    assert trace["recommendation"]["evidence_quotes"][0]["quote"] == chunk_text

    unauth_trace = client.get(f"/dispositions/{disposition_id}/agent-trace")
    assert unauth_trace.status_code == 401

    forbidden_trace = client.get(
        f"/dispositions/{disposition_id}/agent-trace",
        headers={"Authorization": f"Bearer {standard_token}"},
    )
    assert forbidden_trace.status_code == 403

    trace_res = client.get(
        f"/dispositions/{disposition_id}/agent-trace",
        headers={"Authorization": f"Bearer {approver_token}"},
    )
    assert trace_res.status_code == 200
    trace_body = trace_res.json()
    assert trace_body["available"] is True
    assert trace_body["disposition_id"] == disposition_id
    assert [item["tool"] for item in trace_body["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "create_disposition_draft",
    ]
    assert trace_body["recommendation"]["proposed_action"] == "RELEASE"
    assert trace_body["recommendation"]["evidence_quotes"][0]["quote"] == chunk_text
    assert trace_body["draft_creation"]["disposition_id"] == disposition_id

    denied = _approve(
        client,
        standard_token,
        disposition_id,
        {"decision": "APPROVE", "final_action": "RELEASE"},
    )
    assert denied.status_code == 403

    approved = _approve(
        client,
        approver_token,
        disposition_id,
        {"decision": "APPROVE", "final_action": "RELEASE", "comments": "Verified trace"},
    )
    assert approved.status_code == 200
    assert approved.json()["disposition"]["status"] == "APPROVED"
    assert approved.json()["approval"]["final_action"] == "RELEASE"


def test_agent_recommend_failed_validation_audits_run_without_disposition(
    disposition_client, monkeypatch
) -> None:
    client, session, _base_shipment, standard_token, _approver_token = disposition_client
    suffix = uuid4().hex[:12]
    product, _ = _select_configured_product(session)
    shipment_id = f"AGFL-{suffix}"
    chunk_text = (
        "All temperature excursions must be reviewed under QA policy before shipment release."
    )
    vector = [1.0] + [0.0] * (EMBEDDING_DIMENSIONS - 1)
    chunk = DocumentChunk(
        source_path=f"docs/sop/api_agent_fail_{suffix}.md",
        source_name=f"api_agent_fail_{suffix}.md",
        content_checksum=hashlib.sha256(chunk_text.encode("utf-8")).hexdigest(),
        chunk_index=0,
        section_title="Disposition Policy",
        chunk_text=chunk_text,
        embedding=vector,
    )
    shipment = Shipment(
        shipment_id=shipment_id,
        product_id=product.product_id,
        logger_id=f"AGLF-{suffix}",
        lane="test-lane",
        carrier="test-carrier",
        origin="A",
        destination="B",
        dispatch_time=datetime(2026, 1, 1, tzinfo=UTC),
        delivery_time=datetime(2026, 1, 1, 1, tzinfo=UTC),
    )
    summary = ShipmentExcursionSummary(
        shipment_id=shipment_id,
        total_readings=12,
        excursion_count=0,
        total_time_out_of_range_minutes=0,
        peak_temperature_c=5,
        mkt_celsius=5,
        mkt_scope="COMPLETE_SHIPMENT",
        evaluation_reasons=[
            {
                "code": "CUMULATIVE_WITHIN_LIMIT",
                "explanation": "Complete cumulative exposure is within the configured limit.",
            }
        ],
        product_rule_status="PASS",
    )
    session.add_all([chunk, shipment, summary])
    session.flush()

    monkeypatch.setattr(
        OllamaEmbedder,
        "embed_texts",
        lambda _self, texts: [list(vector) for _ in texts],
    )
    monkeypatch.setattr(
        agent_service,
        "OllamaChatClient",
        lambda *_args, **_kwargs: _PostgresAgentChat(
            shipment_id=shipment_id,
            target_chunk_id=chunk.chunk_id,
            proposed_action="REJECT",  # Invalid action for Gold PASS
        ),
    )

    response = client.post(
        f"/dispositions/{shipment_id}/agent-recommend",
        headers={"Authorization": f"Bearer {standard_token}"},
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "The agent recommendation is temporarily unavailable."
    }
    assert session.scalar(
        select(func.count(Disposition.disposition_id)).where(
            Disposition.shipment_id == shipment_id
        )
    ) == 0

    failed_audit = session.scalar(
        select(AuditLog)
        .where(
            AuditLog.entity_type == "shipment",
            AuditLog.entity_id == shipment_id,
            AuditLog.action == "AGENT_DISPOSITION_RUN_FAILED",
        )
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    assert failed_audit is not None
    assert failed_audit.details["failure_code"] == "invalid_action"
    tool_calls = failed_audit.details["agent_trace"]["tool_calls"]
    assert [item["tool"] for item in tool_calls] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "create_disposition_draft",
    ]
    assert [item["status"] for item in tool_calls] == [
        "success",
        "success",
        "success",
        "error",
    ]


def test_concurrent_agent_recommendations_create_one_pending_draft(
    isolated_postgres_connection, monkeypatch
) -> None:
    """Use separate PostgreSQL sessions to verify concurrent agent draft locking."""
    from sqlalchemy import create_engine

    monkeypatch.setenv("JWT_SECRET_KEY", _JWT_SECRET)
    engine = create_engine(isolated_postgres_connection.engine.url, pool_pre_ping=True)
    suffix = uuid4().hex[:16]
    shipment_id = f"ARACE-{suffix}"
    source_path = f"docs/sop/api_agent_race_{suffix}.md"
    chunk_text = (
        "All temperature excursions must be reviewed under QA policy before shipment release."
    )
    vector = [1.0] + [0.0] * (EMBEDDING_DIMENSIONS - 1)
    user = User(
        full_name="Concurrent Agent User",
        email=f"agrace-{suffix}@example.test",
        password_hash="test-only-hash",
        role="STANDARD_USER",
        is_active=True,
    )
    user_email = user.email
    user_id: int | None = None
    created_product_id: int | None = None
    chunk_id: int | None = None
    try:
        with Session(engine) as seed:
            product, product_created = _select_configured_product(seed)
            if product_created:
                created_product_id = product.product_id
            chunk = DocumentChunk(
                source_path=source_path,
                source_name=f"api_agent_race_{suffix}.md",
                content_checksum=hashlib.sha256(chunk_text.encode("utf-8")).hexdigest(),
                chunk_index=0,
                section_title="Disposition Policy",
                chunk_text=chunk_text,
                embedding=vector,
            )
            seed.add_all([user, chunk])
            seed.flush()
            user_id = user.user_id
            chunk_id = chunk.chunk_id
            seed.add(
                Shipment(
                    shipment_id=shipment_id,
                    product_id=product.product_id,
                    logger_id=f"ARL-{suffix}",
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
                    mkt_scope="COMPLETE_SHIPMENT",
                    evaluation_reasons=[
                        {
                            "code": "CUMULATIVE_WITHIN_LIMIT",
                            "explanation": "Complete cumulative exposure is within limit.",
                        }
                    ],
                    product_rule_status="PASS",
                )
            )
            seed.commit()

        assert user_id is not None
        assert chunk_id is not None
        token = create_access_token(user_id)
        monkeypatch.setattr(
            OllamaEmbedder,
            "embed_texts",
            lambda _self, texts: [list(vector) for _ in texts],
        )
        monkeypatch.setattr(
            agent_service,
            "OllamaChatClient",
            lambda *_args, **_kwargs: _PostgresAgentChat(
                shipment_id=shipment_id,
                target_chunk_id=chunk_id,
                proposed_action="RELEASE",
            ),
        )

        def isolated_session() -> Iterator[Session]:
            with Session(engine) as request_session:
                yield request_session

        app.dependency_overrides[get_db_session] = isolated_session
        barrier = Barrier(2)
        with TestClient(app) as client:
            def send_request():
                barrier.wait()
                return client.post(
                    f"/dispositions/{shipment_id}/agent-recommend",
                    headers={"Authorization": f"Bearer {token}"},
                )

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
                    AuditLog.action == "DISPOSITION_DRAFT_CREATED",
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
            cleanup.execute(
                delete(AuditLog).where(
                    AuditLog.entity_type == "shipment",
                    AuditLog.entity_id == shipment_id,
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
            if chunk_id is not None:
                cleanup.execute(delete(DocumentChunk).where(DocumentChunk.chunk_id == chunk_id))
            if created_product_id is not None:
                cleanup.execute(delete(Product).where(Product.product_id == created_product_id))
            cleanup.execute(delete(User).where(User.email == user_email))
            cleanup.commit()
        engine.dispose()
