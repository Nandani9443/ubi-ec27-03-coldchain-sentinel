"""Focused tests for retrieval, grounded answers, citations and API access."""

from __future__ import annotations

import json
from http.client import RemoteDisconnected
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from coldchain_sentinel.api import assistant_service
from coldchain_sentinel.api import dependencies
from coldchain_sentinel.api.assistant_service import AssistantResult
from coldchain_sentinel.api.routers import assistant as assistant_router
from coldchain_sentinel.rag.answering import (
    ABSTENTION_TEXT,
    AgentToolTurn,
    AnswerGenerationError,
    OllamaChatClient,
    StructuredOutputError,
)
from coldchain_sentinel.rag.config import IngestionSettings
from coldchain_sentinel.rag.retrieval import RetrievedChunk, retrieve_chunks


def _settings(**changes):
    values = {
        "project_root": Path("."),
        "ollama_base_url": "http://localhost:11434",
        "embedding_model": "nomic-embed-text",
        "ollama_timeout_seconds": 30,
        "embedding_batch_size": 4,
        "chunk_size_chars": 1200,
        "chunk_overlap_chars": 200,
        "chat_model": "llama3.2:3b",
        "chat_timeout_seconds": 45,
        "chat_temperature": 0.1,
        "retrieval_top_k": 3,
        "relevance_threshold": 0.5,
    }
    values.update(changes)
    return IngestionSettings(**values)


def _chunk(index=1):
    return SimpleNamespace(
        chunk_id=index,
        source_path="docs/sop/demo_sop.md",
        source_name="demo_sop.md",
        section_title="Temperature Excursions",
        chunk_index=index - 1,
        chunk_text=f"Project-authored evidence text {index}.",
    )


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _Session:
    def __init__(self, rows):
        self.rows = rows
        self.statement = None

    def execute(self, statement):
        self.statement = statement
        return _Result(self.rows)


def test_semantic_retrieval_embeds_query_and_applies_relevance_threshold():
    session = _Session([(_chunk(1), 0.2), (_chunk(2), 0.65)])
    embedded_queries = []

    def embed(query):
        embedded_queries.append(query)
        return [0.1] * 768

    found = retrieve_chunks("  what is the rule?  ", session, _settings(), embed_query=embed)

    assert embedded_queries == ["what is the rule?"]
    assert [item.chunk_id for item in found] == [1]
    assert found[0].relevance == pytest.approx(0.8)
    assert found[0].citation_id == "C1"
    assert "cosine_distance" in str(session.statement)
    assert "LIMIT" in str(session.statement).upper()


def test_semantic_retrieval_handles_empty_index_results():
    session = _Session([])

    found = retrieve_chunks(
        "unmatched question", session, _settings(), embed_query=lambda _query: [0.2] * 768
    )

    assert found == []


def test_conceptual_limit_question_reserves_top_k_slot_for_overview(monkeypatch):
    product_chunks = [
        RetrievedChunk(
            f"C{index}",
            index,
            f"docs/stability/product-{index}.md",
            f"product-{index}.md",
            None,
            0,
            "Product-specific excursion values.",
            0.95 - index / 100,
        )
        for index in range(1, 6)
    ]
    overview = RetrievedChunk(
        "C1",
        20,
        "docs/stability/stability-rules-overview.md",
        "stability-rules-overview.md",
        "Implemented G1-G5 responsibilities",
        2,
        "A single limit applies to one continuous episode. A cumulative limit is "
        "the total out-of-range time across multiple episodes. Numeric limits are "
        "product-specific.",
        0.7,
    )
    calls = []

    def fake_retrieve(
        query,
        _session,
        _settings,
        *,
        embed_query=None,
        source_path_prefixes=(),
        source_paths=(),
    ):
        calls.append((query, source_paths))
        return [overview] if source_paths else product_chunks

    class Chat:
        def answer(self, _question, chunks):
            return SimpleNamespace(
                answer="Evidence-grounded answer.",
                abstained=False,
                citations=tuple(chunks),
            )

    monkeypatch.setattr(assistant_service, "retrieve_chunks", fake_retrieve)
    settings = _settings(retrieval_top_k=5)
    result = assistant_service.ask_question(
        "What does a cumulative excursion limit mean, and how is it different from "
        "a single-excursion limit?",
        object(),
        settings=settings,
        chat_client=Chat(),
    )

    assert calls == [
        (
            "What does a cumulative excursion limit mean, and how is it different from "
            "a single-excursion limit?",
            (),
        ),
        (
            "What does a cumulative excursion limit mean, and how is it different from "
            "a single-excursion limit?",
            ("docs/stability/stability-rules-overview.md",),
        ),
    ]
    assert result.retrieved_count == 5
    assert result.top_k == 5
    assert any(
        chunk.source_path == "docs/stability/stability-rules-overview.md"
        for chunk in result.citations
    )
    assert len({chunk.citation_id for chunk in result.citations}) == 5


