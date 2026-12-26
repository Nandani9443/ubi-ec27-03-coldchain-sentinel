"""Focused validation tests for evidence-grounded agent proposals."""

from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from coldchain_sentinel.agent import service
from coldchain_sentinel.api import disposition_service
from coldchain_sentinel.database.models import AuditLog, Disposition
from coldchain_sentinel.rag.answering import AgentToolTurn, StructuredOutputError
from coldchain_sentinel.rag.retrieval import RetrievedChunk

_DEFAULT_EVALUATION_REASONS = object()
_TEST_REASON = {
    "code": "CUMULATIVE_WITHIN_LIMIT",
    "explanation": "Complete cumulative exposure is within the configured limit.",
}


def _product_rule(product_id=1):
    return service.tools.get_product_limits(product_id)


def _search_result(query, chunks):
    return service.tools.SopSearchResult(query=query, chunks=tuple(chunks))


class _Chat:
    """Test double simulating a model that drives Ollama native tool calls."""

    def __init__(self, response, *, omit_proposed_action: bool = False):
        self.response = response
        self.omit_proposed_action = omit_proposed_action
        self.system_prompt = None
        self.tool_turns = []
        self.tool_definitions = None
        self.final_response_called = False
        self.context = {}

    def _extract_tool_state(self, messages):
        called = []
        metrics = None
        limits = None
        last_search = None
        for message in messages:
            if message.get("role") != "tool":
                continue
            tool_name = message.get("tool_name")
            called.append(tool_name)
            payload = json.loads(message["content"])
            if tool_name == "get_excursion_metrics":
                metrics = payload.get("persisted_gold_metrics")
                self.context["persisted_gold_metrics"] = metrics
                self.context["gold_evaluation_findings"] = payload.get(
                    "gold_evaluation_findings"
                )
                self.context["mkt_evidence"] = payload.get("mkt_evidence")
            elif tool_name == "get_product_limits":
                limits = payload
                self.context["product_stability_rules"] = limits
            elif tool_name == "search_sop":
                last_search = payload
                self.context["eligible_sop_stability_evidence"] = payload.get(
                    "eligible_evidence", []
                )
        return called, metrics, limits, last_search

    def agent_tool_turn(self, messages, tool_definitions, *, timeout_seconds=None):
        self.system_prompt = messages[0]["content"]
        self.tool_definitions = tool_definitions
        self.tool_turns.append(list(messages))
        called, metrics, _limits, last_search = self._extract_tool_state(messages)

        if "get_excursion_metrics" not in called:
            call = {
                "function": {
                    "name": "get_excursion_metrics",
                    "arguments": {"shipment_id": "S-1"},
                }
            }
            return AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": [call]},
                (call,),
            )
        if "get_product_limits" not in called:
            product_id = metrics["product_id"] if isinstance(metrics, dict) else 1
            call = {
                "function": {
                    "name": "get_product_limits",
                    "arguments": {"product_id": product_id},
                }
            }
            return AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": [call]},
                (call,),
            )
        product_name = metrics["product_name"] if isinstance(metrics, dict) else "product"
        search_count = called.count("search_sop")
        if search_count == 0:
            call = {
                "function": {
                    "name": "search_sop",
                    "arguments": {
                        "query": f"{product_name} storage temperature range excursion stability"
                    },
                }
            }
            return AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": [call]},
                (call,),
            )
        if (
            search_count == 1
            and isinstance(last_search, dict)
            and last_search.get("usable_candidate_count", 0) == 0
        ):
            call = {
                "function": {
                    "name": "search_sop",
                    "arguments": {
                        "query": f"{product_name} permitted excursions duration handling QA"
                    },
                }
            }
            return AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": [call]},
                (call,),
            )
        if "create_disposition_draft" not in called:
            status = (
                metrics.get("product_rule_status")
                if isinstance(metrics, dict)
                else "PASS"
            )
            default_action = {
                "PASS": "RELEASE",
                "FAIL": "QUARANTINE",
                "NOT_EVALUATED": "QUARANTINE",
            }.get(status, "RELEASE")
            if isinstance(self.response, dict):
                draft_args = dict(self.response)
                if not self.omit_proposed_action and "proposed_action" not in draft_args:
                    draft_args["proposed_action"] = default_action
            else:
                draft_args = self.response
            call = {
                "function": {
                    "name": "create_disposition_draft",
                    "arguments": draft_args,
                }
            }
            return AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": [call]},
                (call,),
            )
        return AgentToolTurn({"role": "assistant", "content": ""}, ())

    def agent_final_response(self, _messages, _schema, *, timeout_seconds=None):
        self.final_response_called = True
        raise AssertionError("agent_final_response must not be called in tool-only workflow")


def _chunk(citation_id="C1", source="docs/sop/handling.md", text="Maintain the shipment within its documented storage range."):
    return RetrievedChunk(
        citation_id, int(citation_id[1:]) + 10, source, source.rsplit("/", 1)[-1],
        "Handling", 0, text, 0.9,
    )


def _tools(
    monkeypatch,
    chunks,
    status="PASS",
    evaluation_reasons=_DEFAULT_EVALUATION_REASONS,
):
    product_rule = _product_rule(1)
    if evaluation_reasons is _DEFAULT_EVALUATION_REASONS:
        evaluation_reasons = [_TEST_REASON]
    metrics = service.tools.ExcursionMetrics(
        shipment_id="S-1",
        product_id=1,
        product_name=product_rule.product_name,
        product_rule_status=status,
        total_readings=10,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0"),
        peak_temperature_c=None,
        mkt_celsius=None,
        mkt_scope="NOT_EVALUATED",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(
            tuple(evaluation_reasons) if evaluation_reasons is not None else None
        ),
        evaluation_reasons_available=evaluation_reasons is not None,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    monkeypatch.setattr(
        service.tools,
        "get_product_limits",
        lambda *_: product_rule,
    )
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda query, *_args, **_kwargs: _search_result(query, chunks),
    )


def _reference(
    citation_id="C1",
    candidate_index=0,
):
    return {
        "citation_id": citation_id,
        "candidate_index": candidate_index,
    }


def _payload(references=None, *, abstain=False, gold_reason_codes=None):
    evidence_references = [_reference()] if references is None else references
    reason_codes = (
        list(gold_reason_codes)
        if gold_reason_codes is not None
        else [_TEST_REASON["code"]] * len(evidence_references)
    )
    interpretations = []
    if not abstain and evidence_references:
        interpretations = [
            {
                "gold_reason_code": reason_code,
                "text": "The cited guidance provides context for the persisted shipment finding.",
                "citation_ids": [
                    evidence_references[index % len(evidence_references)]["citation_id"]
                ],
            }
            for index, reason_code in enumerate(reason_codes)
        ]
    return {
        "interpretations": interpretations,
        "evidence_references": evidence_references,
        "abstain": abstain,
    }


@pytest.mark.parametrize(
    "status,action",
    [("PASS", "RELEASE"), ("FAIL", "QUARANTINE"), ("NOT_EVALUATED", "QUARANTINE")],
)
def test_authoritative_gold_status_action_mapping_is_accepted(monkeypatch, status, action):
    _tools(monkeypatch, [_chunk()], status)
    chat = _Chat(_payload())
    proposal, _ = service.generate_disposition_proposal("S-1", object(), chat_client=chat)
    assert proposal.proposed_action == action
    assert proposal.gold_status == status
    assert proposal.factual_claim_count == 1
    assert proposal.citations[0]["citation_id"] == "C1"
    assert "The cited guidance provides context" in proposal.evidence_interpretation
    assert "Python owns persisted Gold" in chat.system_prompt
    assert chat.final_response_called is False
    draft_tool = next(
        tool["function"]
        for tool in chat.tool_definitions
        if tool["function"]["name"] == "create_disposition_draft"
    )
    reference_item_schema = draft_tool["parameters"]["properties"]["evidence_references"][
        "items"
    ]
    reference_properties = reference_item_schema["properties"]
    assert reference_item_schema["required"] == ["citation_id", "candidate_index"]
    assert set(reference_properties) == {"citation_id", "candidate_index"}
    assert reference_properties["citation_id"]["type"] == "string"
    assert reference_properties["citation_id"]["minLength"] == 1
    assert reference_properties["candidate_index"]["type"] == "integer"
    assert reference_properties["candidate_index"]["minimum"] == 0


