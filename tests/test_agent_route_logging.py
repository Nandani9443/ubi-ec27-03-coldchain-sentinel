"""Focused safe logging tests for the agent recommendation route."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from coldchain_sentinel.agent.service import (
    AgentResponseValidationError,
    InsufficientEvidenceError,
)
from coldchain_sentinel.agent.tools import GoldSummaryNotFoundError, ShipmentNotFoundError
from coldchain_sentinel.api import dependencies
from coldchain_sentinel.api.routers import dispositions
from coldchain_sentinel.rag.answering import AnswerGenerationError
from coldchain_sentinel.rag.config import RagConfigurationError


def test_agent_failure_log_contains_safe_metadata_and_keeps_safe_503(
    monkeypatch, caplog
) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    request_id = "test-request-123"

    @app.middleware("http")
    async def add_test_request_id(request: Request, call_next):  # noqa: ANN001
        request.state.request_id = request_id
        return await call_next(request)

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(user_id=7)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(dispositions, "get_pending_recommendation", lambda *_: None)

    def raise_generation_error(*_args, **_kwargs):
        raise AgentResponseValidationError(
            "invalid_action",
            diagnostics={
                "eligible_chunk_count": 2,
                "eligible_sources": [{"source_path": "docs/sop/demo_sop.md"}],
                "proposed_action_is_null": True,
                "proposed_action_type": "NoneType",
                "proposed_action_is_allowed": False,
            },
        )

    monkeypatch.setattr(dispositions, "create_agent_recommendation", raise_generation_error)
    caplog.set_level("ERROR", logger="coldchain_sentinel.api.routers.dispositions")

    response = TestClient(app).post("/dispositions/SHP-00024/agent-recommend")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "The agent recommendation is temporarily unavailable."
    }
    assert (
        "agent_disposition_generation_failed "
        "request_id=test-request-123 shipment_id=SHP-00024 "
        "error_type=AgentResponseValidationError failure_code=invalid_action"
    ) in caplog.text
    assert '"proposed_action_is_null":true' in caplog.text
    assert '"source_path":"docs/sop/demo_sop.md"' in caplog.text
    record = next(
        record
        for record in caplog.records
        if record.msg.startswith("agent_disposition_generation_failed")
    )
    assert record.diagnostics["eligible_chunk_count"] == 2
    assert "generated answer" not in caplog.text
    assert "reasoning" not in caplog.text


def test_agent_recommendation_requires_authentication(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(
        dispositions,
        "get_pending_recommendation",
        lambda *_: (_ for _ in ()).throw(AssertionError("route must not execute")),
    )

    response = TestClient(app).post("/dispositions/SHP-00024/agent-recommend")

    assert response.status_code == 401


def test_agent_missing_shipment_returns_404_without_persistence(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(user_id=7)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(dispositions, "get_pending_recommendation", lambda *_: None)
    monkeypatch.setattr(
        dispositions,
        "create_agent_recommendation",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            ShipmentNotFoundError("internal shipment detail")
        ),
    )

    response = TestClient(app).post(
        "/dispositions/MISSING-SHIPMENT/agent-recommend"
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Shipment not found"}


def test_agent_generation_log_includes_safe_stage_diagnostics_and_keeps_503(
    monkeypatch, caplog
) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    request_id = "ollama-stage-request-456"

    @app.middleware("http")
    async def add_test_request_id(request: Request, call_next):  # noqa: ANN001
        request.state.request_id = request_id
        return await call_next(request)

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(user_id=7)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(dispositions, "get_pending_recommendation", lambda *_: None)
    monkeypatch.setattr(
        dispositions,
        "create_agent_recommendation",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AnswerGenerationError(
                "Safe public message.",
                failure_code="agent_tool_execution_failed",
                diagnostics={
                    "stage": "agent_tool_execution",
                    "tool_name": "search_sop",
                    "exception_class": "EmbeddingGenerationError",
                },
            )
        ),
    )
    caplog.set_level("ERROR", logger="coldchain_sentinel.api.routers.dispositions")

    response = TestClient(app).post("/dispositions/SHP-00024/agent-recommend")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "The agent recommendation is temporarily unavailable."
    }
    assert "failure_code=agent_tool_execution_failed" in caplog.text
    assert '"stage":"agent_tool_execution"' in caplog.text
    assert '"tool_name":"search_sop"' in caplog.text
    assert '"exception_class":"EmbeddingGenerationError"' in caplog.text
    assert "Safe public message." not in caplog.text


def test_repeated_tool_failure_logs_only_safe_call_metadata(monkeypatch, caplog) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    request_id = "repeated-tool-request-654"

    @app.middleware("http")
    async def add_test_request_id(request: Request, call_next):  # noqa: ANN001
        request.state.request_id = request_id
        return await call_next(request)

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(user_id=7)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(dispositions, "get_pending_recommendation", lambda *_: None)
    monkeypatch.setattr(
        dispositions,
        "create_agent_recommendation",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AgentResponseValidationError(
                "repeated_tool_call",
                stage="tool_loop_control",
                diagnostics={
                    "tool_name": "search_sop",
                    "call_number": 4,
                    "arguments_match_previous": True,
                },
            )
        ),
    )
    caplog.set_level("ERROR", logger="coldchain_sentinel.api.routers.dispositions")

    response = TestClient(app).post("/dispositions/SHP-00024/agent-recommend")

    assert response.status_code == 503
    assert "\"tool_name\":\"search_sop\"" in caplog.text
    assert "\"call_number\":4" in caplog.text
    assert "\"arguments_match_previous\":true" in caplog.text
    assert "prompt" not in caplog.text.lower()
    assert "chunk_text" not in caplog.text.lower()


def test_agent_insufficient_evidence_log_contains_safe_failure_code_and_keeps_409(
    monkeypatch, caplog
) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    request_id = "evidence-request-456"

    @app.middleware("http")
    async def add_test_request_id(request: Request, call_next):  # noqa: ANN001
        request.state.request_id = request_id
        return await call_next(request)

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(user_id=7)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(dispositions, "get_pending_recommendation", lambda *_: None)

    def raise_insufficient_evidence(*_args, **_kwargs):
        raise InsufficientEvidenceError(
            "Evidence unavailable.",
            failure_code="model_abstained",
            diagnostics={
                "eligible_chunk_count": 1,
                "eligible_sources": [{"source_path": "docs/stability/demo.md"}],
                "abstain": True,
                "citation_ids_empty": True,
            },
        )

    monkeypatch.setattr(
        dispositions, "create_agent_recommendation", raise_insufficient_evidence
    )
    caplog.set_level("ERROR", logger="coldchain_sentinel.api.routers.dispositions")

    response = TestClient(app).post("/dispositions/SHP-00024/agent-recommend")

    assert response.status_code == 409
    assert response.json() == {"detail": "Evidence is insufficient for an agent draft"}
    assert (
        "agent_disposition_evidence_insufficient "
        "request_id=evidence-request-456 shipment_id=SHP-00024 "
        "error_type=InsufficientEvidenceError failure_code=model_abstained"
    ) in caplog.text
    assert '"abstain":true' in caplog.text
    record = next(
        record
        for record in caplog.records
        if record.msg.startswith("agent_disposition_evidence_insufficient")
    )
    assert record.diagnostics["citation_ids_empty"] is True
    assert "prompt" not in caplog.text.lower()
    assert "reasoning" not in caplog.text.lower()


def test_missing_gold_summary_log_contains_safe_metadata_and_keeps_409(
    monkeypatch, caplog
) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    request_id = "missing-summary-request-789"

    @app.middleware("http")
    async def add_test_request_id(request: Request, call_next):  # noqa: ANN001
        request.state.request_id = request_id
        return await call_next(request)

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(user_id=7)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(dispositions, "get_pending_recommendation", lambda *_: None)

    def raise_missing_summary(*_args, **_kwargs):
        raise GoldSummaryNotFoundError("Internal lookup detail must not be logged.")

    monkeypatch.setattr(dispositions, "create_agent_recommendation", raise_missing_summary)
    caplog.set_level("ERROR", logger="coldchain_sentinel.api.routers.dispositions")

    response = TestClient(app).post("/dispositions/SHP-00024/agent-recommend")

    assert response.status_code == 409
    assert response.json() == {"detail": "Evidence is insufficient for an agent draft"}
    assert (
        "agent_disposition_evidence_insufficient "
        "request_id=missing-summary-request-789 shipment_id=SHP-00024 "
        "error_type=GoldSummaryNotFoundError failure_code=gold_summary_not_found"
    ) in caplog.text
    assert "Internal lookup detail" not in caplog.text


def test_existing_pending_agent_draft_is_reused_without_calling_llm(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(user_id=7)

    class _Session:
        def __init__(self):
            self.rollback_called = False

        def rollback(self):
            self.rollback_called = True

    session = _Session()
    app.dependency_overrides[dependencies.get_db_session] = lambda: session
    pending = SimpleNamespace(
        disposition_id=21,
        shipment_id="SHP-PENDING",
        recommended_action="QUARANTINE",
        reasoning="Existing pending draft",
        status="PENDING",
        created_at=datetime(2026, 12, 21, tzinfo=UTC),
    )
    monkeypatch.setattr(dispositions, "get_pending_recommendation", lambda *_: pending)

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("LLM generation must not run for an existing pending draft")

    monkeypatch.setattr(dispositions, "create_agent_recommendation", fail_if_called)
    response = TestClient(app).post("/dispositions/SHP-PENDING/agent-recommend")

    assert response.status_code == 200
    assert response.json()["disposition_id"] == 21
    assert response.json()["recommended_action"] == "QUARANTINE"
    assert session.rollback_called is False


def test_pending_lookup_database_failure_is_logged_safely_and_returns_500(
    monkeypatch, caplog
) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    request_id = "pending-lookup-request-321"

    @app.middleware("http")
    async def add_test_request_id(request: Request, call_next):  # noqa: ANN001
        request.state.request_id = request_id
        return await call_next(request)

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(user_id=7)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(
        dispositions,
        "get_pending_recommendation",
        lambda *_: (_ for _ in ()).throw(
            OperationalError("select", {}, RuntimeError("private database detail"))
        ),
    )
    monkeypatch.setattr(
        dispositions,
        "create_agent_recommendation",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Agent generation must not run after preflight failure")
        ),
    )
    caplog.set_level("ERROR", logger="coldchain_sentinel.api.routers.dispositions")

    response = TestClient(app).post("/dispositions/SHP-00024/agent-recommend")

    assert response.status_code == 500
    assert response.json() == {"detail": "Agent draft could not be created"}
    assert (
        "agent_disposition_pending_lookup_failed "
        f"request_id={request_id} shipment_id=SHP-00024 error_type=OperationalError"
    ) in caplog.text
    assert "private database detail" not in caplog.text


def test_rag_configuration_error_logs_safely_and_returns_503(
    monkeypatch, caplog
) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    request_id = "rag-config-error-request-999"

    @app.middleware("http")
    async def add_test_request_id(request: Request, call_next):  # noqa: ANN001
        request.state.request_id = request_id
        return await call_next(request)

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(
        user_id=7
    )
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        rollback=lambda: None
    )
    monkeypatch.setattr(dispositions, "get_pending_recommendation", lambda *_: None)
    monkeypatch.setattr(
        dispositions,
        "create_agent_recommendation",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RagConfigurationError("private env config detail")
        ),
    )
    caplog.set_level("ERROR", logger="coldchain_sentinel.api.routers.dispositions")

    response = TestClient(app).post("/dispositions/SHP-00024/agent-recommend")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "The agent recommendation is temporarily unavailable."
    }
    assert (
        "agent_disposition_generation_failed "
        f"request_id={request_id} shipment_id=SHP-00024 "
        "error_type=RagConfigurationError failure_code=rag_configuration_invalid"
    ) in caplog.text
    assert "private env config detail" not in caplog.text


def test_agent_trace_route_enforces_approver_role_and_handles_missing_trace(
    monkeypatch,
) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        get=lambda _model, disp_id: (
            SimpleNamespace(disposition_id=disp_id, shipment_id="SHP-00024")
            if disp_id in {10, 11}
            else None
        )
    )
    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(
        user_id=7, role="STANDARD_USER"
    )
    forbidden = TestClient(app).get("/dispositions/10/agent-trace")
    assert forbidden.status_code == 403

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(
        user_id=9, role="APPROVER"
    )
    not_found = TestClient(app).get("/dispositions/999/agent-trace")
    assert not_found.status_code == 404

    monkeypatch.setattr(dispositions, "get_disposition_agent_trace", lambda _s, _id: None)
    missing_trace = TestClient(app).get("/dispositions/11/agent-trace")
    assert missing_trace.status_code == 200
    assert missing_trace.json() == {
        "disposition_id": 11,
        "available": False,
        "run_id": None,
        "shipment_id": "SHP-00024",
        "recorded_at": None,
        "tool_calls": [],
        "recommendation": None,
        "validation": None,
        "draft_creation": None,
    }

    sample_trace = {
        "run_id": "agent-run-abc",
        "shipment_id": "SHP-00024",
        "actor_user_id": 7,
        "recorded_at": "2026-12-25T14:00:00+00:00",
        "tool_calls": [
            {
                "sequence_number": 1,
                "tool": "get_excursion_metrics",
                "arguments": {"shipment_id": "SHP-00024"},
                "status": "success",
                "output": {"product_rule_status": "PASS"},
            }
        ],
        "gold_evidence_snapshot": {"secret_should_be_omitted": True},
        "recommendation": {
            "proposed_action": "RELEASE",
            "gold_status": "PASS",
            "rationale": "Persisted Gold status is PASS.",
            "findings": "Within limits.",
            "evidence_interpretation": "Guidance supports release.",
            "citations": [
                {
                    "citation_id": "C1",
                    "chunk_id": 15,
                    "source_name": "demo_sop.md",
                    "source_path": "docs/sop/demo_sop.md",
                    "section_title": "Release",
                }
            ],
            "evidence_quotes": [
                {
                    "citation_id": "C1",
                    "candidate_index": 0,
                    "chunk_id": 15,
                    "source_name": "demo_sop.md",
                    "source_path": "docs/sop/demo_sop.md",
                    "section_title": "Release",
                    "quote": "QA approval is required.",
                }
            ],
        },
        "validation": {"response_valid": True},
        "draft_creation": {"disposition_id": 10, "created": True, "status": "PENDING"},
    }
    monkeypatch.setattr(
        dispositions, "get_disposition_agent_trace", lambda _s, _id: sample_trace
    )
    ok = TestClient(app).get("/dispositions/10/agent-trace")
    assert ok.status_code == 200
    body = ok.json()
    assert body["available"] is True
    assert body["run_id"] == "agent-run-abc"
    assert len(body["tool_calls"]) == 1
    assert body["recommendation"]["proposed_action"] == "RELEASE"
    assert body["recommendation"]["evidence_quotes"][0]["quote"] == "QA approval is required."
    assert "actor_user_id" not in body
    assert "gold_evidence_snapshot" not in body


def test_agent_trace_route_handles_db_error_safely(monkeypatch, caplog) -> None:
    app = FastAPI()
    app.include_router(dispositions.router)
    request_id = "trace-db-error-101"

    @app.middleware("http")
    async def add_test_request_id(request: Request, call_next):  # noqa: ANN001
        request.state.request_id = request_id
        return await call_next(request)

    app.dependency_overrides[dependencies.get_current_user] = lambda: SimpleNamespace(
        user_id=9, role="APPROVER"
    )
    app.dependency_overrides[dependencies.get_db_session] = lambda: SimpleNamespace(
        get=lambda *_args: (_ for _ in ()).throw(
            OperationalError("select", {}, RuntimeError("secret db error"))
        ),
        rollback=lambda: None,
    )
    caplog.set_level("ERROR", logger="coldchain_sentinel.api.routers.dispositions")

    response = TestClient(app).get("/dispositions/10/agent-trace")

    assert response.status_code == 500
    assert response.json() == {"detail": "The disposition agent trace could not be loaded"}
    assert "secret db error" not in caplog.text
    assert "disposition_agent_trace_lookup_failed" in caplog.text