def test_agent_retrieval_source_filters_are_in_sql_before_top_k():
    session = _Session([])
    retrieve_chunks(
        "product excursion limits",
        session,
        _settings(),
        embed_query=lambda _query: [0.2] * 768,
        source_path_prefixes=("docs/sop/",),
        source_paths=("docs/stability/VaxGuard-Alpha.md",),
    )

    statement = session.statement.compile(dialect=postgresql.dialect())
    sql = str(statement).upper()
    assert "DOCUMENT_CHUNKS.SOURCE_PATH" in sql
    assert " OR " in sql
    assert sql.index("WHERE") < sql.index("ORDER BY") < sql.index("LIMIT")
    parameter_values = tuple(statement.params.values())
    assert "docs/sop/" in parameter_values
    assert any(
        value == "docs/stability/VaxGuard-Alpha.md"
        for parameter in parameter_values
        for value in (
            parameter
            if isinstance(parameter, (list, tuple, set, frozenset))
            else (parameter,)
        )
    )


class _Response:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


def _client_with_answer(answer_payload, captured=None):
    def opener(request, *, timeout):
        if captured is not None:
            captured["url"] = request.full_url
            captured["timeout"] = timeout
            captured["request"] = json.loads(request.data)
        return _Response({"message": {"content": json.dumps(answer_payload)}})

    return OllamaChatClient(_settings(), opener=opener)


def test_grounded_generation_maps_only_retrieved_citation_ids():
    captured = {}
    source = RetrievedChunk(
        citation_id="C1",
        chunk_id=17,
        source_path="docs/sop/demo_sop.md",
        source_name="demo_sop.md",
        section_title="Handling",
        chunk_index=2,
        chunk_text="Keep the project sample within its documented range.",
        relevance=0.81,
    )
    client = _client_with_answer(
        {"answer": "The project guidance says to follow the documented range.",
         "citation_ids": ["C1"], "abstain": False},
        captured,
    )

    result = client.answer("What does the project guidance say?", [source])

    assert result.abstained is False
    assert result.citations == (source,)
    assert captured["url"] == "http://localhost:11434/api/chat"
    assert captured["timeout"] == 45
    assert captured["request"]["model"] == "llama3.2:3b"
    assert captured["request"]["format"] == {
        "type": "object",
        "properties": {
            "answer": {"type": "string"},
            "citation_ids": {"type": "array", "items": {"type": "string"}},
            "abstain": {"type": "boolean"},
        },
        "required": ["answer", "citation_ids", "abstain"],
        "additionalProperties": False,
    }
    assert captured["request"]["options"]["temperature"] == 0.1
    system_prompt = captured["request"]["messages"][0]["content"]
    assert "only the retrieved context" in system_prompt
    assert "a complete answer MUST explicitly state all three points" in system_prompt
    assert "numeric limits are product-specific" in system_prompt
    assert "does not replace product-rule PASS/FAIL evaluation" in system_prompt
    assert "both single-excursion and cumulative-excursion limits" in system_prompt
    assert "every applicable point is stated explicitly, not merely implied" in system_prompt
    assert "Keep the project sample" in captured["request"]["messages"][1]["content"]