def test_python_collects_required_evidence_once_before_model_finalization(monkeypatch):
    chunk = _chunk()
    _tools(monkeypatch, [chunk])
    original_metrics = service.tools.get_excursion_metrics
    original_limits = service.tools.get_product_limits
    original_search = service.tools.search_sop
    calls = {"metrics": [], "limits": [], "search": []}

    def get_metrics(shipment, session):
        calls["metrics"].append(shipment)
        return original_metrics(shipment, session)

    def get_limits(product_id):
        calls["limits"].append(product_id)
        return original_limits(product_id)

    def search_sop(query, *args, **kwargs):
        calls["search"].append(query)
        return original_search(query, *args, **kwargs)

    monkeypatch.setattr(service.tools, "get_excursion_metrics", get_metrics)
    monkeypatch.setattr(service.tools, "get_product_limits", get_limits)
    monkeypatch.setattr(service.tools, "search_sop", search_sop)
    chat = _Chat(_payload())

    proposal, trace = service.generate_disposition_proposal(
        "S-1", object(), chat_client=chat
    )

    assert proposal.proposed_action == "RELEASE"
    assert calls["metrics"] == ["S-1"]
    assert calls["limits"] == [1]
    assert len(calls["search"]) == 1
    assert [item["tool"] for item in trace["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "create_disposition_draft",
    ]
    assert chat.tool_definitions == service.AGENT_TOOL_DEFINITIONS
    assert len(chat.tool_turns) == 4
    assert chat.final_response_called is False
    assert [message["role"] for message in chat.tool_turns[-1][:2]] == ["system", "user"]
    assert "Python owns persisted Gold" in chat.tool_turns[-1][0]["content"]
    assert any(
        message.get("role") == "tool" and message.get("tool_name") == "search_sop"
        for message in chat.tool_turns[-1]
    )
    assert chat.context["persisted_gold_metrics"]["shipment_id"] == "S-1"
    assert chat.context["persisted_gold_metrics"]["product_rule_status"] == "PASS"
    assert chat.context["gold_evaluation_findings"] == {
        "available": True,
        "distinct_reason_codes": ["CUMULATIVE_WITHIN_LIMIT"],
        "reasons": [
            {"reason_index": 0, **_TEST_REASON},
        ],
    }
    assert chat.context["mkt_evidence"] == {
        "mkt_celsius": None,
        "scope": "NOT_EVALUATED",
        "scope_available": True,
        "informational_only": True,
    }
    assert chat.context["product_stability_rules"]["product_id"] == 1
    assert chat.context["eligible_sop_stability_evidence"][0]["citation_id"] == "C1"
    assert "chunk_text" not in chat.context["eligible_sop_stability_evidence"][0]
    assert chat.context["eligible_sop_stability_evidence"][0]["passage_candidates"] == [
        {
            "citation_id": "C1",
            "candidate_index": 0,
            "text": chunk.chunk_text,
        }
    ]


def test_model_interprets_persisted_gold_reasons_with_cited_evidence(monkeypatch):
    reasons = [
        {"code": "EVENT_OUTSIDE_PERMITTED_BAND", "explanation": "The observed range is not permitted."},
        {"code": "CUMULATIVE_WITHIN_LIMIT", "explanation": "Complete cumulative exposure is within its limit."},
    ]
    chunk = _chunk("C1", text="The low-temperature band begins at zero degrees Celsius.")
    second_chunk = _chunk("C2", text="Complete cumulative exposure is compared with its configured limit.")
    _tools(monkeypatch, [chunk, second_chunk], "FAIL", evaluation_reasons=reasons)
    payload = _payload(
        references=[
            _reference("C1", 0),
            _reference("C2", 0),
        ],
        gold_reason_codes=[reason["code"] for reason in reasons],
    )
    payload["interpretations"][0]["text"] = (
        "The stored band finding is consistent with a reading below the configured low band."
    )
    chat = _Chat(payload)

    proposal, _trace = service.generate_disposition_proposal(
        "S-1", object(), chat_client=chat
    )

    assert proposal.proposed_action == "QUARANTINE"
    assert [claim["gold_reason_code"] for claim in proposal.factual_claims] == [
        "EVENT_OUTSIDE_PERMITTED_BAND",
        "CUMULATIVE_WITHIN_LIMIT",
    ]
    assert [claim["citations"][0]["citation_id"] for claim in proposal.factual_claims] == [
        "C1",
        "C2",
    ]
    assert [item["citation_id"] for item in proposal.evidence_quotes] == ["C1", "C2"]
    assert "EVENT_OUTSIDE_PERMITTED_BAND" in proposal.excursion_findings
    assert proposal.evidence_interpretation == payload["interpretations"][0]["text"] + " " + payload["interpretations"][1]["text"]
    assert chat.context["gold_evaluation_findings"]["reasons"] == [
        {"reason_index": 0, **reasons[0]},
        {"reason_index": 1, **reasons[1]},
    ]
    gold_snapshot = _trace["gold_evidence_snapshot"]["metrics"]
    reasons[0]["explanation"] = "Mutated after the evidence snapshot was captured."
    assert gold_snapshot["evaluation_reasons"][0]["explanation"] == (
        "The observed range is not permitted."
    )


def test_interpretation_must_cover_persisted_gold_reason_codes(monkeypatch):
    reasons = [
        {"code": "EVENT_OUTSIDE_PERMITTED_BAND", "explanation": "Observed temperature is outside the band."},
        {"code": "SINGLE_EVENT_WITHIN_LIMIT", "explanation": "Observed duration is within the limit."},
    ]
    _tools(monkeypatch, [_chunk()], "FAIL", evaluation_reasons=reasons)
    payload = _payload(gold_reason_codes=["EVENT_OUTSIDE_PERMITTED_BAND"])
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "gold_reason_coverage_mismatch"
    assert persistence_calls == []


def test_unknown_gold_reason_code_is_rejected_before_persistence(monkeypatch):
    reasons = [
        {
            "code": "CUMULATIVE_WITHIN_LIMIT",
            "explanation": "Complete cumulative exposure is within the configured limit.",
        }
    ]
    _tools(monkeypatch, [_chunk()], "FAIL", evaluation_reasons=reasons)
    payload = _payload(gold_reason_codes=["MODEL_INVENTED_REASON"])
    persistence_calls = []
    monkeypatch.setattr(
        service,
        "create_recommendation",
        lambda *args, **kwargs: persistence_calls.append(args),
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "invalid_gold_reason_reference"
    assert persistence_calls == []


def test_interpretation_citation_requires_a_valid_reference(monkeypatch):
    chunk = _chunk()
    _tools(monkeypatch, [chunk])
    payload = _payload()
    payload["interpretations"][0]["citation_ids"] = ["C99"]
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "interpretation_citation_without_quote"
    assert exc_info.value.diagnostics["interpretation_index"] == 0
    assert exc_info.value.diagnostics["gold_reason_code"] == _TEST_REASON["code"]
    assert exc_info.value.diagnostics["missing_citation_ids"] == ["C99"]
    assert exc_info.value.diagnostics["missing_citation_count"] == 1
    assert chunk.chunk_text not in repr(exc_info.value.diagnostics)
    assert persistence_calls == []


def test_interpretation_reports_all_missing_citation_ids_without_evidence_text(monkeypatch):
    chunk = _chunk(text="Private source evidence text.")
    _tools(monkeypatch, [chunk])
    payload = _payload(references=[_reference("C1", 0)])
    payload["interpretations"][0]["citation_ids"] = ["C98", "C99"]

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "interpretation_citation_without_quote"
    assert exc_info.value.diagnostics["interpretation_index"] == 0
    assert exc_info.value.diagnostics["missing_citation_ids"] == ["C98", "C99"]
    assert exc_info.value.diagnostics["missing_citation_count"] == 2
    diagnostics_text = repr(exc_info.value.diagnostics)
    assert chunk.chunk_text not in diagnostics_text
    assert "Maintain the shipment within its documented storage range." not in diagnostics_text


def test_final_schema_keeps_deterministic_action_contract():
    schema = service.AGENT_RECOMMENDATION_RESPONSE_SCHEMA
    assert schema["required"] == ["interpretations", "evidence_references", "abstain"]
    assert "text" in schema["properties"]["interpretations"]["items"]["properties"]
    assert "proposed_action" not in schema["properties"]
    assert schema["anyOf"][0]["properties"]["evidence_references"] == {"maxItems": 0}
    assert schema["anyOf"][1]["properties"]["evidence_references"] == {"minItems": 1}
    assert schema["anyOf"][0]["properties"]["interpretations"] == {"maxItems": 0}
    assert schema["anyOf"][1]["properties"]["interpretations"] == {"minItems": 1}
    assert schema["properties"]["interpretations"]["items"]["properties"][
        "gold_reason_code"
    ] == {"type": "string", "minLength": 1}


@pytest.mark.parametrize(
    ("persisted_reasons", "available", "present"),
    [(None, False, False), ([], True, True)],
)
def test_unavailable_or_empty_gold_reasons_fail_before_limits_search_or_model(
    monkeypatch, persisted_reasons, available, present
):
    _tools(monkeypatch, [_chunk()], "FAIL", evaluation_reasons=persisted_reasons)
    limit_calls = []
    search_calls = []
    monkeypatch.setattr(
        service.tools, "get_product_limits", lambda *_: limit_calls.append("called")
    )
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda *_args, **_kwargs: search_calls.append("called"),
    )
    chat = _Chat(_payload())

    with pytest.raises(service.InsufficientEvidenceError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert exc_info.value.failure_code == "gold_evaluation_reasons_unavailable"
    assert exc_info.value.diagnostics["gold_reasons_available"] is available
    assert exc_info.value.diagnostics["gold_reason_count"] == 0
    assert exc_info.value.diagnostics["persisted_reason_value_present"] is present
    assert limit_calls == []
    assert search_calls == []
    assert chat.final_response_called is False


def test_each_interpretation_citation_requires_its_matching_exact_quote(monkeypatch):
    chunks = [
        _chunk("C1", text="The first eligible evidence statement."),
        _chunk("C2", text="The second eligible evidence statement."),
        _chunk("C3", text="The third eligible evidence statement."),
    ]
    reasons = [
        {"code": f"REASON_{index}", "explanation": f"Persisted reason {index}."}
        for index in range(1, 4)
    ]
    _tools(monkeypatch, chunks, "FAIL", evaluation_reasons=reasons)
    payload = _payload(
        references=[
            _reference("C1", 0),
            _reference("C2", 0),
        ],
        gold_reason_codes=[reason["code"] for reason in reasons],
    )
    payload["interpretations"][2]["citation_ids"] = ["C3"]

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "interpretation_citation_without_quote"


def test_interpretation_requires_a_nonempty_persisted_reason_code(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    payload = _payload()
    payload["interpretations"][0]["gold_reason_code"] = None

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "invalid_interpretation"


def test_empty_sop_search_recovers_once_and_final_model_receives_evidence(monkeypatch):
    chunk = _chunk()
    _tools(monkeypatch, [chunk])
    responses = iter([(), (chunk,)])
    queries = []

    def search_sop(query, *_args, **_kwargs):
        queries.append(query)
        return _search_result(query, next(responses))

    monkeypatch.setattr(service.tools, "search_sop", search_sop)
    chat = _Chat(_payload())

    proposal, trace = service.generate_disposition_proposal(
        "S-1", object(), chat_client=chat
    )

    assert proposal.proposed_action == "RELEASE"
    assert len(queries) == 2
    assert queries[0] != queries[1]
    assert [item["tool"] for item in trace["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "search_sop",
        "create_disposition_draft",
    ]
    evidence = chat.context["eligible_sop_stability_evidence"]
    assert len(evidence) == 1
    assert evidence[0]["citation_id"] == "C1"
    assert "chunk_text" not in evidence[0]
    assert evidence[0]["passage_candidates"] == [
        {
            "citation_id": "C1",
            "candidate_index": 0,
            "text": chunk.chunk_text,
        }
    ]


def test_ineligible_sop_result_recovers_once_to_eligible_evidence(monkeypatch):
    ineligible = _chunk("C1", "docs/architecture/design.md")
    eligible = _chunk("C2", "docs/sop/demo_sop.md", "QA approval is required for final disposition.")
    _tools(monkeypatch, [ineligible])
    responses = iter([(ineligible,), (eligible,)])
    queries = []

    def search_sop(query, *_args, **_kwargs):
        queries.append(query)
        return _search_result(query, next(responses))

    monkeypatch.setattr(service.tools, "search_sop", search_sop)
    chat = _Chat(_payload(references=[_reference("C1", 0)]))

    proposal, trace = service.generate_disposition_proposal(
        "S-1", object(), chat_client=chat
    )

    assert proposal.proposed_action == "RELEASE"
    assert len(queries) == 2
    assert queries[0] != queries[1]
    assert [item["tool"] for item in trace["tool_calls"]].count("get_excursion_metrics") == 1
    assert [item["tool"] for item in trace["tool_calls"]].count("get_product_limits") == 1
    assert [item["tool"] for item in trace["tool_calls"]].count("search_sop") == 2
    assert len(chat.tool_turns) == 5
    assert chat.final_response_called is False
    assert chat.context["eligible_sop_stability_evidence"] == [
        {
            "citation_id": "C1",
            "chunk_id": eligible.chunk_id,
            "source_path": eligible.source_path,
            "source_name": eligible.source_name,
            "section_title": eligible.section_title,
            "passage_candidates": [
                {
                    "citation_id": "C1",
                    "candidate_index": 0,
                    "text": eligible.chunk_text,
                }
            ],
            "relevance": eligible.relevance,
        }
    ]


def test_empty_and_ineligible_sop_searches_fail_closed_without_model_call(monkeypatch):
    ineligible = _chunk("C1", "docs/architecture/design.md")
    _tools(monkeypatch, [ineligible])
    executed_queries = []

    def search_sop(query, *_args, **_kwargs):
        executed_queries.append(query)
        return _search_result(query, (ineligible,))

    monkeypatch.setattr(service.tools, "search_sop", search_sop)
    chat = _Chat(_payload())

    with pytest.raises(service.InsufficientEvidenceError, match="No relevant SOP") as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert exc_info.value.failure_code == "no_eligible_chunks"
    assert len(executed_queries) == 2
    assert chat.final_response_called is False

def test_metrics_shipment_identity_mismatch_fails_before_limits_or_model(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    metrics = SimpleNamespace(
        shipment_id="OTHER", product_id=1, product_name="Demo", product_rule_status="PASS"
    )
    limits_calls = []
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    monkeypatch.setattr(
        service.tools, "get_product_limits", lambda value: limits_calls.append(value)
    )
    chat = _Chat(_payload())

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert exc_info.value.failure_code == "shipment_identity_mismatch"
    assert limits_calls == []
    assert chat.final_response_called is False


@pytest.mark.parametrize("product_id", [None, "1", True, 0, -1, 2_147_483_648])
def test_invalid_metrics_product_id_fails_before_limits_or_model(monkeypatch, product_id):
    _tools(monkeypatch, [_chunk()])
    metrics = SimpleNamespace(
        shipment_id="S-1", product_id=product_id, product_name="Demo", product_rule_status="PASS"
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limits_calls = []
    monkeypatch.setattr(
        service.tools, "get_product_limits", lambda value: limits_calls.append(value)
    )
    chat = _Chat(_payload())

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert exc_info.value.failure_code == "product_identity_invalid"
    assert limits_calls == []
    assert chat.final_response_called is False


def test_missing_metrics_product_id_fails_before_limits_or_model(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    metrics = SimpleNamespace(
        shipment_id="S-1", product_name="Demo", product_rule_status="PASS"
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limits_calls = []
    monkeypatch.setattr(
        service.tools, "get_product_limits", lambda value: limits_calls.append(value)
    )
    chat = _Chat(_payload())

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert exc_info.value.failure_code == "product_identity_invalid"
    assert limits_calls == []
    assert chat.final_response_called is False


def test_product_limits_must_match_persisted_shipment_product(monkeypatch):
    other_product_rule = _product_rule(2)
    _tools(monkeypatch, [_chunk()])
    monkeypatch.setattr(
        service.tools,
        "get_product_limits",
        lambda *_: other_product_rule,
    )
    chat = _Chat(_payload())

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert exc_info.value.failure_code == "product_limits_identity_mismatch"
    assert exc_info.value.diagnostics["product_id_matches_shipment"] is False
    assert chat.final_response_called is False


def test_evidence_tool_failure_fails_closed_without_model_call(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    monkeypatch.setattr(
        service.tools,
        "get_excursion_metrics",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("private db detail")),
    )
    chat = _Chat(_payload())

    with pytest.raises(service.AnswerGenerationError, match="evidence collection failed") as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert "private db detail" not in str(exc_info.value)
    assert exc_info.value.failure_code == "agent_tool_execution_failed"
    assert exc_info.value.diagnostics["stage"] == "agent_evidence_collection"
    assert exc_info.value.diagnostics["tool_name"] == "get_excursion_metrics"
    assert exc_info.value.diagnostics["exception_class"] == "RuntimeError"
    assert exc_info.value.diagnostics["run_id"].startswith("agent-run-")
    assert exc_info.value.diagnostics["tool_calls"][0]["status"] == "error"
    assert isinstance(exc_info.value.__cause__, RuntimeError)
    assert chat.final_response_called is False


@pytest.mark.parametrize(
    "product_id,product_name",
    [
        (1, "VaxGuard-Alpha"),
        (2, "ImmunoShield-Beta"),
        (3, "CryoVax-Gamma"),
        (4, "UltraCold-Delta"),
        (5, "AeroMune-Epsilon"),
    ],
)
def test_agent_product_limits_and_stability_sources_match_each_product(
    monkeypatch, product_id, product_name
):
    sop_chunk = _chunk("C1", "docs/sop/demo_sop.md")
    product_chunks = [
        _chunk(f"C{index + 2}", f"docs/stability/{name}.md", f"Rules for {name}.")
        for index, name in enumerate(
            [
                "VaxGuard-Alpha",
                "ImmunoShield-Beta",
                "CryoVax-Gamma",
                "UltraCold-Delta",
                "AeroMune-Epsilon",
            ]
        )
    ]
    overview = _chunk(
        "C7", "docs/stability/stability-rules-overview.md", "General project stability rules."
    )
    product_rule = _product_rule(product_id)
    metrics = service.tools.ExcursionMetrics(
        shipment_id="S-1",
        product_id=product_id,
        product_name=product_rule.product_name,
        product_rule_status="PASS",
        total_readings=10,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0"),
        peak_temperature_c=None,
        mkt_celsius=None,
        mkt_scope="NOT_EVALUATED",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(
            {
                "code": "CUMULATIVE_WITHIN_LIMIT",
                "explanation": "Complete cumulative exposure is within the configured limit.",
            },
        ),
        evaluation_reasons_available=True,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limit_ids = []
    monkeypatch.setattr(
        service.tools,
        "get_product_limits",
        lambda value: (
            limit_ids.append(value)
            or product_rule
        ),
    )
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda query, *_args, **_kwargs: _search_result(
            query, [sop_chunk, *product_chunks, overview]
        ),
    )
    chat = _Chat(_payload(references=[_reference("C1", 0)]))

    service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert limit_ids == [product_id]
    assert [item["source_path"] for item in chat.context["eligible_sop_stability_evidence"]] == [
        "docs/sop/demo_sop.md",
        f"docs/stability/{product_name}.md",
        "docs/stability/stability-rules-overview.md",
    ]


@pytest.mark.parametrize("action", ["RELEASE", "REJECT", None])
def test_model_cannot_supply_or_override_action_before_persistence(monkeypatch, action):
    _tools(monkeypatch, [_chunk()], "FAIL")
    payload = _payload()
    payload["proposed_action"] = action
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )
    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))
    assert exc_info.value.failure_code == "invalid_action"
    assert persistence_calls == []


def test_abstention_with_attempted_action_is_rejected_before_persistence(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    response = _payload(references=[], abstain=True)
    response["proposed_action"] = "QUARANTINE"
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.InsufficientEvidenceError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(response))

    assert exc_info.value.failure_code == "model_abstained"
    assert persistence_calls == []


def test_mismatched_response_shipment_id_is_rejected_before_persistence(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    response = _payload()
    response["shipment_id"] = "OTHER-SHIPMENT"
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(response))

    assert exc_info.value.failure_code == "invalid_tool_arguments"
    assert persistence_calls == []


@pytest.mark.parametrize(
    ("field", "value", "failure_code"),
    [
        ("interpretations", "not-an-array", "invalid_interpretations"),
        ("abstain", "false", "invalid_abstain"),
        ("evidence_references", "not-an-array", "invalid_evidence_references"),
    ],
)
def test_incorrect_final_response_field_types_fail_closed_before_persistence(
    monkeypatch, field, value, failure_code
):
    _tools(monkeypatch, [_chunk()])
    response = _payload()
    response[field] = value
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(
        (service.AgentResponseValidationError, service.InsufficientEvidenceError)
    ) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(response))

    assert exc_info.value.failure_code == failure_code
    assert persistence_calls == []


def test_missing_final_response_field_fails_closed_before_persistence(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    response = _payload()
    del response["evidence_references"]
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(response))

    assert exc_info.value.failure_code == "invalid_tool_arguments"
    assert persistence_calls == []


def test_malformed_structured_final_response_fails_closed_before_persistence(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    persistence_calls = []
    model_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    class MalformedChat(_Chat):
        def __init__(self):
            super().__init__({})

        def agent_tool_turn(self, messages, tool_definitions, *, timeout_seconds=None):
            called, _metrics, _limits, _last_search = self._extract_tool_state(messages)
            if "search_sop" in called:
                model_calls.append("called")
                raise StructuredOutputError(
                    "Ollama returned malformed structured output.",
                    failure_code="ollama_tool_selection_invalid_response",
                )
            return super().agent_tool_turn(
                messages, tool_definitions, timeout_seconds=timeout_seconds
            )

    with pytest.raises(service.AnswerGenerationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=MalformedChat())

    assert exc_info.value.failure_code == "ollama_tool_selection_invalid_response"
    assert persistence_calls == []
    assert model_calls == ["called"]


def test_non_object_final_response_fails_closed_before_persistence(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(["not", "object"]))

    assert exc_info.value.failure_code == "invalid_tool_arguments"
    assert persistence_calls == []


def test_multiple_claims_keep_separate_citations(monkeypatch):
    first = _chunk("C1", text="Maintain the shipment within its documented storage range.")
    second = _chunk("C2", text="QA approval is required before final disposition.")
    _tools(monkeypatch, [first, second])
    references = [_reference("C1", 0), _reference("C2", 0)]
    proposal, _ = service.generate_disposition_proposal(
        "S-1", object(), chat_client=_Chat(_payload(references=references))
    )
    assert proposal.factual_claim_count == 2
    assert [item["citation_id"] for item in proposal.citations] == ["C1", "C2"]
    assert first.chunk_text in proposal.excursion_findings
    assert second.chunk_text in proposal.excursion_findings


def test_claim_without_citation_is_insufficient_and_never_persisted(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    payload = _payload(references=[])
    calls = []
    monkeypatch.setattr(service, "create_recommendation", lambda *a, **k: calls.append(a))
    with pytest.raises(service.InsufficientEvidenceError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))
    assert exc_info.value.failure_code == "no_citation_ids"
    assert calls == []


def test_unknown_citation_id_is_rejected(monkeypatch):
    chunk_text = "Private-to-test-source phrase that must not enter validation diagnostics."
    _tools(monkeypatch, [_chunk(text=chunk_text)])
    calls = []
    monkeypatch.setattr(service, "create_recommendation", lambda *a, **k: calls.append(a))
    with pytest.raises(
        service.AgentResponseValidationError, match="invalid_citation"
    ) as exc_info:
        service.create_agent_recommendation(
            "S-1", object(), 7,
            chat_client=_Chat(_payload(references=[_reference("C99", 0)])),
        )
    diagnostics = exc_info.value.diagnostics
    assert diagnostics["all_citation_ids_retrieved"] is False
    assert diagnostics["all_quotes_match_retrieved_text"] is False
    assert diagnostics["evidence_reference_failures"] == [
        {
            "reference_index": 0,
            "citation_id": "C99",
            "resolved_chunk_id": None,
            "candidate_index_type": "int",
            "failure_category": "citation_chunk_not_found",
        }
    ]
    serialized_diagnostics = json.dumps(diagnostics)
    assert chunk_text not in serialized_diagnostics
    assert calls == []


def test_passage_candidates_are_deterministic_and_preserve_exact_text():
    chunk_text = (
        "Store at 2.0°C to 8.0°C  with calibrated logging. "
        "Note.\n"
        "|---|---|\n"
        "QA approval is mandatory before release!\n"
        + ("X" * 501)
    )
    chunk = _chunk("C2", source="docs/stability/VaxGuard-Alpha.md", text=chunk_text)

    first_run = service._passage_candidates(chunk)
    second_run = service._passage_candidates(chunk)

    assert first_run == second_run
    assert [item["candidate_index"] for item in first_run] == [0, 1]
    assert first_run[0] == {
        "citation_id": "C2",
        "candidate_index": 0,
        "chunk_id": chunk.chunk_id,
        "source_name": chunk.source_name,
        "source_path": chunk.source_path,
        "section_title": chunk.section_title,
        "text": "Store at 2.0°C to 8.0°C  with calibrated logging.",
    }
    assert first_run[1]["text"] == "QA approval is mandatory before release!"
    assert first_run[0]["text"] in chunk.chunk_text
    assert first_run[1]["text"] in chunk.chunk_text


def test_candidate_catalog_is_included_in_model_request_and_prompt(monkeypatch):
    first = _chunk(
        "C1",
        source="docs/sop/handling.md",
        text="First SOP sentence about logging. Second SOP sentence about QA review.",
    )
    second = _chunk(
        "C2",
        source="docs/stability/VaxGuard-Alpha.md",
        text="Maintain temperature between 2°C and 8°C.",
    )
    _tools(monkeypatch, [first, second])
    chat = _Chat(_payload(references=[_reference("C1", 1)]))

    proposal, _ = service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    evidence = chat.context["eligible_sop_stability_evidence"]
    assert evidence[0]["passage_candidates"] == [
        {
            "citation_id": "C1",
            "candidate_index": 0,
            "text": "First SOP sentence about logging.",
        },
        {
            "citation_id": "C1",
            "candidate_index": 1,
            "text": "Second SOP sentence about QA review.",
        },
    ]
    assert evidence[1]["passage_candidates"] == [
        {
            "citation_id": "C2",
            "candidate_index": 0,
            "text": "Maintain temperature between 2°C and 8°C.",
        }
    ]
    assert proposal.evidence_quotes[0]["quote"] == "Second SOP sentence about QA review."
    assert proposal.evidence_quotes[0]["candidate_index"] == 1
    assert "passage_candidates" in chat.system_prompt
    assert "never generate character offsets" in chat.system_prompt
    assert "paraphrased evidence quotations" in chat.system_prompt
    assert "offsets" not in chat.system_prompt.replace(
        "never generate character offsets", ""
    )


def test_candidate_indexes_are_scoped_to_citation_ids_and_resolved_from_catalog(monkeypatch):
    first = _chunk("C1", text="First SOP sentence one. First SOP sentence two.")
    second_text = "Second SOP sentence zero. Second SOP sentence one."
    second = _chunk("C2", text=second_text)
    _tools(monkeypatch, [first, second])
    chat = _Chat(_payload(references=[_reference("C1", 1), _reference("C2", 0)]))

    proposal, _ = service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert [q["citation_id"] for q in proposal.evidence_quotes] == ["C1", "C2"]
    assert [q["candidate_index"] for q in proposal.evidence_quotes] == [1, 0]
    assert [q["quote"] for q in proposal.evidence_quotes] == [
        "First SOP sentence two.",
        "Second SOP sentence zero.",
    ]


def test_ineligible_source_citation_is_rejected(monkeypatch):
    ineligible_chunk = _chunk("C1", "docs/architecture/design.md")
    _tools(monkeypatch, [ineligible_chunk])
    search_queries = []

    def search_sop(query, *_args, **_kwargs):
        search_queries.append(query)
        return _search_result(query, (ineligible_chunk,))

    monkeypatch.setattr(service.tools, "search_sop", search_sop)
    chat = _Chat(_payload())

    with pytest.raises(service.InsufficientEvidenceError, match="No relevant SOP") as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert exc_info.value.failure_code == "no_eligible_chunks"
    assert exc_info.value.diagnostics["search_attempt_count"] == 2
    assert len(search_queries) == 2
    assert search_queries[0] != search_queries[1]
    assert chat.final_response_called is False


def test_unusable_chunk_candidates_fail_closed_before_model_call(monkeypatch):
    tiny_chunk = _chunk("C1", text="Too short.")
    _tools(monkeypatch, [tiny_chunk])
    chat = _Chat(_payload())

    with pytest.raises(service.InsufficientEvidenceError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert exc_info.value.failure_code == "no_passage_candidates"
    assert chat.final_response_called is False


@pytest.mark.parametrize(
    "extra_fields",
    [
        {"quote": "Fabricated model quote text."},
        {"text": "Paraphrased candidate text."},
        {"start_offset": 0, "end_offset": 10},
    ],
)
def test_model_generated_quote_or_offset_fields_are_rejected(monkeypatch, extra_fields):
    _tools(monkeypatch, [_chunk()])
    response = _payload()
    response["evidence_references"][0].update(extra_fields)
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(
        service.AgentResponseValidationError, match="invalid_evidence_reference"
    ):
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(response))

    assert persistence_calls == []


def test_short_numerical_range_candidate_is_valid_evidence(monkeypatch):
    chunk = _chunk(text="2°C–8°C. Maintain the logger with the shipment.")
    _tools(monkeypatch, [chunk])
    proposal, _ = service.generate_disposition_proposal(
        "S-1", object(), chat_client=_Chat(_payload(references=[_reference("C1", 0)]))
    )
    assert proposal.evidence_quotes[0]["quote"] == "2°C–8°C."
    assert proposal.evidence_quotes[0]["candidate_index"] == 0


@pytest.mark.parametrize("bad_index", [-1, 2, 99])
def test_out_of_bounds_candidate_index_fails_closed(monkeypatch, bad_index):
    first = _chunk("C1", text="First sentence is valid. Second sentence is valid.")
    second_text = "Second chunk sentence that must not leak."
    second = _chunk("C2", text=second_text)
    _tools(monkeypatch, [first, second])
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation(
            "S-1",
            object(),
            7,
            chat_client=_Chat(_payload(references=[_reference("C1", bad_index)])),
        )

    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["all_citation_ids_retrieved"] is True
    assert exc_info.value.diagnostics["all_quotes_match_retrieved_text"] is False
    assert exc_info.value.diagnostics["evidence_reference_failures"] == [
        {
            "reference_index": 0,
            "citation_id": "C1",
            "resolved_chunk_id": first.chunk_id,
            "candidate_index": bad_index,
            "candidate_count": 2,
            "failure_category": "candidate_index_out_of_bounds",
        }
    ]
    serialized_diagnostics = json.dumps(exc_info.value.diagnostics)
    assert second_text not in serialized_diagnostics
    assert first.chunk_text not in serialized_diagnostics
    assert persistence_calls == []


@pytest.mark.parametrize("bad_index", [True, False, 0.0, "0", None, [0]])
def test_boolean_and_non_integer_candidate_indexes_fail_closed(monkeypatch, bad_index):
    chunk = _chunk(text="Valid eligible SOP passage for testing.")
    _tools(monkeypatch, [chunk])
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation(
            "S-1",
            object(),
            7,
            chat_client=_Chat(_payload(references=[_reference("C1", bad_index)])),
        )

    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["evidence_reference_failures"] == [
        {
            "reference_index": 0,
            "citation_id": "C1",
            "resolved_chunk_id": chunk.chunk_id,
            "candidate_index_type": type(bad_index).__name__,
            "failure_category": "candidate_index_type_invalid",
        }
    ]
    assert persistence_calls == []


def test_duplicate_candidate_reference_fails_closed(monkeypatch):
    chunk = _chunk(text="Maintain the shipment within its documented storage range.")
    _tools(monkeypatch, [chunk])
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )
    references = [_reference("C1", 0), _reference("C1", 0)]

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation(
            "S-1",
            object(),
            7,
            chat_client=_Chat(_payload(references=references)),
        )

    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["evidence_reference_failures"] == [
        {
            "reference_index": 1,
            "citation_id": "C1",
            "resolved_chunk_id": chunk.chunk_id,
            "candidate_index": 0,
            "failure_category": "duplicate_evidence_reference",
        }
    ]
    assert persistence_calls == []


def test_tampered_candidate_provenance_fails_closed(monkeypatch):
    chunk = _chunk(text="Maintain the shipment within its documented storage range.")
    _tools(monkeypatch, [chunk])
    monkeypatch.setattr(
        service,
        "_passage_candidates",
        lambda item: (
            {
                "citation_id": item.citation_id,
                "candidate_index": 0,
                "chunk_id": item.chunk_id + 999,
                "source_name": item.source_name,
                "source_path": item.source_path,
                "section_title": item.section_title,
                "text": item.chunk_text,
            },
        ),
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal(
            "S-1", object(), chat_client=_Chat(_payload(references=[_reference("C1", 0)]))
        )

    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["evidence_reference_failures"][0][
        "failure_category"
    ] == "candidate_provenance_mismatch"


def test_low_quality_candidate_fails_closed_even_if_supplied(monkeypatch):
    chunk = _chunk(text="Maintain the shipment within its documented storage range.")
    _tools(monkeypatch, [chunk])
    monkeypatch.setattr(
        service,
        "_passage_candidates",
        lambda item: (
            {
                "citation_id": item.citation_id,
                "candidate_index": 0,
                "chunk_id": item.chunk_id,
                "source_name": item.source_name,
                "source_path": item.source_path,
                "section_title": item.section_title,
                "text": "within",
            },
        ),
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal(
            "S-1", object(), chat_client=_Chat(_payload(references=[_reference("C1", 0)]))
        )

    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["evidence_reference_failures"][0][
        "failure_category"
    ] == "candidate_evidence_low_quality"


def test_model_abstention_remains_insufficient(monkeypatch):
    eligible_chunks = [
        _chunk(f"C{index}", text=f"Eligible supporting sentence {index}.")
        for index in range(1, 6)
    ]
    _tools(monkeypatch, eligible_chunks)
    payload = _payload(references=[], abstain=True)
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )
    with pytest.raises(service.InsufficientEvidenceError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))
    assert exc_info.value.failure_code == "model_abstained"
    assert exc_info.value.diagnostics["eligible_chunk_count"] == 5
    assert "proposed_action" not in payload
    assert persistence_calls == []


def test_abstention_with_evidence_references_is_rejected_before_persistence(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    response = _payload(references=[_reference()], abstain=True)
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(response))

    assert exc_info.value.failure_code == "invalid_abstention_contract"
    assert persistence_calls == []


def test_model_cannot_supply_or_override_gold_status(monkeypatch):
    _tools(monkeypatch, [_chunk()], "FAIL")
    response = _payload()
    response["gold_status"] = "PASS"
    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=_Chat(response))
    assert exc_info.value.failure_code == "invalid_tool_arguments"


def test_trace_persisted_to_audit_preserves_provenance_and_excludes_offsets(monkeypatch):
    reasons = [
        {"code": "EVENT_OUTSIDE_PERMITTED_BAND", "explanation": "Observed range is outside the configured band."}
    ]
    chunk = _chunk()
    _tools(monkeypatch, [chunk], "FAIL", evaluation_reasons=reasons)
    captured = {}

    def capture(_session, _shipment, _actor, *, agent_proposal):
        captured["trace"] = agent_proposal.trace
        return SimpleNamespace(created=True)

    monkeypatch.setattr(service, "create_recommendation", capture)
    service.create_agent_recommendation(
        "S-1",
        object(),
        7,
        chat_client=_Chat(_payload(gold_reason_codes=[reasons[0]["code"]])),
    )
    trace = captured["trace"]
    assert trace["shipment_id"] == "S-1"
    assert trace["actor_user_id"] == 7
    assert trace["recommendation"]["proposed_action"] == "QUARANTINE"
    assert trace["recommendation"]["citations"][0]["source_path"] == "docs/sop/handling.md"
    assert trace["validation"]["all_claims_quote_supported"] is True
    assert trace["validation"]["all_gold_reason_codes_referenced"] is True
    snapshot = trace["gold_evidence_snapshot"]
    assert snapshot["snapshot_version"] == 1
    assert snapshot["metrics"]["shipment_id"] == "S-1"
    assert snapshot["metrics"]["product_rule_status"] == "FAIL"
    assert snapshot["metrics"]["evaluation_reasons"] == reasons
    assert snapshot["metrics"]["mkt_scope"] == "NOT_EVALUATED"
    assert json.loads(json.dumps(snapshot))["metrics"]["evaluation_reasons"] == reasons
    expected_evidence = {
        "citation_id": "C1",
        "candidate_index": 0,
        "chunk_id": chunk.chunk_id,
        "source_name": chunk.source_name,
        "source_path": chunk.source_path,
        "section_title": chunk.section_title,
        "quote": chunk.chunk_text,
    }
    assert trace["recommendation"]["evidence_quotes"] == [expected_evidence]
    serialized_trace = json.loads(json.dumps(trace))
    assert serialized_trace["recommendation"]["evidence_quotes"] == [expected_evidence]
    assert serialized_trace["recommendation"]["factual_claims"][0]["evidence_quotes"] == [
        expected_evidence
    ]
    assert "start_offset" not in json.dumps(serialized_trace)
    assert "end_offset" not in json.dumps(serialized_trace)
    assert trace["recommendation"]["evidence_interpretation"]
    assert "tool_outputs" not in trace
    assert "reasoning" not in trace["recommendation"]


@pytest.mark.parametrize(
    "trivial_text",
    [
        "a",
        "ok",
        "Good.",
        "12345678901234567890",
        "test test test test test",
        "!!! ??? --- *** ###",
    ],
)
def test_trivial_or_non_substantive_interpretation_is_rejected(monkeypatch, trivial_text):
    _tools(monkeypatch, [_chunk()])
    payload = _payload()
    payload["interpretations"][0]["text"] = trivial_text
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "invalid_interpretation"
    assert persistence_calls == []


def test_short_legitimate_technical_interpretation_is_accepted(monkeypatch):
    _tools(
        monkeypatch,
        [_chunk(text="Single excursion episode must not exceed 30 minutes inclusive.")],
        "FAIL",
        evaluation_reasons=[
            {
                "code": "SINGLE_EVENT_DURATION_EXCEEDED",
                "explanation": "Continuous episode exceeded 30 minute maximum.",
            }
        ],
    )
    payload = _payload(gold_reason_codes=["SINGLE_EVENT_DURATION_EXCEEDED"])
    payload["interpretations"][0]["text"] = "Excursion exceeded 30 minute limit."

    proposal, _ = service.generate_disposition_proposal(
        "S-1", object(), chat_client=_Chat(payload)
    )

    assert proposal.proposed_action == "QUARANTINE"
    assert proposal.evidence_interpretation == "Excursion exceeded 30 minute limit."


def test_unrelated_evidence_passage_fails_closed_before_persistence(monkeypatch):
    unrelated = _chunk(
        "C1",
        text="The cafeteria serves lunch daily from noon until two o'clock.",
    )
    _tools(monkeypatch, [unrelated])
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(_payload()))

    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["evidence_reference_failures"][0][
        "failure_category"
    ] == "candidate_evidence_unrelated"
    assert persistence_calls == []


def test_unrelated_interpretation_with_valid_evidence_fails_closed(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    payload = _payload()
    payload["interpretations"][0]["text"] = (
        "The delivery truck driver arrived early on Tuesday morning."
    )
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["failure_category"] == "interpretation_evidence_unsupported"
    assert persistence_calls == []


def test_conflicting_product_in_evidence_or_interpretation_fails_closed(monkeypatch):
    wrong_product_chunk = _chunk(
        "C1",
        source="docs/sop/demo_sop.md",
        text="Store UltraCold-Delta between -80°C and -60°C during transit.",
    )
    _tools(monkeypatch, [wrong_product_chunk])
    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=_Chat(_payload()))
    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["evidence_reference_failures"][0][
        "failure_category"
    ] == "conflicting_product_evidence"

    _tools(monkeypatch, [_chunk()])
    bad_interp = _payload()
    bad_interp["interpretations"][0]["text"] = (
        "UltraCold-Delta rules require storage between -80°C and -60°C."
    )
    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal("S-1", object(), chat_client=_Chat(bad_interp))
    assert exc_info.value.failure_code == "unsupported_claim"
    assert exc_info.value.diagnostics["failure_category"] == "conflicting_product_interpretation"


def test_interpretation_missing_evidence_association_fails_closed(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    payload = _payload()
    payload["interpretations"][0]["citation_ids"] = []
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "invalid_interpretation"
    assert persistence_calls == []


def test_unused_evidence_references_are_rejected_before_persistence(monkeypatch):
    first = _chunk("C1", text="Maintain the shipment within its documented storage range.")
    second = _chunk("C2", text="QA approval is required before final disposition.")
    _tools(monkeypatch, [first, second])
    payload = _payload(
        references=[_reference("C1", 0), _reference("C2", 0)],
        gold_reason_codes=[_TEST_REASON["code"]],
    )
    persistence_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *args, **kwargs: persistence_calls.append(args)
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))

    assert exc_info.value.failure_code == "unused_evidence_references"
    assert exc_info.value.diagnostics["unused_citation_ids"] == ["C2"]
    assert exc_info.value.diagnostics["unused_citation_count"] == 1
    assert persistence_calls == []


def test_only_referenced_evidence_appears_in_proposal_and_trace(monkeypatch):
    first = _chunk("C1", text="Maintain the shipment within its documented storage range.")
    second = _chunk("C2", text="QA approval is required before final disposition.")
    _tools(monkeypatch, [first, second])
    payload = _payload(references=[_reference("C1", 0)])
    captured = {}

    def capture(_session, _shipment, _actor, *, agent_proposal):
        captured["trace"] = agent_proposal.trace
        return SimpleNamespace(created=True)

    monkeypatch.setattr(service, "create_recommendation", capture)
    service.create_agent_recommendation("S-1", object(), 7, chat_client=_Chat(payload))

    trace = captured["trace"]
    assert [c["citation_id"] for c in trace["recommendation"]["citations"]] == ["C1"]
    assert [q["citation_id"] for q in trace["recommendation"]["evidence_quotes"]] == ["C1"]
    assert [
        c["citation_id"] for c in trace["recommendation"]["factual_claims"][0]["citations"]
    ] == ["C1"]


def test_second_search_query_runs_when_first_yields_no_usable_candidates(monkeypatch):
    unusable = RetrievedChunk(
        "C1", 11, "docs/sop/demo_sop.md", "demo_sop.md", "Header", 0, "Too short.", 0.9
    )
    usable = RetrievedChunk(
        "C2",
        12,
        "docs/sop/demo_sop.md",
        "demo_sop.md",
        "Handling",
        1,
        "Maintain the shipment within its documented storage range.",
        0.88,
    )
    _tools(monkeypatch, [unusable])
    responses = iter([(unusable,), (unusable, usable)])
    queries = []

    def search_sop(query, *_args, **_kwargs):
        queries.append(query)
        return _search_result(query, next(responses))

    monkeypatch.setattr(service.tools, "search_sop", search_sop)
    chat = _Chat(_payload(references=[_reference("C1", 0)]))

    proposal, trace = service.generate_disposition_proposal(
        "S-1", object(), chat_client=chat
    )

    assert len(queries) == 2
    assert queries[0] != queries[1]
    assert [item["tool"] for item in trace["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "search_sop",
        "create_disposition_draft",
    ]
    assert len(chat.context["eligible_sop_stability_evidence"]) == 1
    assert chat.context["eligible_sop_stability_evidence"][0]["chunk_id"] == usable.chunk_id
    assert chat.context["eligible_sop_stability_evidence"][0]["citation_id"] == "C1"
    assert proposal.evidence_quotes[0]["chunk_id"] == usable.chunk_id
    assert proposal.evidence_quotes[0]["quote"] == usable.chunk_text


class _ScriptedToolChat:
    """Scripted Ollama tool-calling client that inspects returned tool messages."""

    def __init__(self, turns, final_response=None):
        self._turns = list(turns)
        self._final_response = final_response
        self.tool_turn_messages = []
        self.tool_definitions_seen = []
        self.final_messages = None

    def agent_tool_turn(self, messages, tool_definitions, *, timeout_seconds=None):
        self.tool_turn_messages.append(list(messages))
        self.tool_definitions_seen.append(tool_definitions)
        if not self._turns:
            return AgentToolTurn({"role": "assistant", "content": ""}, ())
        next_step = self._turns.pop(0)
        if callable(next_step):
            next_step = next_step(messages, timeout_seconds)
        return next_step

    def agent_final_response(self, messages, _schema, *, timeout_seconds=None):
        self.final_messages = list(messages)
        return self._final_response


def _tool_turn(name, arguments, *, content=""):
    call = {"function": {"name": name, "arguments": arguments}}
    return AgentToolTurn(
        {"role": "assistant", "content": content, "tool_calls": [call]},
        (call,),
    )


def test_model_driven_tool_calling_selects_tools_in_custom_order_and_creates_pending_draft(
    monkeypatch,
):
    chunk = _chunk()
    _tools(monkeypatch, [chunk], status="FAIL")
    persisted_calls = []

    def fake_create_recommendation(session, shipment_id, actor_user_id, *, agent_proposal=None):
        persisted_calls.append((shipment_id, actor_user_id, agent_proposal))
        return SimpleNamespace(
            disposition=SimpleNamespace(
                disposition_id=42,
                shipment_id=shipment_id,
                recommended_action=agent_proposal.recommended_action,
                status="PENDING",
            ),
            created=True,
        )

    monkeypatch.setattr(service, "create_recommendation", fake_create_recommendation)
    draft_args = {
        "proposed_action": "QUARANTINE",
        **_payload(),
    }
    chat = _ScriptedToolChat(
        [
            # Model deliberately searches general SOP, inspects metrics, then SOP again,
            # then limits using shipment_id, then draft
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha excursion quarantine"}),
            _tool_turn("get_product_limits", {"shipment_id": "S-1"}),
            _tool_turn("create_disposition_draft", draft_args),
        ]
    )

    result = service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert result.created is True
    assert result.disposition.status == "PENDING"
    assert result.disposition.recommended_action == "QUARANTINE"
    assert len(persisted_calls) == 1
    assert chat.final_messages is None
    assert chat.tool_definitions_seen[0] == service.AGENT_TOOL_DEFINITIONS

    # Verify tool outputs were returned to the model in role='tool' messages
    last_turn_messages = chat.tool_turn_messages[-1]
    tool_messages = [m for m in last_turn_messages if m.get("role") == "tool"]
    assert [m["tool_name"] for m in tool_messages] == [
        "get_excursion_metrics",
        "search_sop",
        "get_product_limits",
    ]
    metrics_msg = json.loads(tool_messages[0]["content"])
    assert metrics_msg["persisted_gold_metrics"]["product_rule_status"] == "FAIL"
    search_msg = json.loads(tool_messages[1]["content"])
    assert search_msg["eligible_evidence"][0]["passage_candidates"][0] == {
        "citation_id": "C1",
        "candidate_index": 0,
        "text": chunk.chunk_text,
    }

    # Verify AC-13 trace captures run_id, tool order, inputs, outputs, validation, and draft result
    trace = persisted_calls[0][2].trace
    assert trace["run_id"].startswith("agent-run-")
    assert [item["tool"] for item in trace["tool_calls"]] == [
        "get_excursion_metrics",
        "search_sop",
        "get_product_limits",
        "create_disposition_draft",
    ]
    assert [item["sequence_number"] for item in trace["tool_calls"]] == [1, 2, 3, 4]
    assert all(item["status"] == "success" for item in trace["tool_calls"])
    assert trace["tool_calls"][2]["arguments"] == {"shipment_id": "S-1"}
    assert trace["tool_calls"][2]["resolved_arguments"] == {"product_id": 1}
    assert trace["tool_calls"][0]["output"]["product_rule_status"] == "FAIL"
    assert trace["tool_calls"][1]["output"]["usable_candidate_count"] == 1
    assert trace["tool_calls"][3]["output"]["proposed_action"] == "QUARANTINE"
    assert trace["validation"]["evidence_selection_mode"] == "candidate_index"
    assert trace["draft_creation"]["status"] == "PENDING"
    assert trace["draft_creation"]["persisted"] is True


@pytest.mark.parametrize("bad_action", ["RELEASE", "REJECT", "APPROVE", ""])
def test_create_disposition_draft_rejects_invalid_or_non_gold_action(monkeypatch, bad_action):
    _tools(monkeypatch, [_chunk()], status="FAIL")
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha handling"}),
            _tool_turn("create_disposition_draft", {"proposed_action": bad_action, **_payload()}),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "invalid_action"
    assert persisted_calls == []


def test_create_disposition_draft_rejects_fabricated_evidence_before_persistence(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    bad_payload = _payload(references=[_reference("C99", 0)])
    bad_payload["interpretations"][0]["citation_ids"] = ["C99"]
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha storage"}),
            _tool_turn("create_disposition_draft", {"proposed_action": "RELEASE", **bad_payload}),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "invalid_citation"
    assert persisted_calls == []


def test_unknown_tool_name_is_rejected_without_persistence(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat([_tool_turn("execute_sql", {"sql": "DELETE FROM dispositions"})])

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "unknown_tool"
    assert persisted_calls == []


@pytest.mark.parametrize(
    ("tool_name", "arguments", "expected_code"),
    [
        ("get_excursion_metrics", {"shipment_id": "OTHER"}, "shipment_identity_mismatch"),
        ("get_excursion_metrics", {"shipment_id": 123}, "invalid_tool_arguments"),
        ("get_product_limits", {"product_id": True}, "invalid_tool_arguments"),
        ("get_product_limits", {"product_id": 0}, "invalid_tool_arguments"),
        ("search_sop", {"query": ""}, "invalid_tool_arguments"),
        ("search_sop", {"query": "   "}, "invalid_tool_arguments"),
        ("search_sop", {"query": "x", "extra": 1}, "invalid_tool_arguments"),
        ("create_disposition_draft", {"proposed_action": "RELEASE"}, "invalid_tool_arguments"),
    ],
)
def test_invalid_tool_arguments_are_rejected_without_persistence(
    monkeypatch, tool_name, arguments, expected_code
):
    _tools(monkeypatch, [_chunk()])
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat([_tool_turn(tool_name, arguments)])

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == expected_code
    assert persisted_calls == []


def test_repeated_identical_tool_call_is_detected_and_rejected(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("search_sop", {"query": "VaxGuard storage limits"}),
            _tool_turn("search_sop", {"query": "  vaxguard   storage limits  "}),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "repeated_tool_call"
    assert exc_info.value.diagnostics["tool_name"] == "search_sop"
    assert exc_info.value.diagnostics["arguments_match_previous"] is True
    assert persisted_calls == []


def test_distinct_legitimate_search_queries_are_allowed(monkeypatch):
    first = _chunk("C1", text="Maintain the shipment within its documented storage range.")
    second = _chunk("C2", text="QA approval is required before final disposition.")
    _tools(monkeypatch, [first])
    responses = iter([(first,), (second,)])
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda query, *_args, **_kwargs: _search_result(query, next(responses)),
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha storage range"}),
            _tool_turn("search_sop", {"query": "QA approval disposition procedure"}),
            _tool_turn(
                "create_disposition_draft",
                {
                    "proposed_action": "RELEASE",
                    **_payload(references=[_reference("C1", 0), _reference("C2", 0)]),
                },
            ),
        ]
    )

    proposal, trace = service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert [item["tool"] for item in trace["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "search_sop",
        "create_disposition_draft",
    ]
    assert len(proposal.citations) == 2


def test_max_tool_steps_limit_is_enforced(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "query one"}),
            _tool_turn("search_sop", {"query": "query two"}),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal(
            "S-1", object(), chat_client=chat, max_tool_steps=3
        )

    assert exc_info.value.failure_code == "max_tool_steps_exceeded"


def test_overall_workflow_timeout_is_enforced(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    ticks = iter([10.0, 10.1, 10.2, 16.0])
    monkeypatch.setattr(service.time, "monotonic", lambda: next(ticks))
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
        ]
    )

    with pytest.raises(service.AnswerGenerationError) as exc_info:
        service.generate_disposition_proposal(
            "S-1", object(), chat_client=chat, max_workflow_seconds=5.0
        )

    assert exc_info.value.failure_code == "agent_workflow_timeout"


def test_tool_exception_and_ollama_transport_error_fail_closed_without_draft(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("sensitive vector store error")),
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha handling"}),
        ]
    )

    with pytest.raises(service.AnswerGenerationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "agent_tool_execution_failed"
    assert exc_info.value.diagnostics["tool_name"] == "search_sop"
    assert "sensitive vector store error" not in str(exc_info.value)
    assert persisted_calls == []

    class _FailingChat:
        def agent_tool_turn(self, _messages, _tools, *, timeout_seconds=None):
            raise service.AnswerGenerationError(
                "Connection error",
                failure_code="ollama_tool_selection_connection_error",
            )

    with pytest.raises(service.AnswerGenerationError) as transport_exc:
        service.create_agent_recommendation(
            "S-1", object(), 7, chat_client=_FailingChat()
        )
    assert transport_exc.value.failure_code == "ollama_tool_selection_connection_error"
    assert persisted_calls == []


def test_insufficient_evidence_or_plain_text_completion_prevents_draft_creation(monkeypatch):
    _tools(monkeypatch, [_chunk()])
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )

    # Model attempts to create draft before calling search_sop / get_product_limits
    premature_draft_chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn(
                "create_disposition_draft",
                {"proposed_action": "RELEASE", **_payload()},
            ),
        ]
    )
    with pytest.raises(service.InsufficientEvidenceError) as exc_info:
        service.create_agent_recommendation(
            "S-1", object(), 7, chat_client=premature_draft_chat
        )
    assert exc_info.value.failure_code == "missing_required_evidence"
    assert exc_info.value.diagnostics["trigger"] == "premature_draft_tool_call"
    assert exc_info.value.diagnostics["empty_tool_calls"] is False
    assert exc_info.value.diagnostics["tool_calls_completed"] == 1
    assert [item["tool"] for item in exc_info.value.diagnostics["tool_calls"]] == [
        "get_excursion_metrics",
        "create_disposition_draft",
    ]
    assert exc_info.value.diagnostics["tool_calls"][1]["status"] == "rejected"
    assert persisted_calls == []

    # Model returns plain text without tool calls before gathering evidence
    plain_text = "RELEASE shipment now."
    plain_text_chat = _ScriptedToolChat(
        [
            AgentToolTurn(
                {"role": "assistant", "content": plain_text},
                (),
                done_reason="stop",
            )
        ]
    )
    with pytest.raises(service.InsufficientEvidenceError) as text_exc:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=plain_text_chat)
    assert text_exc.value.failure_code == "missing_required_evidence"
    assert text_exc.value.diagnostics["trigger"] == "empty_tool_calls"
    assert text_exc.value.diagnostics["empty_tool_calls"] is True
    assert text_exc.value.diagnostics["turn_index"] == 0
    assert text_exc.value.diagnostics["done_reason"] == "stop"
    assert text_exc.value.diagnostics["assistant_content_length"] == len(plain_text)
    assert plain_text not in json.dumps(text_exc.value.diagnostics)
    assert text_exc.value.diagnostics["tool_calls_completed"] == 0
    assert text_exc.value.diagnostics["tool_calls"] == []
    assert persisted_calls == []

    # Turn 0 prompt calls get_excursion_metrics first and instructs tool continuation
    turn0_user = plain_text_chat.tool_turn_messages[0][1]["content"]
    assert "Start with the first step now: call get_excursion_metrics" in turn0_user
    assert (
        "Do not reply with plain text after a tool result; proceed sequentially through "
        "get_product_limits, search_sop, and create_disposition_draft."
    ) in turn0_user