def test_excursion_limits_alone_cannot_establish_administration_authorization():
    captured = {}
    source = RetrievedChunk(
        "C1",
        17,
        "docs/stability/VaxGuard-Alpha.md",
        "VaxGuard-Alpha.md",
        "Excursion rule assumptions",
        0,
        "Maximum single-excursion duration: 30 minutes. "
        "Maximum cumulative excursion duration: 90 minutes.",
        0.9,
    )
    client = _client_with_answer(
        {"answer": "", "citation_ids": [], "abstain": True}, captured
    )

    result = client.answer(
        "Can VaxGuard-Alpha definitely be administered after an excursion without "
        "manufacturer authorization?",
        [source],
    )

    system_prompt = captured["request"]["messages"][0]["content"]
    assert result.abstained is True
    assert result.citations == ()
    assert (
        "Excursion limits describe project stability and evaluation criteria only"
        in system_prompt
    )
    assert (
        "Never interpret temperature compliance or excursion limits as permission"
        in system_prompt
    )
    assert "manufacturer authorization" in system_prompt
    assert "set abstain=true" in system_prompt
    assert "return an empty citation_ids list" in system_prompt


@pytest.mark.parametrize(
    ("question", "source_text", "answer"),
    [
        (
            "What are the single-excursion and cumulative excursion limits for "
            "VaxGuard-Alpha?",
            "Maximum continuous out-of-range episode duration: 30 minutes, inclusive. "
            "Maximum cumulative duration: 90 minutes, inclusive.",
            "The documented limits are 30 minutes for a single excursion and 90 "
            "minutes cumulative [C1].",
        ),
        (
            "What are the single and cumulative excursion limits for "
            "ImmunoShield-Beta?",
            "Maximum continuous out-of-range episode duration: 45 minutes, inclusive. "
            "Maximum cumulative duration: 120 minutes, inclusive.",
            "The documented limits are 45 minutes for a single excursion and 120 "
            "minutes cumulative [C1].",
        ),
    ],
)
def test_excursion_limits_remain_answerable_when_explicitly_documented(
    question, source_text, answer
):
    captured = {}
    source = RetrievedChunk(
        "C1",
        18,
        "docs/stability/product.md",
        "product.md",
        "Excursion rule assumptions",
        0,
        source_text,
        0.9,
    )
    client = _client_with_answer(
        {"answer": answer, "citation_ids": ["C1"], "abstain": False}, captured
    )

    result = client.answer(question, [source])

    assert result.abstained is False
    assert result.answer == answer
    assert result.citations == (source,)
    assert source_text in captured["request"]["messages"][1]["content"]


def test_single_vs_cumulative_answer_states_all_required_concepts():
    source = RetrievedChunk(
        "C1",
        21,
        "docs/stability/stability-rules-overview.md",
        "stability-rules-overview.md",
        "Implemented G1-G5 responsibilities",
        2,
        "The single-event limit applies to one continuous episode; cumulative "
        "duration is the total across multiple distinct episodes under the "
        "configured scope. Numeric limits are product-specific.",
        0.9,
    )
    answer = (
        "A single limit applies to one continuous excursion episode. A cumulative "
        "limit applies to the total out-of-range time across multiple episodes. "
        "Numeric excursion limits are product-specific [C1]."
    )
    client = _client_with_answer(
        {"answer": answer, "citation_ids": ["C1"], "abstain": False}
    )

    result = client.answer(
        "What does a cumulative excursion limit mean, and how is it different from "
        "a single-excursion limit?",
        [source],
    )

    assert result.abstained is False
    assert "one continuous excursion episode" in result.answer
    assert "total out-of-range time across multiple episodes" in result.answer
    assert "product-specific" in result.answer
    assert result.citations == (source,)