def test_create_disposition_draft_preserves_pending_draft_reuse(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    existing_draft = SimpleNamespace(
        disposition_id=77,
        shipment_id="S-1",
        recommended_action="RELEASE",
        status="PENDING",
    )
    monkeypatch.setattr(
        service,
        "create_recommendation",
        lambda *_a, **_k: SimpleNamespace(disposition=existing_draft, created=False),
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha handling"}),
            _tool_turn(
                "create_disposition_draft",
                {"proposed_action": "RELEASE", **_payload()},
            ),
        ]
    )

    result = service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert result.created is False
    assert result.disposition.disposition_id == 77
    assert result.disposition.status == "PENDING"


def test_plain_text_after_evidence_collection_never_creates_draft(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha handling"}),
            AgentToolTurn(
                {
                    "role": "assistant",
                    "content": "Everything looks good. Final recommendation: RELEASE.",
                },
                (),
            ),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "missing_draft_tool_call"
    assert persisted_calls == []
    assert chat.final_messages is None


def test_model_must_explicitly_call_create_disposition_draft_to_persist(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    # Without create_disposition_draft, even a valid structured final_response is never used
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha handling"}),
            AgentToolTurn({"role": "assistant", "content": ""}, ()),
        ],
        final_response=_payload(),
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "missing_draft_tool_call"
    assert chat.final_messages is None
    assert persisted_calls == []


def test_successful_persisted_audit_trace_includes_disposition_id_and_created(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="FAIL")

    class _Nested:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _FakeSession:
        def __init__(self):
            self.added = []
            self.committed = False
            self.shipment = SimpleNamespace(shipment_id="S-1")
            self.summary = SimpleNamespace(
                summary_id=19,
                shipment_id="S-1",
                product_rule_status="FAIL",
            )
            self._scalars = iter([self.shipment, self.summary, None])

        def begin_nested(self):
            return _Nested()

        def scalar(self, _stmt):
            return next(self._scalars)

        def add(self, obj):
            self.added.append(obj)

        def flush(self):
            for obj in self.added:
                if isinstance(obj, Disposition) and getattr(obj, "disposition_id", None) is None:
                    obj.disposition_id = 314

        def commit(self):
            self.committed = True

    fake_session = _FakeSession()
    monkeypatch.setattr(service, "create_recommendation", disposition_service.create_recommendation)
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha handling"}),
            _tool_turn(
                "create_disposition_draft",
                {"proposed_action": "QUARANTINE", **_payload()},
            ),
        ]
    )

    result = service.create_agent_recommendation("S-1", fake_session, 7, chat_client=chat)

    assert fake_session.committed is True
    assert result.created is True
    assert result.disposition.disposition_id == 314
    audit_rows = [obj for obj in fake_session.added if isinstance(obj, AuditLog)]
    assert len(audit_rows) == 1
    draft_info = audit_rows[0].details["agent_trace"]["draft_creation"]
    assert draft_info == {
        "validated": True,
        "persisted": True,
        "status": "PENDING",
        "disposition_id": 314,
        "created": True,
    }


def test_failure_after_successful_tool_calls_retains_trace_and_audits_safely(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    audit_records = []

    class _Nested:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _FakeSession(service.Session):
        def __init__(self):
            self.added = []
            self.committed = False

        def begin_nested(self):
            return _Nested()

        def add(self, obj):
            self.added.append(obj)
            audit_records.append(obj)

        def flush(self):
            pass

        def commit(self):
            self.committed = True

    fake_session = _FakeSession()
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha handling"}),
            _tool_turn("create_disposition_draft", {"proposed_action": "REJECT", **_payload()}),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", fake_session, 7, chat_client=chat)

    diagnostics = exc_info.value.diagnostics
    assert diagnostics["run_id"].startswith("agent-run-")
    assert diagnostics["failure_code"] == "invalid_action"
    assert diagnostics["tool_calls_completed"] == 3
    assert [item["tool"] for item in diagnostics["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "create_disposition_draft",
    ]
    assert [item["status"] for item in diagnostics["tool_calls"]] == [
        "success",
        "success",
        "success",
        "error",
    ]
    assert len(audit_records) == 1
    assert audit_records[0].action == "AGENT_DISPOSITION_RUN_FAILED"
    assert audit_records[0].entity_type == "shipment"
    assert audit_records[0].entity_id == "S-1"
    assert audit_records[0].details["failure_code"] == "invalid_action"
    assert len(audit_records[0].details["agent_trace"]["tool_calls"]) == 4


def test_multiple_tool_calls_in_single_ollama_response_are_executed_and_returned(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    batch_calls = (
        {"function": {"name": "get_excursion_metrics", "arguments": {"shipment_id": "S-1"}}},
        {"function": {"name": "get_product_limits", "arguments": {"shipment_id": "S-1"}}},
    )
    chat = _ScriptedToolChat(
        [
            AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": list(batch_calls)},
                batch_calls,
            ),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha handling"}),
            _tool_turn(
                "create_disposition_draft",
                {"proposed_action": "RELEASE", **_payload()},
            ),
        ]
    )

    proposal, trace = service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert proposal.proposed_action == "RELEASE"
    assert [item["tool"] for item in trace["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
        "search_sop",
        "create_disposition_draft",
    ]
    assert trace["tool_calls"][1]["arguments"] == {"shipment_id": "S-1"}
    assert trace["tool_calls"][1]["resolved_arguments"] == {"product_id": 1}
    # Second model turn received both role='tool' responses in execution order
    second_turn_tools = [
        m["tool_name"]
        for m in chat.tool_turn_messages[1]
        if m.get("role") == "tool"
    ]
    assert second_turn_tools == ["get_excursion_metrics", "get_product_limits"]


def test_step_limit_enforced_across_multiple_calls_in_single_response(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    executed = []
    original_search = service.tools.search_sop
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda q, *a, **k: executed.append(q) or original_search(q, *a, **k),
    )
    batch_calls = (
        {"function": {"name": "get_excursion_metrics", "arguments": {"shipment_id": "S-1"}}},
        {"function": {"name": "get_product_limits", "arguments": {"product_id": 1}}},
        {"function": {"name": "search_sop", "arguments": {"query": "VaxGuard-Alpha"}}},
    )
    chat = _ScriptedToolChat(
        [
            AgentToolTurn(
                {"role": "assistant", "content": "", "tool_calls": list(batch_calls)},
                batch_calls,
            )
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.generate_disposition_proposal(
            "S-1", object(), chat_client=chat, max_tool_steps=2
        )

    assert exc_info.value.failure_code == "max_tool_steps_exceeded"
    assert executed == []
    assert [item["tool"] for item in exc_info.value.diagnostics["tool_calls"]] == [
        "get_excursion_metrics",
        "get_product_limits",
    ]


def test_search_sop_before_metrics_followed_by_product_aware_search(monkeypatch):
    sop_chunk = _chunk("C1", "docs/sop/demo_sop.md", "QA approval is required before release.")
    product_chunk = _chunk(
        "C2",
        "docs/stability/VaxGuard-Alpha.md",
        "Store VaxGuard-Alpha between 2°C and 8°C during transit.",
    )
    _tools(monkeypatch, [sop_chunk, product_chunk], status="PASS")
    recorded_product_names = []

    def fake_search_sop(query, _session, *, settings=None, product_name=None):
        recorded_product_names.append(product_name)
        if product_name is None:
            return _search_result(query, (sop_chunk,))
        return _search_result(query, (product_chunk,))

    monkeypatch.setattr(service.tools, "search_sop", fake_search_sop)
    chat = _ScriptedToolChat(
        [
            _tool_turn("search_sop", {"query": "QA approval procedure"}),
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha storage limits"}),
            _tool_turn(
                "create_disposition_draft",
                {
                    "proposed_action": "RELEASE",
                    **_payload(references=[_reference("C1", 0), _reference("C2", 0)]),
                },
            ),
        ]
    )

    proposal, _trace = service.generate_disposition_proposal("S-1", object(), chat_client=chat)

    assert recorded_product_names == [None, "VaxGuard-Alpha"]
    assert [c["source_path"] for c in proposal.citations] == [
        "docs/sop/demo_sop.md",
        "docs/stability/VaxGuard-Alpha.md",
    ]


def test_mismatched_product_id_in_get_product_limits_arguments_fails_closed(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    # Case 1: get_excursion_metrics ran first, then model passes wrong product_id=2
    chat_after_metrics = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"product_id": 2}),
        ]
    )
    with pytest.raises(service.AgentResponseValidationError) as exc_after:
        service.create_agent_recommendation(
            "S-1", object(), 7, chat_client=chat_after_metrics
        )
    assert exc_after.value.failure_code == "product_limits_identity_mismatch"
    assert persisted_calls == []

    # Case 2: model calls get_product_limits before metrics are retrieved -> rejected
    limits_calls = []
    monkeypatch.setattr(
        service.tools, "get_product_limits", lambda pid: limits_calls.append(pid)
    )
    for bad_before_args in ({"shipment_id": "S-1"}, {"product_id": 1}):
        chat_before_metrics = _ScriptedToolChat(
            [_tool_turn("get_product_limits", bad_before_args)]
        )
        with pytest.raises(service.AgentResponseValidationError) as exc_before:
            service.create_agent_recommendation(
                "S-1", object(), 7, chat_client=chat_before_metrics
            )
        assert exc_before.value.failure_code == "missing_excursion_metrics"
    assert limits_calls == []
    assert persisted_calls == []


def test_agent_uses_exact_integer_product_id_from_metrics_handoff(monkeypatch):
    product_4 = service.tools.get_product_limits(4)
    assert product_4.product_id == 4
    metrics = service.tools.ExcursionMetrics(
        shipment_id="SHP-00001",
        product_id=4,
        product_name=product_4.product_name,
        product_rule_status="PASS",
        total_readings=2939,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0"),
        peak_temperature_c=Decimal("-61.3500"),
        mkt_celsius=Decimal("-69.1179"),
        mkt_scope="COMPLETE_SHIPMENT",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(_TEST_REASON,),
        evaluation_reasons_available=True,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limits_calls = []

    def fake_limits(pid):
        limits_calls.append(pid)
        assert type(pid) is int
        assert pid == 4
        return product_4

    monkeypatch.setattr(service.tools, "get_product_limits", fake_limits)
    chunk = _chunk(
        source=f"docs/stability/{product_4.product_name}.md",
        text=f"{product_4.product_name} remained within its documented cumulative excursion limit.",
    )
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda query, *_args, **_kwargs: _search_result(query, [chunk]),
    )
    persisted_calls = []
    monkeypatch.setattr(
        service,
        "create_recommendation",
        lambda session, shipment_id, actor_user_id, *, agent_proposal=None: (
            persisted_calls.append((shipment_id, actor_user_id, agent_proposal))
            or SimpleNamespace(
                disposition=SimpleNamespace(
                    disposition_id=88,
                    shipment_id=shipment_id,
                    recommended_action=agent_proposal.recommended_action,
                    status="PENDING",
                ),
                created=True,
            )
        ),
    )

    observed_handoff = {}

    def select_limits_from_handoff(messages, _timeout):
        tool_msg = next(
            m
            for m in messages
            if m.get("role") == "tool" and m.get("tool_name") == "get_excursion_metrics"
        )
        payload = json.loads(tool_msg["content"])
        observed_handoff["payload"] = payload
        pid = payload["shipment_identity"]["product_id"]
        return _tool_turn("get_product_limits", {"product_id": pid})

    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "SHP-00001"}),
            select_limits_from_handoff,
            _tool_turn("search_sop", {"query": f"{product_4.product_name} cumulative excursion"}),
            _tool_turn("create_disposition_draft", {"proposed_action": "RELEASE", **_payload()}),
        ]
    )

    result = service.create_agent_recommendation(
        "SHP-00001", object(), 7, chat_client=chat
    )

    assert result.created is True
    assert result.disposition.recommended_action == "RELEASE"
    assert limits_calls == [4]
    assert len(persisted_calls) == 1

    limits_tool = next(
        t for t in chat.tool_definitions_seen[0] if t["function"]["name"] == "get_product_limits"
    )
    assert set(limits_tool["function"]["parameters"]["properties"]) == {"shipment_id"}
    assert limits_tool["function"]["parameters"]["required"] == ["shipment_id"]
    system_prompt = chat.tool_turn_messages[0][0]["content"]
    assert "get_excursion_metrics" in system_prompt
    assert '"4"' not in system_prompt

    trace = persisted_calls[0][2].trace
    assert trace["tool_calls"][1]["arguments"] == {"product_id": 4}
    assert trace["tool_calls"][1]["resolved_arguments"] == {"product_id": 4}

    handoff = observed_handoff["payload"]
    assert handoff["shipment_identity"] == {
        "shipment_id": "SHP-00001",
        "product_id": 4,
        "product_name": product_4.product_name,
    }
    assert type(handoff["shipment_identity"]["product_id"]) is int
    assert handoff["persisted_gold_metrics"]["product_id"] == 4
    assert type(handoff["persisted_gold_metrics"]["product_id"]) is int