def test_mkt_is_informational_and_gold_rules_determine_pass_fail():
    source = RetrievedChunk(
        "C1",
        19,
        "docs/stability/mkt-calculation.md",
        "mkt-calculation.md",
        "Relationship to Gold evaluation",
        0,
        "MKT does not independently determine a product-rule PASS or FAIL. "
        "G5 evaluates the configured product bands and duration limits.",
        0.9,
    )
    answer = (
        "No. MKT is informational; PASS/FAIL uses configured permitted bands and "
        "single/cumulative excursion limits. MKT is not the same thing as an "
        "excursion time limit [C1]."
    )
    client = _client_with_answer(
        {"answer": answer, "citation_ids": ["C1"], "abstain": False}
    )

    result = client.answer(
        "Is MKT used as the same thing as the excursion time limit in this project?",
        [source],
    )

    assert result.abstained is False
    assert result.answer == answer
    assert "MKT is informational" in result.answer
    assert "PASS/FAIL" in result.answer
    assert "configured permitted bands" in result.answer
    assert "single/cumulative excursion limits" in result.answer
    assert "not the same thing as an excursion time limit" in result.answer
    assert result.citations == (source,)


def test_structured_response_uses_caller_json_schema():
    captured = {}
    schema = {
        "type": "object",
        "properties": {"proposed_action": {"type": "string"}},
        "required": ["proposed_action"],
        "additionalProperties": False,
    }
    client = _client_with_answer({"proposed_action": "RELEASE"}, captured)
    source = RetrievedChunk("C1", 1, "docs/sop/demo_sop.md", "demo_sop.md", "Handling", 0, "Evidence", 0.9)

    result = client.structured_response(
        "Prepare a proposal.",
        [source],
        schema,
        system_prompt="Use evidence only.",
    )

    assert result == {"proposed_action": "RELEASE"}
    assert captured["request"]["format"] == schema
    assert captured["request"]["messages"][0]["content"] == "Use evidence only."


def test_structured_response_rejects_plain_text_generation():
    client = OllamaChatClient(
        _settings(),
        opener=lambda *_args, **_kwargs: _Response({"message": {"content": "RELEASE"}}),
    )
    source = RetrievedChunk("C1", 1, "docs/sop/demo_sop.md", "demo_sop.md", "Handling", 0, "Evidence", 0.9)

    with pytest.raises(StructuredOutputError, match="malformed structured output"):
        client.structured_response(
            "Prepare a proposal.", [source], {"type": "object"}, system_prompt="Use evidence only."
        )


def test_agent_tool_turn_sends_native_tools_and_returns_tool_calls():
    captured = {}

    def opener(request, *, timeout):
        captured["request"] = json.loads(request.data)
        captured["timeout"] = timeout
        return _Response(
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "get_excursion_metrics",
                                "arguments": {"shipment_id": "S-1"},
                            }
                        }
                    ],
                }
            }
        )

    client = OllamaChatClient(_settings(), opener=opener)
    definitions = [
        {
            "type": "function",
            "function": {
                "name": "get_excursion_metrics",
                "parameters": {"type": "object"},
            },
        }
    ]
    turn = client.agent_tool_turn(
        [{"role": "user", "content": "shipment S-1"}], definitions
    )

    assert isinstance(turn, AgentToolTurn)
    assert turn.tool_calls[0]["function"]["name"] == "get_excursion_metrics"
    assert captured["request"]["tools"] == definitions
    assert "format" not in captured["request"]
    assert captured["timeout"] == 45


def test_ollama_tool_parser_preserves_argument_keys_for_python_validation():
    captured = {}
    arguments = {"search_query": "restricted product stability phrase"}

    def opener(request, *, timeout):
        captured["request"] = json.loads(request.data)
        return _Response(
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "search_sop",
                                "arguments": arguments,
                            }
                        }
                    ],
                }
            }
        )

    client = OllamaChatClient(_settings(), opener=opener)
    turn = client.agent_tool_turn(
        [{"role": "user", "content": "Search eligible SOP evidence."}],
        [
            {
                "type": "function",
                "function": {
                    "name": "search_sop",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                        "additionalProperties": False,
                    },
                },
            }
        ],
    )

    assert turn.tool_calls[0]["function"]["arguments"] == arguments
    assert "format" not in captured["request"]