def test_agent_resolves_authoritative_product_id_when_model_requests_limits_by_shipment(
    monkeypatch,
):
    product_4 = service.tools.get_product_limits(4)
    metrics = service.tools.ExcursionMetrics(
        shipment_id="SHP-00001",
        product_id=4,
        product_name=product_4.product_name,
        product_rule_status="PASS",
        total_readings=2939,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0"),
        peak_temperature_c=Decimal("-61.3500"),
        mkt_celsius=Decimal("-69.1179"),
        mkt_scope="COMPLETE_SHIPMENT",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(_TEST_REASON,),
        evaluation_reasons_available=True,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limits_calls = []

    def fake_limits(pid):
        limits_calls.append(pid)
        assert type(pid) is int
        return product_4

    monkeypatch.setattr(service.tools, "get_product_limits", fake_limits)
    chunk = _chunk(
        source=f"docs/stability/{product_4.product_name}.md",
        text=f"{product_4.product_name} remained within its documented cumulative excursion limit.",
    )
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda query, *_args, **_kwargs: _search_result(query, [chunk]),
    )
    persisted_calls = []
    monkeypatch.setattr(
        service,
        "create_recommendation",
        lambda session, shipment_id, actor_user_id, *, agent_proposal=None: (
            persisted_calls.append((shipment_id, actor_user_id, agent_proposal))
            or SimpleNamespace(
                disposition=SimpleNamespace(
                    disposition_id=92,
                    shipment_id=shipment_id,
                    recommended_action=agent_proposal.recommended_action,
                    status="PENDING",
                ),
                created=True,
            )
        ),
    )

    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "SHP-00001"}),
            _tool_turn("get_product_limits", {"shipment_id": "SHP-00001"}),
            _tool_turn("search_sop", {"query": f"{product_4.product_name} cumulative limit"}),
            _tool_turn("create_disposition_draft", {"proposed_action": "RELEASE", **_payload()}),
        ]
    )

    result = service.create_agent_recommendation("SHP-00001", object(), 7, chat_client=chat)

    assert result.created is True
    assert result.disposition.status == "PENDING"
    assert result.disposition.recommended_action == "RELEASE"
    assert limits_calls == [4]
    assert len(persisted_calls) == 1
    limits_trace = persisted_calls[0][2].trace["tool_calls"][1]
    assert limits_trace["tool"] == "get_product_limits"
    assert limits_trace["arguments"] == {"shipment_id": "SHP-00001"}
    assert limits_trace["resolved_arguments"] == {"product_id": 4}
    assert limits_trace["output"]["product_id"] == 4


def test_get_product_limits_mismatched_shipment_id_is_rejected(monkeypatch):
    product_4 = service.tools.get_product_limits(4)
    metrics = service.tools.ExcursionMetrics(
        shipment_id="SHP-00001",
        product_id=4,
        product_name=product_4.product_name,
        product_rule_status="PASS",
        total_readings=2939,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0"),
        peak_temperature_c=None,
        mkt_celsius=None,
        mkt_scope="COMPLETE_SHIPMENT",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(_TEST_REASON,),
        evaluation_reasons_available=True,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limits_calls = []
    monkeypatch.setattr(
        service.tools, "get_product_limits", lambda pid: limits_calls.append(pid)
    )
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "SHP-00001"}),
            _tool_turn("get_product_limits", {"shipment_id": "SHP-00002"}),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("SHP-00001", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "shipment_identity_mismatch"
    assert limits_calls == []
    assert persisted_calls == []


def test_native_ollama_tool_conversation_preserves_integer_product_id_end_to_end(
    monkeypatch, tmp_path
):
    from coldchain_sentinel.rag.answering import OllamaChatClient
    from coldchain_sentinel.rag.config import IngestionSettings

    product_4 = service.tools.get_product_limits(4)
    metrics = service.tools.ExcursionMetrics(
        shipment_id="SHP-00001",
        product_id=4,
        product_name=product_4.product_name,
        product_rule_status="PASS",
        total_readings=2939,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0"),
        peak_temperature_c=Decimal("-61.3500"),
        mkt_celsius=Decimal("-69.1179"),
        mkt_scope="COMPLETE_SHIPMENT",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(_TEST_REASON,),
        evaluation_reasons_available=True,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limits_calls = []

    def fake_limits(pid):
        limits_calls.append(pid)
        return product_4 if pid == 4 else None

    monkeypatch.setattr(service.tools, "get_product_limits", fake_limits)
    chunk = _chunk(
        source=f"docs/stability/{product_4.product_name}.md",
        text=f"{product_4.product_name} remained within its documented cumulative excursion limit.",
    )
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda query, *_args, **_kwargs: _search_result(query, [chunk]),
    )
    persisted_calls = []
    monkeypatch.setattr(
        service,
        "create_recommendation",
        lambda session, shipment_id, actor_user_id, *, agent_proposal=None: (
            persisted_calls.append((shipment_id, actor_user_id, agent_proposal))
            or SimpleNamespace(
                disposition=SimpleNamespace(
                    disposition_id=91,
                    shipment_id=shipment_id,
                    recommended_action=agent_proposal.recommended_action,
                    status="PENDING",
                ),
                created=True,
            )
        ),
    )

    class _HttpResponse:
        def __init__(self, body: dict):
            self._raw = json.dumps(body).encode("utf-8")

        def read(self):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    sent_requests = []
    turn_responses = iter(
        [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "get_excursion_metrics",
                                "arguments": {"shipment_id": "SHP-00001"},
                            }
                        }
                    ],
                }
            },
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "get_product_limits",
                                "arguments": {"shipment_id": "SHP-00001"},
                            }
                        }
                    ],
                }
            },
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "search_sop",
                                "arguments": {"query": f"{product_4.product_name} cumulative limit"},
                            }
                        }
                    ],
                }
            },
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "create_disposition_draft",
                                "arguments": {"proposed_action": "RELEASE", **_payload()},
                            }
                        }
                    ],
                }
            },
        ]
    )

    def fake_opener(request, *, timeout):
        del timeout
        sent_requests.append(json.loads(request.data.decode("utf-8")))
        return _HttpResponse(next(turn_responses))

    settings = IngestionSettings(
        project_root=tmp_path,
        ollama_base_url="http://localhost:11434",
        embedding_model="nomic-embed-text",
        ollama_timeout_seconds=30.0,
        embedding_batch_size=8,
        chunk_size_chars=1200,
        chunk_overlap_chars=200,
        chat_model="llama3.2:3b",
    )
    client = OllamaChatClient(settings, opener=fake_opener)
    result = service.create_agent_recommendation(
        "SHP-00001", object(), 7, settings=settings, chat_client=client
    )

    assert result.created is True
    assert result.disposition.disposition_id == 91
    assert limits_calls == [4]
    assert len(sent_requests) == 4
    turn2_messages = sent_requests[1]["messages"]
    assert [m["role"] for m in turn2_messages] == ["system", "user", "assistant", "tool"]
    assert turn2_messages[2]["tool_calls"][0]["function"]["name"] == "get_excursion_metrics"
    assert turn2_messages[3]["tool_name"] == "get_excursion_metrics"
    turn2_tool_payload = json.loads(turn2_messages[3]["content"])
    assert turn2_tool_payload["shipment_identity"]["product_id"] == 4
    assert type(turn2_tool_payload["shipment_identity"]["product_id"]) is int
    turn3_messages = sent_requests[2]["messages"]
    assert turn3_messages[4]["tool_calls"][0]["function"]["arguments"] == {
        "shipment_id": "SHP-00001"
    }
    assert turn3_messages[5]["role"] == "tool"
    assert turn3_messages[5]["tool_name"] == "get_product_limits"
    limits_trace = persisted_calls[0][2].trace["tool_calls"][1]
    assert limits_trace["arguments"] == {"shipment_id": "SHP-00001"}
    assert limits_trace["resolved_arguments"] == {"product_id": 4}