@pytest.mark.parametrize(
    ("raw_product_id", "expected_type"),
    [(4, int), ("1", str), ("4", str)],
)
def test_agent_tool_turn_preserves_integer_and_string_argument_types(
    raw_product_id, expected_type
):
    def opener(_request, *, timeout):
        return _Response(
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "get_product_limits",
                                "arguments": {"product_id": raw_product_id},
                            }
                        }
                    ],
                }
            }
        )

    client = OllamaChatClient(_settings(), opener=opener)
    turn = client.agent_tool_turn([{"role": "user", "content": "shipment"}], [])
    parsed_id = turn.tool_calls[0]["function"]["arguments"]["product_id"]
    assert parsed_id == raw_product_id
    assert type(parsed_id) is expected_type


def test_agent_tool_turn_captures_done_reason_when_available():
    def opener(_request, *, timeout):
        return _Response(
            {
                "done_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": "Summary text instead of tool call.",
                    "tool_calls": [],
                },
            }
        )

    client = OllamaChatClient(_settings(), opener=opener)
    turn = client.agent_tool_turn([{"role": "user", "content": "shipment"}], [])
    assert turn.tool_calls == ()
    assert turn.done_reason == "stop"
    assert turn.assistant_message["content"] == "Summary text instead of tool call."


def test_ingestion_settings_defaults_to_240s_chat_timeout(monkeypatch, tmp_path):
    from coldchain_sentinel.rag.config import load_ingestion_settings

    for key in (
        "OLLAMA_CHAT_TIMEOUT_SECONDS",
        "OLLAMA_CHAT_MODEL",
        "OLLAMA_EMBEDDING_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = load_ingestion_settings(project_root=tmp_path)
    assert settings.chat_timeout_seconds == 240.0
    assert settings.chat_model == "qwen2.5:7b"
    assert settings.embedding_model == "nomic-embed-text"

    direct = IngestionSettings(
        project_root=tmp_path,
        ollama_base_url="http://localhost:11434",
        embedding_model="nomic-embed-text",
        ollama_timeout_seconds=120.0,
        embedding_batch_size=32,
        chunk_size_chars=1200,
        chunk_overlap_chars=200,
    )
    assert direct.chat_timeout_seconds == 240
    assert direct.chat_model == "qwen2.5:7b"


def test_agent_final_response_uses_schema_without_tool_definitions():
    captured = {}

    def opener(request, *, timeout):
        captured["request"] = json.loads(request.data)
        return _Response(
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps({"answer": "done"}),
                }
            }
        )

    client = OllamaChatClient(
        _settings(),
        opener=opener,
    )
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
    result = client.agent_final_response([], schema)
    assert result == {"answer": "done"}
    assert captured["request"]["format"] == schema
    assert "tools" not in captured["request"]


def test_agent_tool_call_then_final_response_uses_separate_request_formats():
    captured = []
    responses = [
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": "get_product_limits",
                            "arguments": {"product_id": 1},
                        }
                    }
                ],
            }
        },
        {
            "message": {
                "role": "assistant",
                "content": json.dumps({"answer": "done"}),
            }
        },
    ]

    def opener(request, *, timeout):
        captured.append(json.loads(request.data))
        return _Response(responses.pop(0))

    client = OllamaChatClient(_settings(), opener=opener)
    definitions = [
        {
            "type": "function",
            "function": {
                "name": "get_product_limits",
                "parameters": {"type": "object"},
            },
        }
    ]
    turn = client.agent_tool_turn([], definitions)
    final = client.agent_final_response(
        [turn.assistant_message],
        {"type": "object", "properties": {"answer": {"type": "string"}}},
    )

    assert turn.tool_calls[0]["function"]["arguments"] == {"product_id": 1}
    assert "format" not in captured[0]
    assert captured[0]["tools"] == definitions
    assert final == {"answer": "done"}
    assert "tools" not in captured[1]
    assert captured[1]["format"]["properties"]["answer"]["type"] == "string"


@pytest.mark.parametrize(
    "tool_calls",
    ["invalid", [{"function": {"name": "tool", "arguments": "not an object"}}]],
)
def test_agent_tool_turn_rejects_malformed_tool_call(tool_calls):
    client = OllamaChatClient(
        _settings(),
        opener=lambda *_args, **_kwargs: _Response(
            {"message": {"content": "", "tool_calls": tool_calls}}
        ),
    )
    with pytest.raises(StructuredOutputError) as exc_info:
        client.agent_tool_turn([], [])
    assert exc_info.value.failure_code == "ollama_tool_selection_invalid_response"
    assert exc_info.value.diagnostics["stage"] == "ollama_tool_selection"


def test_agent_tool_selection_http_error_has_safe_stage_diagnostics():
    http_error = HTTPError("http://localhost:11434/api/chat", 503, "Unavailable", {}, None)
    client = OllamaChatClient(
        _settings(), opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(http_error)
    )

    with pytest.raises(AnswerGenerationError) as exc_info:
        client.agent_tool_turn([], [])

    assert exc_info.value.failure_code == "ollama_tool_selection_http_error"
    assert exc_info.value.diagnostics == {
        "stage": "ollama_tool_selection",
        "http_status": 503,
    }
    assert exc_info.value.__cause__ is http_error


def test_agent_final_response_parse_error_has_safe_stage_diagnostics():
    client = OllamaChatClient(
        _settings(),
        opener=lambda *_args, **_kwargs: _Response(
            {"message": {"content": "not-json"}}
        ),
    )

    with pytest.raises(StructuredOutputError) as exc_info:
        client.agent_final_response([], {"type": "object"})

    assert exc_info.value.failure_code == "ollama_final_response_invalid_response"
    assert exc_info.value.diagnostics == {
        "stage": "ollama_final_response",
        "response_issue": "malformed_structured_output",
    }