@pytest.mark.parametrize("bad_product_id", ["1", "4"])
def test_string_product_id_after_metrics_is_rejected_without_coercion(
    monkeypatch, bad_product_id
):
    product_4 = service.tools.get_product_limits(4)
    metrics = service.tools.ExcursionMetrics(
        shipment_id="SHP-00001",
        product_id=4,
        product_name=product_4.product_name,
        product_rule_status="PASS",
        total_readings=2939,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0"),
        peak_temperature_c=None,
        mkt_celsius=None,
        mkt_scope="COMPLETE_SHIPMENT",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(_TEST_REASON,),
        evaluation_reasons_available=True,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limits_calls = []
    monkeypatch.setattr(
        service.tools, "get_product_limits", lambda pid: limits_calls.append(pid)
    )
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "SHP-00001"}),
            _tool_turn("get_product_limits", {"product_id": bad_product_id}),
        ]
    )

    monkeypatch.setattr(service, "record_failed_agent_run", lambda *_a, **_k: None)
    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("SHP-00001", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "invalid_tool_arguments"
    assert exc_info.value.diagnostics["product_id_type"] == "str"
    assert exc_info.value.diagnostics["tool_calls"][1]["status"] == "rejected"
    assert exc_info.value.diagnostics["tool_calls"][1]["arguments"] == {
        "product_id": bad_product_id
    }
    assert "resolved_arguments" not in exc_info.value.diagnostics["tool_calls"][1]
    assert limits_calls == []
    assert persisted_calls == []


def test_inconsistent_integer_product_id_after_metrics_is_rejected(monkeypatch):
    product_4 = service.tools.get_product_limits(4)
    metrics = service.tools.ExcursionMetrics(
        shipment_id="SHP-00001",
        product_id=4,
        product_name=product_4.product_name,
        product_rule_status="PASS",
        total_readings=2939,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0"),
        peak_temperature_c=None,
        mkt_celsius=None,
        mkt_scope="COMPLETE_SHIPMENT",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(_TEST_REASON,),
        evaluation_reasons_available=True,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    limits_calls = []
    monkeypatch.setattr(
        service.tools, "get_product_limits", lambda pid: limits_calls.append(pid)
    )
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "SHP-00001"}),
            _tool_turn("get_product_limits", {"product_id": 1}),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("SHP-00001", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "product_limits_identity_mismatch"
    assert exc_info.value.diagnostics["product_id_matches_shipment"] is False
    assert persisted_calls == []


def test_empty_search_sop_query_after_metrics_and_limits_is_rejected_without_fallback(
    monkeypatch,
):
    _tools(monkeypatch, [_chunk()], status="PASS")
    search_calls = []
    monkeypatch.setattr(
        service.tools, "search_sop", lambda q, *_a, **_k: search_calls.append(q)
    )
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"shipment_id": "S-1"}),
            _tool_turn("search_sop", {"query": ""}),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "invalid_tool_arguments"
    assert exc_info.value.diagnostics["tool_name"] == "search_sop"
    assert search_calls == []
    assert persisted_calls == []

    search_tool = next(
        t for t in chat.tool_definitions_seen[0] if t["function"]["name"] == "search_sop"
    )
    query_prop = search_tool["function"]["parameters"]["properties"]["query"]
    assert query_prop["minLength"] == 1
    assert "product_name" in query_prop["description"]
    system_prompt = chat.tool_turn_messages[0][0]["content"]
    assert "product_name" in system_prompt
    assert "product_rule_status" in system_prompt