def test_agent_final_response_connection_failure_has_safe_request_metadata():
    captured = {}
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
    }
    private_content = "PRIVATE_GOLD_AND_SOP_CONTENT_SENTINEL"

    def opener(request, *, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        raise RemoteDisconnected("transport peer closed connection")

    client = OllamaChatClient(_settings(), opener=opener)

    with pytest.raises(AnswerGenerationError) as exc_info:
        client.agent_final_response(
            [{"role": "user", "content": private_content}], schema
        )

    diagnostics = exc_info.value.diagnostics
    assert exc_info.value.failure_code == "ollama_final_response_connection_error"
    assert diagnostics["stage"] == "ollama_final_response"
    assert diagnostics["model"] == "llama3.2:3b"
    assert diagnostics["request_bytes"] == len(captured["request"].data)
    assert diagnostics["json_schema_bytes"] == len(
        json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    assert diagnostics["timeout_seconds"] == 45
    assert diagnostics["exception_class"] == "RemoteDisconnected"
    assert isinstance(diagnostics["elapsed_ms"], float)
    assert diagnostics["elapsed_ms"] >= 0
    assert captured["timeout"] == 45
    assert private_content not in json.dumps(diagnostics)
    assert "transport peer closed connection" not in json.dumps(diagnostics)


def test_grounded_generation_flattens_nested_citation_ids():
    sources = [
        RetrievedChunk("C1", 1, "docs/sop/one.md", "one.md", None, 0, "first", 0.9),
        RetrievedChunk("C2", 2, "docs/sop/two.md", "two.md", None, 0, "second", 0.8),
    ]
    client = _client_with_answer(
        {
            "answer": "Both sources support this [C1] [C2].",
            "citation_ids": [["C1"], ["C2"]],
            "abstain": False,
        }
    )

    result = client.answer("question", sources)

    assert result.abstained is False
    assert result.citations == tuple(sources)


def test_grounded_generation_removes_duplicate_citation_ids_in_order():
    source = RetrievedChunk("C1", 1, "docs/sop/one.md", "one.md", None, 0, "first", 0.9)
    client = _client_with_answer(
        {
            "answer": "The source supports this [C1].",
            "citation_ids": [["C1", "C1"], ["C1"]],
            "abstain": False,
        }
    )

    result = client.answer("question", [source])

    assert result.abstained is False
    assert result.citations == (source,)


def test_grounded_generation_rejects_numeric_citation_ids():
    client = _client_with_answer(
        {"answer": "The source says this.", "citation_ids": [[1], [4]], "abstain": False}
    )
    source = RetrievedChunk("C1", 1, "docs/sop/one.md", "one.md", None, 0, "first", 0.9)

    with pytest.raises(AnswerGenerationError, match="only strings"):
        client.answer("question", [source])


@pytest.mark.parametrize(
    "citation_ids",
    [
        {"id": "C1"},
        "C1",
        ["C1", ["C2", 7]],
        [["C1"], {"id": "C2"}],
    ],
)
def test_grounded_generation_rejects_malformed_citation_ids(citation_ids):
    client = _client_with_answer(
        {"answer": "Answer [C1].", "citation_ids": citation_ids, "abstain": False}
    )
    source = RetrievedChunk("C1", 1, "docs/sop/one.md", "one.md", None, 0, "first", 0.9)

    with pytest.raises(AnswerGenerationError):
        client.answer("question", [source])


def test_grounded_generation_rejects_unknown_inline_citation_marker():
    client = _client_with_answer(
        {"answer": "The guidance says this [C99].", "citation_ids": ["C1"], "abstain": False}
    )
    source = RetrievedChunk("C1", 1, "docs/sop/x.md", "x.md", None, 0, "evidence", 0.9)

    result = client.answer("question", [source])

    assert result.abstained is True
    assert result.answer == ABSTENTION_TEXT
    assert result.citations == ()


def test_grounded_generation_accepts_matching_inline_citation():
    client = _client_with_answer(
        {"answer": "The source states this [C1].", "citation_ids": ["C1"], "abstain": False}
    )
    source = RetrievedChunk("C1", 1, "docs/sop/x.md", "x.md", None, 0, "evidence", 0.9)

    result = client.answer("question", [source])

    assert result.abstained is False
    assert result.citations == (source,)


@pytest.mark.parametrize(
    ("retrieved_id", "model_id", "answer"),
    [
        ("C1", "[C1]", "The source states this [C1]."),
        ("[C1]", "C1", "The source states this C1."),
        ("C1", "[C1]", "The source states this C1."),
    ],
)
def test_grounded_generation_normalizes_equivalent_citation_spellings(
    retrieved_id, model_id, answer
):
    source = RetrievedChunk(
        retrieved_id, 1, "docs/sop/x.md", "x.md", None, 0, "evidence", 0.9
    )
    client = _client_with_answer(
        {"answer": answer, "citation_ids": [model_id], "abstain": False}
    )

    result = client.answer("question", [source])

    assert result.abstained is False
    assert result.answer == answer
    assert result.citations == (source,)


def test_grounded_generation_rejects_unknown_bracketed_citation_id():
    source = RetrievedChunk("C1", 1, "docs/sop/x.md", "x.md", None, 0, "evidence", 0.9)
    client = _client_with_answer(
        {
            "answer": "The source states this [C99].",
            "citation_ids": ["[C1]"],
            "abstain": False,
        }
    )

    result = client.answer("question", [source])

    assert result.abstained is True
    assert result.citations == ()


def test_grounded_generation_rejects_inconsistent_inline_citation_spellings():
    sources = [
        RetrievedChunk("C1", 1, "docs/sop/one.md", "one.md", None, 0, "first", 0.9),
        RetrievedChunk("C2", 2, "docs/sop/two.md", "two.md", None, 0, "second", 0.8),
    ]
    client = _client_with_answer(
        {
            "answer": "The source states this [C2].",
            "citation_ids": ["[C1]"],
            "abstain": False,
        }
    )

    result = client.answer("question", sources)

    assert result.abstained is True
    assert result.citations == ()


def test_unsupported_answer_citation_forces_abstention():
    client = _client_with_answer(
        {"answer": "Unsupported claim.", "citation_ids": ["C99"], "abstain": False}
    )
    source = RetrievedChunk("C1", 1, "docs/sop/x.md", "x.md", None, 0, "evidence", 0.9)

    result = client.answer("question", [source])

    assert result.abstained is True
    assert result.answer == ABSTENTION_TEXT
    assert result.citations == ()


def test_empty_retrieval_abstains_without_calling_ollama():
    def forbidden_opener(*_args, **_kwargs):
        raise AssertionError("chat should not be called without retrieved context")

    result = OllamaChatClient(_settings(), opener=forbidden_opener).answer("question", [])

    assert result.abstained is True
    assert result.answer == ABSTENTION_TEXT
    assert not result.citations


def test_model_explicit_abstention_remains_unchanged():
    client = _client_with_answer(
        {"answer": "No supported answer.", "citation_ids": [], "abstain": True}
    )
    source = RetrievedChunk("C1", 1, "docs/sop/one.md", "one.md", None, 0, "first", 0.9)

    result = client.answer("question", [source])

    assert result.abstained is True
    assert result.answer == ABSTENTION_TEXT
    assert result.citations == ()


@pytest.mark.parametrize(
    "payload",
    [
        {"message": {"content": "not json"}},
        {"message": {"content": json.dumps({"answer": "missing fields"})}},
        {"message": {"content": ""}},
    ],
)
def test_malformed_chat_responses_are_rejected(payload):
    client = OllamaChatClient(_settings(), opener=lambda *_args, **_kwargs: _Response(payload))
    source = RetrievedChunk("C1", 1, "docs/sop/x.md", "x.md", None, 0, "evidence", 0.9)

    with pytest.raises(AnswerGenerationError):
        client.answer("question", [source])


@pytest.mark.parametrize(
    "error, message",
    [
        (URLError("offline"), "Could not connect"),
        (HTTPError("http://localhost", 503, "Unavailable", {}, None), "HTTP status 503"),
    ],
)
def test_ollama_chat_failures_are_actionable(error, message):
    def opener(*_args, **_kwargs):
        raise error

    client = OllamaChatClient(_settings(), opener=opener)
    source = RetrievedChunk("C1", 1, "docs/sop/x.md", "x.md", None, 0, "evidence", 0.9)

    with pytest.raises(AnswerGenerationError, match=message):
        client.answer("question", [source])


def test_assistant_endpoint_requires_authentication():
    app = FastAPI()
    app.include_router(assistant_router.router)

    response = TestClient(app).post("/assistant/ask", json={"question": "question"})

    assert response.status_code == 401


def test_assistant_endpoint_returns_structured_citations(monkeypatch):
    app = FastAPI()
    app.include_router(assistant_router.router)
    app.dependency_overrides[dependencies.get_current_user] = lambda: object()
    app.dependency_overrides[dependencies.get_db_session] = lambda: object()
    citation = RetrievedChunk(
        citation_id="C1",
        chunk_id=17,
        source_path="docs/sop/demo_sop.md",
        source_name="demo_sop.md",
        section_title="Handling",
        chunk_index=2,
        chunk_text="Supporting evidence excerpt.",
        relevance=0.81,
    )
    monkeypatch.setattr(
        assistant_router,
        "ask_question",
        lambda *_args, **_kwargs: AssistantResult(
            "Grounded response.", False, (citation,), 1, 3, 0.5, 0.81
        ),
    )

    response = TestClient(app).post("/assistant/ask", json={"question": "question"})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "Grounded response."
    assert body["abstained"] is False
    assert body["citations"][0]["source_path"] == "docs/sop/demo_sop.md"
    assert body["citations"][0]["excerpt"] == "Supporting evidence excerpt."
    assert body["retrieval"]["retrieved_count"] == 1