def test_create_disposition_draft_contract_and_strict_type_gold_rejection(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )

    draft_tool = next(
        t
        for t in service.AGENT_TOOL_DEFINITIONS
        if t["function"]["name"] == "create_disposition_draft"
    )
    props = draft_tool["function"]["parameters"]["properties"]
    assert props["abstain"]["type"] == "boolean"
    assert props["interpretations"]["type"] == "array"
    assert props["interpretations"]["minItems"] == 1
    assert props["evidence_references"]["type"] == "array"
    assert props["evidence_references"]["minItems"] == 1

    # Stringified boolean / serialized array / non-Gold QUARANTINE must fail strictly without coercion
    bad_chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"shipment_id": "S-1"}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha cumulative within limit"}),
            _tool_turn(
                "create_disposition_draft",
                {
                    "proposed_action": "QUARANTINE",
                    "abstain": "false",
                    "interpretations": "none",
                    "evidence_references": "[]",
                },
            ),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=bad_chat)

    assert exc_info.value.failure_code == "invalid_abstain"
    assert persisted_calls == []
    search_msg = next(
        json.loads(m["content"])
        for m in bad_chat.tool_turn_messages[-1]
        if m.get("role") == "tool" and m.get("tool_name") == "search_sop"
    )
    assert search_msg["required_gold_context"] == {
        "shipment_id": "S-1",
        "product_name": "VaxGuard-Alpha",
        "gold_status": "PASS",
        "required_proposed_action": "RELEASE",
        "required_reason_codes": ["CUMULATIVE_WITHIN_LIMIT"],
        "available_citation_ids": ["C1"],
    }

    # Null/non-list interpretations or serialized evidence_references strings fail strictly
    for bad_args, expected_code in (
        (
            {
                "proposed_action": "RELEASE",
                "abstain": False,
                "interpretations": None,
                "evidence_references": [{"citation_id": "C1", "candidate_index": 0}],
            },
            "invalid_interpretations",
        ),
        (
            {
                "proposed_action": "RELEASE",
                "abstain": False,
                "interpretations": [
                    {
                        "gold_reason_code": "CUMULATIVE_WITHIN_LIMIT",
                        "text": "The cited guidance provides context for the persisted shipment finding.",
                        "citation_ids": ["C1"],
                    }
                ],
                "evidence_references": '[{"citation_id": "C1", "candidate_index": 0}]',
            },
            "invalid_evidence_references",
        ),
        (
            {
                "proposed_action": "RELEASE",
                "abstain": False,
                "interpretations": [
                    {
                        "gold_reason_code": "CUMULATIVE_WITHIN_LIMIT",
                        "text": "The cited guidance provides context for the persisted shipment finding.",
                        "citation_ids": ["citation_id"],
                    }
                ],
                "evidence_references": [{"citation_id": "citation_id", "candidate_index": 0}],
            },
            "invalid_citation",
        ),
    ):
        malformed_chat = _ScriptedToolChat(
            [
                _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
                _tool_turn("get_product_limits", {"shipment_id": "S-1"}),
                _tool_turn("search_sop", {"query": "VaxGuard-Alpha cumulative within limit"}),
                _tool_turn("create_disposition_draft", bad_args),
            ]
        )
        with pytest.raises(service.AgentResponseValidationError) as malformed_exc:
            service.create_agent_recommendation(
                "S-1", object(), 7, chat_client=malformed_chat
            )
        assert malformed_exc.value.failure_code == expected_code
        assert persisted_calls == []

    # Overriding PASS -> QUARANTINE even with valid types/evidence must fail with invalid_action
    wrong_action_chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"shipment_id": "S-1"}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha cumulative within limit"}),
            _tool_turn(
                "create_disposition_draft",
                {"proposed_action": "QUARANTINE", **_payload()},
            ),
        ]
    )
    with pytest.raises(service.AgentResponseValidationError) as action_exc:
        service.create_agent_recommendation(
            "S-1", object(), 7, chat_client=wrong_action_chat
        )
    assert action_exc.value.failure_code == "invalid_action"
    assert persisted_calls == []


def test_tool_outputs_compact_quality_metadata_and_avoid_duplicate_chunk_text(monkeypatch):
    product_4 = service.tools.get_product_limits(4)
    verbose_checks = tuple(
        {
            "check_id": idx,
            "scope": "GLOBAL" if idx > 2 else "SHIPMENT",
            "check_name": (
                "reading_gap_detection"
                if idx == 1
                else (
                    "upload_readings_validation"
                    if idx == 2
                    else f"global_check_{idx}"
                )
            ),
            "check_status": "FAIL" if idx == 2 else "PASS",
            "failed_records_count": 3 if idx == 2 else 0,
            "checked_at": "2026-12-25T15:18:36+00:00",
            "dataset_fingerprint": "a" * 64,
            "records_seen": 2939,
            "gap_count": 0 if idx == 1 else None,
            "warning_count": None,
            "failed_record_example_count": None,
            "examples_truncated": False,
            "has_resolution_record": False,
        }
        for idx in range(1, 11)
    )
    metrics = service.tools.ExcursionMetrics(
        shipment_id="SHP-00001",
        product_id=4,
        product_name=product_4.product_name,
        product_rule_status="PASS",
        total_readings=2939,
        excursion_count=0,
        total_time_out_of_range_minutes=Decimal("0.00"),
        peak_temperature_c=Decimal("-61.3500"),
        mkt_celsius=Decimal("-69.1179"),
        mkt_scope="COMPLETE_SHIPMENT",
        mkt_scope_available=True,
        processed_at=None,
        excursions=(),
        evaluation_reasons=(_TEST_REASON,),
        evaluation_reasons_available=True,
        data_quality_checks=verbose_checks,
        global_quality_evidence_available=True,
    )
    monkeypatch.setattr(service.tools, "get_excursion_metrics", lambda *_: metrics)
    monkeypatch.setattr(service.tools, "get_product_limits", lambda *_pid: product_4)
    chunk = _chunk(
        "C1",
        source=f"docs/stability/{product_4.product_name}.md",
        text="UltraCold-Delta remained within its documented cumulative excursion limit.",
    )
    monkeypatch.setattr(
        service.tools,
        "search_sop",
        lambda query, *_args, **_kwargs: _search_result(query, [chunk]),
    )
    persisted_calls = []
    monkeypatch.setattr(
        service,
        "create_recommendation",
        lambda session, shipment_id, actor_user_id, *, agent_proposal=None: (
            persisted_calls.append((shipment_id, actor_user_id, agent_proposal))
            or SimpleNamespace(
                disposition=SimpleNamespace(
                    disposition_id=95,
                    shipment_id=shipment_id,
                    recommended_action=agent_proposal.recommended_action,
                    status="PENDING",
                ),
                created=True,
            )
        ),
    )

    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "SHP-00001"}),
            _tool_turn("get_product_limits", {"shipment_id": "SHP-00001"}),
            _tool_turn("search_sop", {"query": "UltraCold-Delta cumulative excursion"}),
            _tool_turn("create_disposition_draft", {"proposed_action": "RELEASE", **_payload()}),
        ]
    )

    result = service.create_agent_recommendation("SHP-00001", object(), 7, chat_client=chat)
    assert result.created is True

    last_tools = {
        m["tool_name"]: json.loads(m["content"])
        for m in chat.tool_turn_messages[-1]
        if m.get("role") == "tool"
    }
    metrics_payload = last_tools["get_excursion_metrics"]["persisted_gold_metrics"]
    assert "data_quality_checks" not in metrics_payload
    assert metrics_payload["data_quality_summary"] == {
        "total_checks": 10,
        "failed_count": 1,
        "warn_count": 0,
        "gap_count": 0,
        "issues": [
            {
                "check_name": "upload_readings_validation",
                "check_status": "FAIL",
                "failed_records_count": 3,
            }
        ],
    }
    assert metrics_payload["product_rule_status"] == "PASS"
    assert metrics_payload["evaluation_reasons"] == [_TEST_REASON]
    assert len(persisted_calls[0][2].trace["gold_evidence_snapshot"]["metrics"]["data_quality_checks"]) == 10

    evidence_entry = last_tools["search_sop"]["eligible_evidence"][0]
    assert "chunk_text" not in evidence_entry
    assert evidence_entry["source_path"] == chunk.source_path
    assert evidence_entry["section_title"] == chunk.section_title
    assert evidence_entry["passage_candidates"] == [
        {"citation_id": "C1", "candidate_index": 0, "text": chunk.chunk_text}
    ]


def test_missing_abstain_in_create_disposition_draft_reports_exact_diagnostics(monkeypatch):
    _tools(monkeypatch, [_chunk()], status="PASS")
    persisted_calls = []
    monkeypatch.setattr(
        service, "create_recommendation", lambda *a, **k: persisted_calls.append(a)
    )

    payload_without_abstain = {
        "proposed_action": "RELEASE",
        "evidence_references": _payload()["evidence_references"],
        "interpretations": _payload()["interpretations"],
    }
    chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"shipment_id": "S-1"}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha cumulative within limit"}),
            _tool_turn("create_disposition_draft", payload_without_abstain),
        ]
    )

    with pytest.raises(service.AgentResponseValidationError) as exc_info:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=chat)

    assert exc_info.value.failure_code == "invalid_tool_arguments"
    assert exc_info.value.diagnostics["stage"] == "tool_validation"
    assert exc_info.value.diagnostics["missing_required_field_count"] == 1
    assert exc_info.value.diagnostics["missing_required_fields"] == ["abstain"]
    assert exc_info.value.diagnostics["abstain_present"] is False
    assert exc_info.value.diagnostics["has_unexpected_fields"] is False
    assert persisted_calls == []

    # Null abstain cannot be coerced into False either
    payload_null_abstain = {**payload_without_abstain, "abstain": None}
    null_chat = _ScriptedToolChat(
        [
            _tool_turn("get_excursion_metrics", {"shipment_id": "S-1"}),
            _tool_turn("get_product_limits", {"shipment_id": "S-1"}),
            _tool_turn("search_sop", {"query": "VaxGuard-Alpha cumulative within limit"}),
            _tool_turn("create_disposition_draft", payload_null_abstain),
        ]
    )
    with pytest.raises(service.AgentResponseValidationError) as null_exc:
        service.create_agent_recommendation("S-1", object(), 7, chat_client=null_chat)
    assert null_exc.value.failure_code == "invalid_abstain"
    assert persisted_calls == []

    system_prompt = chat.tool_turn_messages[0][0]["content"]
    for field_name in (
        "proposed_action",
        "abstain",
        "evidence_references",
        "interpretations",
    ):
        assert field_name in system_prompt
    draft_tool = next(
        t
        for t in chat.tool_definitions_seen[0]
        if t["function"]["name"] == "create_disposition_draft"
    )
    assert "Mandatory JSON boolean field" in draft_tool["function"]["parameters"]["properties"]["abstain"]["description"]
