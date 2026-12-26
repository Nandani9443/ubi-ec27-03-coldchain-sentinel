"""Server-side orchestration for model-driven, evidence-grounded disposition drafts."""

from __future__ import annotations

import inspect
import json
import math
import re
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from coldchain_sentinel.agent import tools
from coldchain_sentinel.api.disposition_service import (
    AgentRecommendation,
    RecommendationResult,
    create_recommendation,
    record_failed_agent_run,
)
from coldchain_sentinel.database.models import AuditLog
from coldchain_sentinel.product_stability import ProductStabilityRule
from coldchain_sentinel.rag.answering import AnswerGenerationError, OllamaChatClient
from coldchain_sentinel.rag.config import IngestionSettings, load_ingestion_settings

_MAX_EVIDENCE_QUOTE_LENGTH = 500
_MIN_EVIDENCE_QUOTE_LENGTH = 12
_MAX_EVIDENCE_QUOTES = 5
_MAX_INTERPRETATIONS = 12
_MIN_INTERPRETATION_LENGTH = 20
_MIN_INTERPRETATION_DISTINCT_WORDS = 3
_MAX_INTERPRETATION_LENGTH = 500
_MAX_PRODUCT_ID = 2_147_483_647
_MAX_TOOL_CALL_STEPS = 8
_MAX_MODEL_TURNS = 10
_MAX_SEARCH_QUERY_LENGTH = 300
_ALLOWED_PROPOSED_ACTIONS = frozenset({"RELEASE", "QUARANTINE", "REJECT"})
_STOPWORDS = frozenset(
    {
        "all",
        "and",
        "any",
        "are",
        "but",
        "can",
        "for",
        "from",
        "has",
        "have",
        "into",
        "its",
        "may",
        "must",
        "not",
        "one",
        "only",
        "per",
        "that",
        "the",
        "their",
        "this",
        "was",
        "were",
        "with",
    }
)
_DOMAIN_CONCEPT_FAMILIES: dict[str, frozenset[str]] = {
    "temperature": frozenset(
        {
            "celsius",
            "cold",
            "degree",
            "degrees",
            "fahrenheit",
            "freeze",
            "freezing",
            "frozen",
            "kinetic",
            "mkt",
            "refrigerated",
            "temperature",
            "temperatures",
            "thermal",
        }
    ),
    "excursion": frozenset(
        {
            "above",
            "band",
            "bands",
            "below",
            "boundaries",
            "boundary",
            "exceed",
            "exceeded",
            "exceeds",
            "excursion",
            "excursions",
            "high",
            "limit",
            "limits",
            "low",
            "outside",
            "peak",
            "range",
            "threshold",
            "thresholds",
            "within",
        }
    ),
    "duration": frozenset(
        {
            "continuous",
            "cumulative",
            "duration",
            "durations",
            "episode",
            "episodes",
            "exposure",
            "hour",
            "hours",
            "interval",
            "minute",
            "minutes",
            "time",
            "window",
        }
    ),
    "status": frozenset(
        {
            "compliance",
            "compliant",
            "condition",
            "evaluated",
            "evaluation",
            "fail",
            "failed",
            "finding",
            "findings",
            "gold",
            "not_evaluated",
            "pass",
            "passed",
            "persisted",
            "reason",
            "reasons",
            "rule",
            "rules",
            "silver",
            "status",
        }
    ),
    "disposition": frozenset(
        {
            "approval",
            "approve",
            "approver",
            "audit",
            "disposition",
            "documented",
            "guidance",
            "handling",
            "policy",
            "procedure",
            "quarantine",
            "reject",
            "release",
            "review",
            "sop",
        }
    ),
    "shipment": frozenset(
        {
            "cited",
            "context",
            "coverage",
            "evidence",
            "gap",
            "gaps",
            "incomplete",
            "invalid",
            "logger",
            "loggers",
            "logging",
            "missing",
            "product",
            "products",
            "quality",
            "reading",
            "readings",
            "shipment",
            "shipments",
            "stability",
            "statement",
            "storage",
            "store",
            "stored",
            "valid",
            "validated",
            "validation",
        }
    ),
}


class InsufficientEvidenceError(ValueError):
    """The available, eligible evidence cannot support a recommendation."""

    def __init__(
        self,
        message: str,
        *,
        failure_code: str,
        diagnostics: dict[str, object] | None = None,
        stage: str = "agent_evidence_validation",
    ) -> None:
        self.failure_code = failure_code
        self.diagnostics = {**(diagnostics or {}), "stage": stage}
        super().__init__(message)


class AgentResponseValidationError(RuntimeError):
    """The model response did not satisfy the agent recommendation contract."""

    def __init__(
        self,
        failure_code: str,
        *,
        diagnostics: dict[str, object] | None = None,
        stage: str = "final_response_validation",
    ) -> None:
        self.failure_code = failure_code
        self.diagnostics = {**(diagnostics or {}), "stage": stage}
        super().__init__(f"Agent response validation failed: {failure_code}.")


AGENT_RECOMMENDATION_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "interpretations": {
            "type": "array",
            "maxItems": _MAX_INTERPRETATIONS,
            "items": {
                "type": "object",
                "properties": {
                    "gold_reason_code": {"type": "string", "minLength": 1},
                    "text": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": _MAX_INTERPRETATION_LENGTH,
                    },
                    "citation_ids": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": _MAX_EVIDENCE_QUOTES,
                        "items": {"type": "string", "minLength": 1},
                    },
                },
                "required": ["gold_reason_code", "text", "citation_ids"],
                "additionalProperties": False,
            },
        },
        "evidence_references": {
            "type": "array",
            "maxItems": _MAX_EVIDENCE_QUOTES,
            "items": {
                "type": "object",
                "properties": {
                    "citation_id": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Exact citation_id of one supplied eligible evidence chunk.",
                    },
                    "candidate_index": {
                        "type": "integer",
                        "minimum": 0,
                        "description": (
                            "Zero-based Python-generated passage index scoped to this citation_id."
                        ),
                    },
                },
                "required": ["citation_id", "candidate_index"],
                "additionalProperties": False,
            },
        },
        "abstain": {"type": "boolean"},
    },
    "required": ["interpretations", "evidence_references", "abstain"],
    "additionalProperties": False,
    "anyOf": [
        {
            "properties": {
                "abstain": {"enum": [True]},
                "interpretations": {"maxItems": 0},
                "evidence_references": {"maxItems": 0},
            }
        },
        {
            "properties": {
                "abstain": {"enum": [False]},
                "interpretations": {"minItems": 1},
                "evidence_references": {"minItems": 1},
            }
        },
    ],
}

AGENT_TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "get_excursion_metrics",
            "description": (
                "Read persisted Gold evaluation status, reason codes, excursion episodes, "
                "MKT metadata, and shipment/product identity. Never recalculates Gold."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shipment_id": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Exact shipment identifier being reviewed.",
                    }
                },
                "required": ["shipment_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_product_limits",
            "description": (
                "Return configured Celsius temperature limits, permitted excursion bands, "
                "and duration limits for the shipment's vaccine product. Call only after "
                "get_excursion_metrics succeeds; the backend resolves the shipment's "
                "validated product_id from persisted Gold metrics."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shipment_id": {
                        "type": "string",
                        "minLength": 1,
                        "description": (
                            "Exact shipment identifier returned by get_excursion_metrics."
                        ),
                    }
                },
                "required": ["shipment_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_sop",
            "description": (
                "Search eligible SOPs and product-specific stability documents using a "
                "non-empty descriptive query built from the shipment's retrieved product "
                "name, product limits, Gold excursion status/reason codes, and QA handling "
                "context. Returns eligible chunks with Python-generated passage_candidates "
                "containing citation_id and zero-based candidate_index values."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": _MAX_SEARCH_QUERY_LENGTH,
                        "description": (
                            "Non-empty descriptive search keywords synthesized from the "
                            "retrieved product_name, temperature/duration limits, Gold "
                            "product_rule_status or evaluation_reason_codes, and SOP "
                            "disposition context."
                        ),
                    }
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_disposition_draft",
            "description": (
                "Create a PENDING disposition draft only after get_excursion_metrics, "
                "get_product_limits, and search_sop all succeeded. Use genuine JSON types "
                "matching required_gold_context and passage_candidates."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "proposed_action": {
                        "type": "string",
                        "enum": ["RELEASE", "QUARANTINE", "REJECT"],
                        "description": (
                            "Gold action from required_gold_context "
                            "(PASS->RELEASE, FAIL->QUARANTINE, NOT_EVALUATED->QUARANTINE)."
                        ),
                    },
                    "abstain": {
                        "type": "boolean",
                        "description": (
                            "Mandatory JSON boolean field (must always be included): "
                            "false when supporting evidence exists for a draft; true "
                            "only when genuinely abstaining."
                        ),
                    },
                    "evidence_references": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": _MAX_EVIDENCE_QUOTES,
                        "description": (
                            "Non-empty JSON array of {citation_id, candidate_index} objects "
                            "from search_sop passage_candidates."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "citation_id": {
                                    "type": "string",
                                    "minLength": 1,
                                    "description": (
                                        "Actual chunk ID from available_citation_ids "
                                        "(e.g. C1, C2); never placeholder text."
                                    ),
                                },
                                "candidate_index": {
                                    "type": "integer",
                                    "minimum": 0,
                                    "description": (
                                        "Zero-based integer index from that citation's "
                                        "passage_candidates list."
                                    ),
                                },
                            },
                            "required": ["citation_id", "candidate_index"],
                            "additionalProperties": False,
                        },
                    },
                    "interpretations": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": _MAX_INTERPRETATIONS,
                        "description": (
                            "Non-empty JSON array of objects, one per required_reason_codes item."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "gold_reason_code": {
                                    "type": "string",
                                    "minLength": 1,
                                    "description": "Exact code from required_reason_codes.",
                                },
                                "text": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": _MAX_INTERPRETATION_LENGTH,
                                    "description": (
                                        "Grounded explanation linking the cited passage to the Gold reason."
                                    ),
                                },
                                "citation_ids": {
                                    "type": "array",
                                    "minItems": 1,
                                    "maxItems": _MAX_EVIDENCE_QUOTES,
                                    "items": {"type": "string", "minLength": 1},
                                    "description": (
                                        "Non-empty JSON array of selected chunk IDs (e.g. C1)."
                                    ),
                                },
                            },
                            "required": ["gold_reason_code", "text", "citation_ids"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": [
                    "proposed_action",
                    "abstain",
                    "evidence_references",
                    "interpretations",
                ],
                "additionalProperties": False,
            },
        },
    },
)
_ALLOWED_TOOL_NAMES = frozenset(
    tool["function"]["name"] for tool in AGENT_TOOL_DEFINITIONS
)


@dataclass(frozen=True, slots=True)
class DispositionProposal:
    shipment_id: str
    gold_status: str
    pass_fail_explanation: str
    excursion_findings: str
    evidence_interpretation: str
    proposed_action: str
    reasoning: str
    citations: tuple[dict[str, Any], ...]
    limitations: tuple[str, ...]
    factual_claim_count: int
    factual_claims: tuple[dict[str, Any], ...]
    evidence_quotes: tuple[dict[str, Any], ...]


@dataclass(slots=True)
class _AgentRunState:
    run_id: str
    shipment_id: str
    session: Session
    settings: IngestionSettings
    persist: bool
    actor_user_id: int | None
    started_at: float
    workflow_timeout_seconds: float
    max_tool_steps: int
    metrics: tools.ExcursionMetrics | None = None
    limits: ProductStabilityRule | None = None
    gold_metrics_snapshot: dict[str, Any] | None = None
    gold_evidence_snapshot: dict[str, Any] | None = None
    retrieved_chunks: list[Any] = field(default_factory=list)
    eligible_by_chunk_id: dict[int, Any] = field(default_factory=dict)
    chunk_citation_ids: dict[int, str] = field(default_factory=dict)
    eligible: tuple[Any, ...] = ()
    passage_catalog: dict[str, tuple[dict[str, Any], ...]] = field(default_factory=dict)
    search_sop_called: bool = False
    seen_calls: dict[tuple[str, str], int] = field(default_factory=dict)
    tool_calls_trace: list[dict[str, Any]] = field(default_factory=list)
    step_count: int = 0
    final_proposal: DispositionProposal | None = None
    final_trace: dict[str, Any] | None = None
    persistence_result: RecommendationResult | None = None


def _content_tokens(text: str) -> set[str]:
    """Extract normalized alphanumeric/underscore content tokens excluding stopwords."""
    tokens = {token.casefold() for token in re.findall(r"[A-Za-z0-9_]{3,}", text)}
    return tokens - _STOPWORDS


def _domain_concepts(text: str) -> set[str]:
    """Identify ColdChain Sentinel domain concept families present in text."""
    lowered = text.casefold()
    raw_tokens = {token.casefold() for token in re.findall(r"[A-Za-z0-9_]+", lowered)}
    concepts = {
        family
        for family, vocab in _DOMAIN_CONCEPT_FAMILIES.items()
        if raw_tokens & vocab
    }
    if re.search(r"\d\s*°\s*[cf]\b", lowered) or "°c" in lowered or "°f" in lowered:
        concepts.add("temperature")
    return concepts


def _known_product_names() -> set[str]:
    """Return configured vaccine product names from stability rules without DB access."""
    try:
        return {rule.product_name for rule in tools.load_product_stability_rules().products}
    except Exception:
        return set()


def _conflicting_product_names(
    text: str,
    expected_product_name: str,
    known_product_names: set[str],
) -> list[str]:
    """Return any known product names explicitly referenced that do not match expected."""
    lowered = text.casefold()
    expected = expected_product_name.casefold()
    conflicts: list[str] = []
    for name in sorted(known_product_names):
        if name.casefold() == expected:
            continue
        pattern = rf"(?<![A-Za-z0-9_-]){re.escape(name.casefold())}(?![A-Za-z0-9_-])"
        if re.search(pattern, lowered):
            conflicts.append(name)
    return conflicts


def _is_substantive_interpretation(text: str) -> bool:
    """Reject trivial or non-substantive interpretation strings deterministically."""
    stripped = text.strip()
    if len(stripped) < _MIN_INTERPRETATION_LENGTH or len(text) > _MAX_INTERPRETATION_LENGTH:
        return False
    alpha_words = re.findall(r"[A-Za-z]{2,}", stripped)
    if len(alpha_words) < _MIN_INTERPRETATION_DISTINCT_WORDS:
        return False
    if len({word.casefold() for word in alpha_words}) < _MIN_INTERPRETATION_DISTINCT_WORDS:
        return False
    return True


def _evidence_has_domain_relevance(passage: str, reason_tokens: set[str]) -> bool:
    """Return True when a passage carries ColdChain domain concepts or reason overlap."""
    return bool(_domain_concepts(passage)) or bool(_content_tokens(passage) & reason_tokens)


def _interpretation_has_grounded_support(
    claim_text: str,
    reason_code: str,
    reason_explanation: str,
    selected_quotes: list[dict[str, Any]],
) -> bool:
    """Apply deterministic domain and token-grounding safeguards (not semantic entailment)."""
    claim_tokens = _content_tokens(claim_text)
    claim_concepts = _domain_concepts(claim_text)
    reason_text = f"{reason_code.replace('_', ' ')} {reason_explanation}"
    reason_tokens = _content_tokens(reason_text)
    reason_concepts = _domain_concepts(reason_text)
    evidence_text = " ".join(str(quote["quote"]) for quote in selected_quotes)
    evidence_tokens = _content_tokens(evidence_text)
    evidence_concepts = _domain_concepts(evidence_text)

    if not claim_concepts and not (claim_tokens & (reason_tokens | evidence_tokens)):
        return False
    if not evidence_concepts and not (evidence_tokens & (claim_tokens | reason_tokens)):
        return False
    if claim_tokens & (reason_tokens | evidence_tokens):
        return True
    if claim_concepts & (reason_concepts | evidence_concepts):
        return True
    return len(claim_concepts) >= 2 and len(evidence_concepts) >= 1


def _is_meaningful_passage(passage: str) -> bool:
    """Return True when a passage contains bounded, meaningful alphanumeric substance."""
    stripped = passage.strip()
    if not stripped or len(passage) > _MAX_EVIDENCE_QUOTE_LENGTH:
        return False
    if not any(char.isalnum() for char in stripped):
        return False
    short_numeric_range = (
        len(stripped) < _MIN_EVIDENCE_QUOTE_LENGTH
        and any(char.isdigit() for char in stripped)
        and any(char in stripped for char in "°%–-—")
    )
    if len(stripped) < _MIN_EVIDENCE_QUOTE_LENGTH and not short_numeric_range:
        return False
    return True


def _passage_candidates(chunk: Any) -> tuple[dict[str, Any], ...]:
    """Generate deterministic exact sentence/paragraph candidates scoped to a chunk."""
    text = chunk.chunk_text
    if not isinstance(text, str) or not text:
        return ()
    result: list[dict[str, Any]] = []
    for match in re.finditer(r"(?:[^.!?\n]|[.!?](?!\s|$))+(?:[.!?]+(?=\s|$)|$)", text):
        raw = match.group(0)
        start = match.start() + len(raw) - len(raw.lstrip())
        end = match.start() + len(raw.rstrip())
        if start >= end:
            continue
        passage = text[start:end]
        if not _is_meaningful_passage(passage):
            continue
        result.append(
            {
                "citation_id": chunk.citation_id,
                "candidate_index": len(result),
                "chunk_id": chunk.chunk_id,
                "source_name": chunk.source_name,
                "source_path": chunk.source_path,
                "section_title": chunk.section_title,
                "text": passage,
            }
        )
    return tuple(result)


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "__dataclass_fields__"):
        return _json_value(asdict(value))
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    return value


def _retrieval_diagnostics(retrieved: tuple, eligible: tuple) -> dict[str, object]:
    """Return source metadata only; never include indexed chunk text."""

    def sources(chunks: tuple) -> list[dict[str, object]]:
        return [
            {
                "chunk_id": chunk.chunk_id,
                "source_path": chunk.source_path,
                "section_title": chunk.section_title,
                "relevance": chunk.relevance,
            }
            for chunk in chunks
        ]

    return {
        "retrieved_chunk_count": len(retrieved),
        "eligible_chunk_count": len(eligible),
        "retrieved_sources": sources(retrieved),
        "eligible_sources": sources(eligible),
    }


def _safe_tool_call_summary(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return safe call metadata for error diagnostics without text/payload bloat."""
    return [
        {
            "sequence_number": item["sequence_number"],
            "tool": item["tool"],
            "status": item["status"],
        }
        for item in tool_calls
    ]


def _remaining_workflow_seconds(state: _AgentRunState) -> float:
    elapsed = time.monotonic() - state.started_at
    remaining = state.workflow_timeout_seconds - elapsed
    if remaining <= 0:
        raise AnswerGenerationError(
            "Agent workflow timed out.",
            failure_code="agent_workflow_timeout",
            diagnostics={
                "stage": "tool_loop_control",
                "run_id": state.run_id,
                "elapsed_seconds": round(elapsed, 3),
                "timeout_seconds": state.workflow_timeout_seconds,
                "tool_calls_completed": len(state.tool_calls_trace),
                "tool_calls": _safe_tool_call_summary(state.tool_calls_trace),
            },
        )
    return remaining


def _invoke_tool_turn(
    chat_client: Any,
    messages: list[dict[str, Any]],
    tool_definitions: tuple[dict[str, Any], ...],
    *,
    timeout_seconds: float,
) -> Any:
    """Invoke `agent_tool_turn`, passing `timeout_seconds` only when supported."""
    method = chat_client.agent_tool_turn
    try:
        params = inspect.signature(method).parameters
        supports_timeout = "timeout_seconds" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        supports_timeout = False
    if supports_timeout:
        return method(messages, tool_definitions, timeout_seconds=timeout_seconds)
    return method(messages, tool_definitions)


def _attach_failed_run_diagnostics(
    state: _AgentRunState,
    exc: Exception,
) -> dict[str, Any]:
    """Attach safe accumulated tool-call trace to exception diagnostics and build audit trace."""
    failure_code = getattr(exc, "failure_code", type(exc).__name__)
    stage = (
        exc.diagnostics.get("stage", "agent_execution")
        if hasattr(exc, "diagnostics") and isinstance(exc.diagnostics, dict)
        else "agent_execution"
    )
    completed_count = sum(
        1 for item in state.tool_calls_trace if item["status"] == "success"
    )
    trace_copy = [dict(item) for item in state.tool_calls_trace]
    if hasattr(exc, "diagnostics") and isinstance(exc.diagnostics, dict):
        exc.diagnostics.setdefault("run_id", state.run_id)
        exc.diagnostics.setdefault("failure_code", failure_code)
        exc.diagnostics["tool_calls_completed"] = completed_count
        exc.diagnostics["tool_calls"] = trace_copy
    return {
        "run_id": state.run_id,
        "shipment_id": state.shipment_id,
        "actor_user_id": state.actor_user_id,
        "recorded_at": datetime.now(UTC).isoformat(),
        "failure_code": failure_code,
        "stage": stage,
        "tool_calls": trace_copy,
        "sources": _build_evidence_summary(state),
        "gold_evidence_snapshot": state.gold_evidence_snapshot,
        "validation": {
            "response_valid": False,
            "evidence_selection_mode": "candidate_index",
        },
        "draft_creation": {
            "validated": False,
            "persisted": False,
            "status": "FAILED",
        },
    }


def _canonical_tool_arguments(tool_name: str, arguments: dict[str, Any]) -> str:
    """Build a canonical JSON representation of tool arguments for repeat detection."""
    if tool_name == "search_sop" and isinstance(arguments.get("query"), str):
        normalized_query = " ".join(arguments["query"].split()).casefold()
        normalized: Any = {**arguments, "query": normalized_query}
    else:
        normalized = _json_value(arguments)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _safe_trace_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Return a concise, JSON-safe representation of tool inputs for audit logging."""
    if tool_name == "create_disposition_draft":
        return {
            "proposed_action": arguments.get("proposed_action"),
            "abstain": arguments.get("abstain"),
            "interpretation_count": (
                len(arguments["interpretations"])
                if isinstance(arguments.get("interpretations"), list)
                else None
            ),
            "evidence_reference_count": (
                len(arguments["evidence_references"])
                if isinstance(arguments.get("evidence_references"), list)
                else None
            ),
            "evidence_references": _json_value(arguments.get("evidence_references")),
        }
    return _json_value(arguments)


def _record_tool_call(
    state: _AgentRunState,
    *,
    tool_name: str,
    arguments: dict[str, Any] | None,
    status: str,
    output: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    resolved_arguments: dict[str, Any] | None = None,
) -> None:
    entry: dict[str, Any] = {
        "sequence_number": len(state.tool_calls_trace) + 1,
        "tool": tool_name,
        "arguments": (
            _safe_trace_arguments(tool_name, arguments)
            if isinstance(arguments, dict)
            else None
        ),
        "status": status,
    }
    if resolved_arguments is not None:
        entry["resolved_arguments"] = _safe_trace_arguments(
            tool_name, resolved_arguments
        )
    if output is not None:
        entry["output"] = output
    if error is not None:
        entry["error"] = error
    state.tool_calls_trace.append(entry)


def _validate_tool_arguments(
    tool_name: str,
    arguments: Any,
    state: _AgentRunState,
) -> None:
    """Strictly validate tool argument keys and types before execution."""
    if not isinstance(arguments, dict):
        raise AgentResponseValidationError(
            "invalid_tool_arguments",
            stage="tool_validation",
            diagnostics={
                "run_id": state.run_id,
                "tool_name": tool_name,
                "arguments_are_object": False,
            },
        )
    if tool_name == "get_excursion_metrics":
        if (
            set(arguments) != {"shipment_id"}
            or not isinstance(arguments["shipment_id"], str)
            or not arguments["shipment_id"].strip()
        ):
            raise AgentResponseValidationError(
                "invalid_tool_arguments",
                stage="tool_validation",
                diagnostics={"run_id": state.run_id, "tool_name": tool_name},
            )
        if arguments["shipment_id"] != state.shipment_id:
            raise AgentResponseValidationError(
                "shipment_identity_mismatch",
                stage="tool_validation",
                diagnostics={
                    "run_id": state.run_id,
                    "tool_name": tool_name,
                    "shipment_id_matches": False,
                },
            )
        return

    if tool_name == "get_product_limits":
        if set(arguments) == {"shipment_id"}:
            shipment_arg = arguments.get("shipment_id")
            if not isinstance(shipment_arg, str) or not shipment_arg.strip():
                raise AgentResponseValidationError(
                    "invalid_tool_arguments",
                    stage="tool_validation",
                    diagnostics={"run_id": state.run_id, "tool_name": tool_name},
                )
            if shipment_arg != state.shipment_id:
                raise AgentResponseValidationError(
                    "shipment_identity_mismatch",
                    stage="tool_validation",
                    diagnostics={
                        "run_id": state.run_id,
                        "tool_name": tool_name,
                        "shipment_id_matches": False,
                    },
                )
            if state.metrics is None:
                raise AgentResponseValidationError(
                    "missing_excursion_metrics",
                    stage="agent_evidence_validation",
                    diagnostics={
                        "run_id": state.run_id,
                        "tool_name": tool_name,
                        "metrics_retrieved": False,
                    },
                )
            if state.metrics.shipment_id != state.shipment_id:
                raise AgentResponseValidationError(
                    "shipment_identity_mismatch",
                    stage="agent_evidence_validation",
                    diagnostics={
                        "run_id": state.run_id,
                        "tool_name": tool_name,
                        "shipment_id_matches": False,
                    },
                )
            return

        if set(arguments) == {"product_id"}:
            product_id = arguments.get("product_id")
            if type(product_id) is not int or not 1 <= product_id <= _MAX_PRODUCT_ID:
                raise AgentResponseValidationError(
                    "invalid_tool_arguments",
                    stage="tool_validation",
                    diagnostics={
                        "run_id": state.run_id,
                        "tool_name": tool_name,
                        "product_id_type": type(product_id).__name__,
                    },
                )
            if state.metrics is None:
                raise AgentResponseValidationError(
                    "missing_excursion_metrics",
                    stage="agent_evidence_validation",
                    diagnostics={
                        "run_id": state.run_id,
                        "tool_name": tool_name,
                        "metrics_retrieved": False,
                    },
                )
            if state.metrics.shipment_id != state.shipment_id:
                raise AgentResponseValidationError(
                    "shipment_identity_mismatch",
                    stage="agent_evidence_validation",
                    diagnostics={
                        "run_id": state.run_id,
                        "tool_name": tool_name,
                        "shipment_id_matches": False,
                    },
                )
            if product_id != state.metrics.product_id:
                raise AgentResponseValidationError(
                    "product_limits_identity_mismatch",
                    stage="agent_evidence_validation",
                    diagnostics={
                        "run_id": state.run_id,
                        "product_id_matches_shipment": False,
                    },
                )
            return

        raise AgentResponseValidationError(
            "invalid_tool_arguments",
            stage="tool_validation",
            diagnostics={"run_id": state.run_id, "tool_name": tool_name},
        )

    if tool_name == "search_sop":
        query = arguments.get("query")
        if (
            set(arguments) != {"query"}
            or not isinstance(query, str)
            or not query.strip()
            or len(query) > _MAX_SEARCH_QUERY_LENGTH
        ):
            raise AgentResponseValidationError(
                "invalid_tool_arguments",
                stage="tool_validation",
                diagnostics={"run_id": state.run_id, "tool_name": tool_name},
            )
        return

    if tool_name == "create_disposition_draft":
        expected_keys = {"proposed_action", "interpretations", "evidence_references", "abstain"}
        if set(arguments) != expected_keys:
            missing_fields = sorted(expected_keys - set(arguments))
            raise AgentResponseValidationError(
                "invalid_tool_arguments",
                stage="tool_validation",
                diagnostics={
                    "run_id": state.run_id,
                    "tool_name": tool_name,
                    "missing_required_field_count": len(missing_fields),
                    "missing_required_fields": missing_fields,
                    "abstain_present": "abstain" in arguments,
                    "has_unexpected_fields": bool(set(arguments) - expected_keys),
                },
            )
        return


def _validate_and_build_proposal(
    *,
    shipment_id: str,
    metrics: tools.ExcursionMetrics,
    limits: ProductStabilityRule,
    retrieved_chunks: tuple[Any, ...],
    eligible: tuple[Any, ...],
    passage_catalog: dict[str, tuple[dict[str, Any], ...]],
    body: dict[str, Any],
    require_proposed_action: bool,
) -> DispositionProposal:
    """Validate structured model synthesis against Gold metrics and candidate catalog."""
    retrieval_diagnostics = _retrieval_diagnostics(retrieved_chunks, eligible)
    expected_keys = (
        {"proposed_action", "interpretations", "evidence_references", "abstain"}
        if require_proposed_action
        else set(AGENT_RECOMMENDATION_RESPONSE_SCHEMA["required"])
    )
    response_keys = set(body)
    if response_keys != expected_keys:
        raise AgentResponseValidationError(
            "invalid_response_fields",
            diagnostics={
                **retrieval_diagnostics,
                "missing_required_field_count": len(expected_keys - response_keys),
                "has_unexpected_fields": bool(response_keys - expected_keys),
            },
        )

    interpretations = body["interpretations"]
    evidence_references = body["evidence_references"]
    abstain = body["abstain"]
    expected_action = {
        "PASS": "RELEASE",
        "FAIL": "QUARANTINE",
        "NOT_EVALUATED": "QUARANTINE",
    }.get(metrics.product_rule_status)
    reason_rows = (
        metrics.evaluation_reasons or ()
        if metrics.evaluation_reasons_available
        else ()
    )
    response_diagnostics: dict[str, object] = {
        **retrieval_diagnostics,
        "shipment_identity_matches": metrics.shipment_id == shipment_id,
        "gold_status": metrics.product_rule_status,
        "abstain": abstain if isinstance(abstain, bool) else None,
        "evidence_reference_count": (
            len(evidence_references) if isinstance(evidence_references, list) else None
        ),
        "interpretation_count": (
            len(interpretations) if isinstance(interpretations, list) else None
        ),
        "gold_reason_count": len(reason_rows),
        "gold_reasons_available": metrics.evaluation_reasons_available,
        "all_citation_ids_retrieved": False,
        "all_quotes_match_retrieved_text": False,
        "expected_action_for_persisted_status": expected_action,
    }
    if expected_action is None:
        raise AgentResponseValidationError(
            "invalid_persisted_gold_status", diagnostics=response_diagnostics
        )
    if limits.product_id != metrics.product_id or limits.product_name != metrics.product_name:
        raise AgentResponseValidationError(
            "product_limits_identity_mismatch",
            stage="agent_evidence_validation",
            diagnostics={
                **response_diagnostics,
                "product_id_matches_shipment": limits.product_id == metrics.product_id,
                "product_name_matches_shipment": limits.product_name == metrics.product_name,
            },
        )

    if not isinstance(abstain, bool):
        raise AgentResponseValidationError("invalid_abstain", diagnostics=response_diagnostics)
    if not isinstance(interpretations, list):
        raise AgentResponseValidationError(
            "invalid_interpretations", diagnostics=response_diagnostics
        )
    if len(interpretations) > _MAX_INTERPRETATIONS:
        raise AgentResponseValidationError(
            "invalid_interpretation_count", diagnostics=response_diagnostics
        )
    if not isinstance(evidence_references, list):
        raise AgentResponseValidationError(
            "invalid_evidence_references", diagnostics=response_diagnostics
        )
    if len(evidence_references) > _MAX_EVIDENCE_QUOTES:
        raise AgentResponseValidationError(
            "invalid_evidence_reference_count", diagnostics=response_diagnostics
        )
    if abstain:
        if evidence_references or interpretations:
            raise AgentResponseValidationError(
                "invalid_abstention_contract", diagnostics=response_diagnostics
            )
        raise InsufficientEvidenceError(
            "Retrieved evidence did not support a recommendation.",
            failure_code="model_abstained",
            diagnostics=response_diagnostics,
            stage="final_response_validation",
        )

    if require_proposed_action:
        proposed_action = body["proposed_action"]
        if (
            not isinstance(proposed_action, str)
            or proposed_action not in _ALLOWED_PROPOSED_ACTIONS
            or proposed_action != expected_action
        ):
            raise AgentResponseValidationError(
                "invalid_action",
                diagnostics={
                    **response_diagnostics,
                    "proposed_action_type": type(proposed_action).__name__,
                    "proposed_action_is_allowed": (
                        proposed_action in _ALLOWED_PROPOSED_ACTIONS
                        if isinstance(proposed_action, str)
                        else False
                    ),
                    "proposed_action_matches_gold": proposed_action == expected_action,
                },
            )
    action = expected_action

    if not evidence_references:
        raise InsufficientEvidenceError(
            "Retrieved evidence did not support a recommendation.",
            failure_code="no_citation_ids",
            diagnostics=response_diagnostics,
            stage="final_response_validation",
        )
    if not interpretations:
        raise InsufficientEvidenceError(
            "Retrieved evidence did not support an interpretation.",
            failure_code="no_usable_interpretations",
            diagnostics=response_diagnostics,
            stage="final_response_validation",
        )

    all_reason_tokens = _content_tokens(
        " ".join(
            f"{item['code'].replace('_', ' ')} {item['explanation']}"
            for item in reason_rows
        )
    )
    known_products = _known_product_names() | {metrics.product_name}
    by_id = {chunk.citation_id: chunk for chunk in eligible}
    citations_by_id: dict[str, dict[str, Any]] = {}
    evidence_by_citation_id: dict[str, list[dict[str, Any]]] = {}
    seen_candidate_keys: set[tuple[str, int]] = set()
    reference_validation_failures: list[dict[str, object]] = []
    all_citations_retrieved = True
    all_references_valid = True
    for reference_index, evidence in enumerate(evidence_references):
        if (
            not isinstance(evidence, dict)
            or set(evidence) != {"citation_id", "candidate_index"}
            or not isinstance(evidence["citation_id"], str)
            or not evidence["citation_id"]
        ):
            raise AgentResponseValidationError(
                "invalid_evidence_reference", diagnostics=response_diagnostics
            )
        citation_id = evidence["citation_id"]
        candidate_index = evidence["candidate_index"]
        chunk = by_id.get(citation_id)
        candidates = passage_catalog.get(citation_id)
        if chunk is None or candidates is None:
            all_citations_retrieved = False
            all_references_valid = False
            reference_validation_failures.append(
                {
                    "reference_index": reference_index,
                    "citation_id": citation_id,
                    "resolved_chunk_id": None,
                    "candidate_index_type": type(candidate_index).__name__,
                    "failure_category": "citation_chunk_not_found",
                }
            )
            continue
        if type(candidate_index) is not int:
            all_references_valid = False
            reference_validation_failures.append(
                {
                    "reference_index": reference_index,
                    "citation_id": citation_id,
                    "resolved_chunk_id": chunk.chunk_id,
                    "candidate_index_type": type(candidate_index).__name__,
                    "failure_category": "candidate_index_type_invalid",
                }
            )
            continue
        if not 0 <= candidate_index < len(candidates):
            all_references_valid = False
            reference_validation_failures.append(
                {
                    "reference_index": reference_index,
                    "citation_id": citation_id,
                    "resolved_chunk_id": chunk.chunk_id,
                    "candidate_index": candidate_index,
                    "candidate_count": len(candidates),
                    "failure_category": "candidate_index_out_of_bounds",
                }
            )
            continue
        candidate_key = (citation_id, candidate_index)
        if candidate_key in seen_candidate_keys:
            all_references_valid = False
            reference_validation_failures.append(
                {
                    "reference_index": reference_index,
                    "citation_id": citation_id,
                    "resolved_chunk_id": chunk.chunk_id,
                    "candidate_index": candidate_index,
                    "failure_category": "duplicate_evidence_reference",
                }
            )
            continue
        selected_candidate = candidates[candidate_index]
        selected_passage = selected_candidate.get("text")
        provenance_valid = (
            selected_candidate.get("citation_id") == citation_id
            and selected_candidate.get("candidate_index") == candidate_index
            and selected_candidate.get("chunk_id") == chunk.chunk_id
            and selected_candidate.get("source_path") == chunk.source_path
            and selected_candidate.get("source_name") == chunk.source_name
            and selected_candidate.get("section_title") == chunk.section_title
            and isinstance(selected_passage, str)
            and selected_passage in chunk.chunk_text
        )
        if not provenance_valid:
            all_references_valid = False
            reference_validation_failures.append(
                {
                    "reference_index": reference_index,
                    "citation_id": citation_id,
                    "resolved_chunk_id": chunk.chunk_id,
                    "candidate_index": candidate_index,
                    "failure_category": "candidate_provenance_mismatch",
                }
            )
            continue
        if not _is_meaningful_passage(selected_passage):
            all_references_valid = False
            reference_validation_failures.append(
                {
                    "reference_index": reference_index,
                    "citation_id": citation_id,
                    "resolved_chunk_id": chunk.chunk_id,
                    "candidate_index": candidate_index,
                    "extracted_character_length": len(selected_passage),
                    "failure_category": "candidate_evidence_low_quality",
                }
            )
            continue
        if _conflicting_product_names(
            selected_passage, metrics.product_name, known_products
        ):
            all_references_valid = False
            reference_validation_failures.append(
                {
                    "reference_index": reference_index,
                    "citation_id": citation_id,
                    "resolved_chunk_id": chunk.chunk_id,
                    "candidate_index": candidate_index,
                    "failure_category": "conflicting_product_evidence",
                }
            )
            continue
        if not _evidence_has_domain_relevance(selected_passage, all_reason_tokens):
            all_references_valid = False
            reference_validation_failures.append(
                {
                    "reference_index": reference_index,
                    "citation_id": citation_id,
                    "resolved_chunk_id": chunk.chunk_id,
                    "candidate_index": candidate_index,
                    "failure_category": "candidate_evidence_unrelated",
                }
            )
            continue
        seen_candidate_keys.add(candidate_key)
        evidence_item = {
            "citation_id": citation_id,
            "candidate_index": candidate_index,
            "chunk_id": chunk.chunk_id,
            "source_name": chunk.source_name,
            "source_path": chunk.source_path,
            "section_title": chunk.section_title,
            "quote": selected_passage,
        }
        evidence_by_citation_id.setdefault(citation_id, []).append(evidence_item)
        citations_by_id[citation_id] = {
            "citation_id": citation_id,
            "chunk_id": chunk.chunk_id,
            "source_name": chunk.source_name,
            "source_path": chunk.source_path,
            "section_title": chunk.section_title,
        }

    response_diagnostics.update(
        all_citation_ids_retrieved=all_citations_retrieved,
        all_quotes_match_retrieved_text=all_references_valid,
        **(
            {"evidence_reference_failures": reference_validation_failures}
            if reference_validation_failures
            else {}
        ),
    )
    if not all_citations_retrieved:
        raise AgentResponseValidationError("invalid_citation", diagnostics=response_diagnostics)
    if not all_references_valid:
        raise AgentResponseValidationError("unsupported_claim", diagnostics=response_diagnostics)

    available_reason_codes = (
        {item["code"] for item in reason_rows}
        if metrics.evaluation_reasons_available
        else set()
    )
    reason_explanations = {item["code"]: item["explanation"] for item in reason_rows}
    validated_claims: list[dict[str, Any]] = []
    interpreted_reason_codes: set[str] = set()
    referenced_citation_ids: set[str] = set()
    for item in interpretations:
        if (
            not isinstance(item, dict)
            or set(item) != {"gold_reason_code", "text", "citation_ids"}
            or not isinstance(item["gold_reason_code"], str)
            or not item["gold_reason_code"].strip()
            or not isinstance(item["text"], str)
            or not item["text"].strip()
            or not _is_substantive_interpretation(item["text"])
            or not isinstance(item["citation_ids"], list)
            or not item["citation_ids"]
            or len(item["citation_ids"]) > _MAX_EVIDENCE_QUOTES
            or any(not isinstance(cid, str) or not cid for cid in item["citation_ids"])
            or len(set(item["citation_ids"])) != len(item["citation_ids"])
        ):
            raise AgentResponseValidationError(
                "invalid_interpretation", diagnostics=response_diagnostics
            )
        reason_code = item["gold_reason_code"]
        if available_reason_codes:
            if reason_code not in available_reason_codes:
                raise AgentResponseValidationError(
                    "invalid_gold_reason_reference", diagnostics=response_diagnostics
                )
            interpreted_reason_codes.add(reason_code)
        elif reason_code is not None:
            raise AgentResponseValidationError(
                "invalid_gold_reason_reference", diagnostics=response_diagnostics
            )
        missing_citation_ids = [
            cid for cid in item["citation_ids"] if cid not in evidence_by_citation_id
        ]
        if missing_citation_ids:
            raise AgentResponseValidationError(
                "interpretation_citation_without_quote",
                diagnostics={
                    **response_diagnostics,
                    "interpretation_index": len(validated_claims),
                    "gold_reason_code": reason_code,
                    "missing_citation_ids": missing_citation_ids,
                    "missing_citation_count": len(missing_citation_ids),
                },
            )
        selected_quotes = [
            evidence
            for cid in item["citation_ids"]
            for evidence in evidence_by_citation_id[cid]
        ]
        if _conflicting_product_names(item["text"], metrics.product_name, known_products):
            raise AgentResponseValidationError(
                "unsupported_claim",
                diagnostics={
                    **response_diagnostics,
                    "interpretation_index": len(validated_claims),
                    "gold_reason_code": reason_code,
                    "failure_category": "conflicting_product_interpretation",
                },
            )
        if not _interpretation_has_grounded_support(
            item["text"],
            reason_code,
            reason_explanations.get(reason_code, ""),
            selected_quotes,
        ):
            raise AgentResponseValidationError(
                "unsupported_claim",
                diagnostics={
                    **response_diagnostics,
                    "interpretation_index": len(validated_claims),
                    "gold_reason_code": reason_code,
                    "failure_category": "interpretation_evidence_unsupported",
                },
            )
        referenced_citation_ids.update(item["citation_ids"])
        validated_claims.append(
            {
                "claim_text": item["text"],
                "gold_reason_code": reason_code,
                "citations": [citations_by_id[cid] for cid in item["citation_ids"]],
                "evidence_quotes": selected_quotes,
            }
        )

    if available_reason_codes and interpreted_reason_codes != available_reason_codes:
        raise AgentResponseValidationError(
            "gold_reason_coverage_mismatch", diagnostics=response_diagnostics
        )

    unused_citation_ids = sorted(set(evidence_by_citation_id) - referenced_citation_ids)
    if unused_citation_ids:
        raise AgentResponseValidationError(
            "unused_evidence_references",
            diagnostics={
                **response_diagnostics,
                "unused_citation_ids": unused_citation_ids,
                "unused_citation_count": len(unused_citation_ids),
            },
        )

    claim_texts = [item["claim_text"] for item in validated_claims]
    finding_lines = []
    for item in validated_claims:
        reason_code = item["gold_reason_code"]
        reason_text = (
            f"{reason_code}: {reason_explanations[reason_code]}"
            if reason_code is not None
            else "Persisted Gold reason details are unavailable"
        )
        supporting_quotes = " | ".join(
            f'[{quote["citation_id"]}] {quote["quote"]}'
            for quote in item["evidence_quotes"]
        )
        finding_lines.append(
            f"{reason_text}. Interpretation: {item['claim_text']} "
            f"Evidence: {supporting_quotes}"
        )
    findings = "; ".join(finding_lines)
    evidence_interpretation = " ".join(claim_texts)
    gold_reason_summary = (
        "; ".join(f"{item['code']}: {item['explanation']}" for item in reason_rows)
        if metrics.evaluation_reasons_available and reason_rows
        else "structured persisted Gold reason details are unavailable"
    )
    status_reason = {
        "PASS": "the persisted Gold evaluation passed",
        "FAIL": "the persisted Gold evaluation failed",
        "NOT_EVALUATED": "the persisted Gold evaluation could not be completed",
    }[metrics.product_rule_status]
    return DispositionProposal(
        shipment_id=shipment_id,
        gold_status=metrics.product_rule_status,
        pass_fail_explanation=(
            f"Persisted Gold status is {metrics.product_rule_status}: {status_reason}."
        ),
        excursion_findings=findings,
        evidence_interpretation=evidence_interpretation,
        proposed_action=action,
        reasoning=(
            f"Persisted Gold status {metrics.product_rule_status} maps to {action} under "
            f"the project rule. Persisted Gold findings: {gold_reason_summary}. "
            "Non-dispositive evidence interpretation: "
            f"{evidence_interpretation}. "
            "An authorized QA approver must make the final decision."
        ),
        citations=tuple(citations_by_id.values()),
        limitations=("This is a draft and requires authorized QA approval.",),
        factual_claim_count=len(validated_claims),
        factual_claims=tuple(validated_claims),
        evidence_quotes=tuple(
            evidence
            for references in evidence_by_citation_id.values()
            for evidence in references
        ),
    )


def _build_evidence_summary(state: _AgentRunState) -> list[dict[str, Any]]:
    return [
        {
            "citation_id": item.citation_id,
            "chunk_id": item.chunk_id,
            "source_path": item.source_path,
            "source_name": item.source_name,
            "section_title": item.section_title,
            "relevance": item.relevance,
            "candidate_count": len(state.passage_catalog[item.citation_id]),
        }
        for item in state.eligible
    ]


def _build_persisted_trace(
    state: _AgentRunState,
    proposal: DispositionProposal,
    draft_result: dict[str, Any],
) -> dict[str, Any]:
    """Assemble the complete AC-13 audit trace without leaking secrets or raw chunk text."""
    return {
        "run_id": state.run_id,
        "shipment_id": state.shipment_id,
        "actor_user_id": state.actor_user_id,
        "recorded_at": datetime.now(UTC).isoformat(),
        "tool_calls": list(state.tool_calls_trace),
        "sources": _build_evidence_summary(state),
        "gold_evidence_snapshot": state.gold_evidence_snapshot,
        "recommendation": {
            "proposed_action": proposal.proposed_action,
            "gold_status": proposal.gold_status,
            "rationale": proposal.pass_fail_explanation[:500],
            "findings": proposal.excursion_findings[:1200],
            "evidence_interpretation": proposal.evidence_interpretation[:2000],
            "citations": list(proposal.citations),
            "evidence_quotes": list(proposal.evidence_quotes),
            "factual_claims": list(proposal.factual_claims),
        },
        "validation": {
            "response_valid": True,
            "action_policy_match": True,
            "claim_count": proposal.factual_claim_count,
            "all_claims_quote_supported": True,
            "all_claims_have_retrieved_exact_quote": True,
            "all_gold_reason_codes_referenced": True,
            "citation_count": len(proposal.citations),
            "evidence_selection_mode": "candidate_index",
        },
        "draft_creation": draft_result,
    }


def _compact_data_quality_summary(checks: Any) -> dict[str, Any]:
    """Summarize Silver quality checks compactly for model context."""
    items = [item for item in checks if isinstance(item, dict)] if isinstance(checks, list) else []
    gap_checks = [item for item in items if item.get("check_name") == "reading_gap_detection"]
    issues = [
        {
            "check_name": item.get("check_name"),
            "check_status": item.get("check_status"),
            "failed_records_count": item.get("failed_records_count"),
            **(
                {"gap_count": item["gap_count"]}
                if item.get("gap_count") is not None
                else {}
            ),
        }
        for item in items
        if item.get("check_status") in {"FAIL", "WARN"}
    ]
    summary: dict[str, Any] = {
        "total_checks": len(items),
        "failed_count": sum(1 for item in items if item.get("check_status") == "FAIL"),
        "warn_count": sum(1 for item in items if item.get("check_status") == "WARN"),
        "gap_count": gap_checks[-1].get("gap_count") if gap_checks else None,
    }
    if issues:
        summary["issues"] = issues
    return summary


def _execute_get_excursion_metrics(state: _AgentRunState) -> dict[str, Any]:
    try:
        metrics = tools.get_excursion_metrics(state.shipment_id, state.session)
    except (tools.ShipmentNotFoundError, tools.GoldSummaryNotFoundError):
        raise
    except Exception as exc:
        _record_tool_call(
            state,
            tool_name="get_excursion_metrics",
            arguments={"shipment_id": state.shipment_id},
            status="error",
            error={"exception_class": type(exc).__name__},
        )
        raise AnswerGenerationError(
            "Agent evidence collection failed.",
            failure_code="agent_tool_execution_failed",
            diagnostics={
                "stage": "agent_evidence_collection",
                "tool_name": "get_excursion_metrics",
                "exception_class": type(exc).__name__,
            },
        ) from exc

    if metrics.shipment_id != state.shipment_id:
        raise AgentResponseValidationError(
            "shipment_identity_mismatch",
            stage="agent_evidence_validation",
            diagnostics={"shipment_id_matches": False},
        )
    product_id = getattr(metrics, "product_id", None)
    if type(product_id) is not int or not 1 <= product_id <= _MAX_PRODUCT_ID:
        raise AgentResponseValidationError(
            "product_identity_invalid",
            stage="agent_evidence_validation",
            diagnostics={"product_id_type": type(product_id).__name__},
        )
    if not isinstance(metrics.product_name, str) or not metrics.product_name.strip():
        raise AgentResponseValidationError(
            "product_identity_invalid",
            stage="agent_evidence_validation",
            diagnostics={"product_name_valid": False},
        )

    reason_rows = (
        metrics.evaluation_reasons or ()
        if metrics.evaluation_reasons_available
        else ()
    )
    if not metrics.evaluation_reasons_available or not reason_rows:
        raise InsufficientEvidenceError(
            "Persisted Gold evaluation reasons are unavailable for interpretation.",
            failure_code="gold_evaluation_reasons_unavailable",
            diagnostics={
                "gold_reasons_available": metrics.evaluation_reasons_available,
                "gold_reason_count": len(reason_rows),
                "persisted_reason_value_present": metrics.evaluation_reasons is not None,
            },
            stage="agent_evidence_validation",
        )

    if state.limits is not None and (
        state.limits.product_id != metrics.product_id
        or state.limits.product_name != metrics.product_name
    ):
        _record_tool_call(
            state,
            tool_name="get_excursion_metrics",
            arguments={"shipment_id": state.shipment_id},
            status="error",
            error={"failure_code": "product_limits_identity_mismatch"},
        )
        raise AgentResponseValidationError(
            "product_limits_identity_mismatch",
            stage="agent_evidence_validation",
            diagnostics={
                "product_id_matches_shipment": state.limits.product_id == metrics.product_id,
                "product_name_matches_shipment": (
                    state.limits.product_name == metrics.product_name
                ),
            },
        )

    state.metrics = metrics
    gold_metrics_snapshot = _json_value(metrics)
    state.gold_metrics_snapshot = gold_metrics_snapshot
    state.gold_evidence_snapshot = {
        "snapshot_version": 1,
        "captured_at": datetime.now(UTC).isoformat(),
        "metrics": gold_metrics_snapshot,
    }
    reason_codes = sorted({item["code"] for item in reason_rows})
    summary_output = {
        "shipment_id": metrics.shipment_id,
        "product_id": metrics.product_id,
        "product_name": metrics.product_name,
        "product_rule_status": metrics.product_rule_status,
        "excursion_count": metrics.excursion_count,
        "evaluation_reason_codes": reason_codes,
    }
    _record_tool_call(
        state,
        tool_name="get_excursion_metrics",
        arguments={"shipment_id": state.shipment_id},
        status="success",
        output=summary_output,
    )
    model_metrics_payload = {
        key: value
        for key, value in gold_metrics_snapshot.items()
        if key != "data_quality_checks"
    }
    model_metrics_payload["data_quality_summary"] = _compact_data_quality_summary(
        gold_metrics_snapshot.get("data_quality_checks")
    )
    return {
        "shipment_identity": {
            "shipment_id": metrics.shipment_id,
            "product_id": metrics.product_id,
            "product_name": metrics.product_name,
        },
        "persisted_gold_metrics": model_metrics_payload,
        "gold_evaluation_findings": {
            "available": metrics.evaluation_reasons_available,
            "distinct_reason_codes": reason_codes,
            "reasons": [
                {"reason_index": index, **reason}
                for index, reason in enumerate(reason_rows)
            ],
        },
        "mkt_evidence": {
            "mkt_celsius": gold_metrics_snapshot.get("mkt_celsius"),
            "scope": metrics.mkt_scope,
            "scope_available": metrics.mkt_scope_available,
            "informational_only": True,
        },
    }


def _execute_get_product_limits(
    state: _AgentRunState, model_arguments: dict[str, Any]
) -> dict[str, Any]:
    if state.metrics is None:
        _record_tool_call(
            state,
            tool_name="get_product_limits",
            arguments=model_arguments,
            status="rejected",
            error={"failure_code": "missing_excursion_metrics"},
        )
        raise AgentResponseValidationError(
            "missing_excursion_metrics",
            stage="agent_evidence_validation",
            diagnostics={
                "run_id": state.run_id,
                "tool_name": "get_product_limits",
                "metrics_retrieved": False,
            },
        )
    if state.metrics.shipment_id != state.shipment_id:
        _record_tool_call(
            state,
            tool_name="get_product_limits",
            arguments=model_arguments,
            status="rejected",
            error={"failure_code": "shipment_identity_mismatch"},
        )
        raise AgentResponseValidationError(
            "shipment_identity_mismatch",
            stage="agent_evidence_validation",
            diagnostics={
                "run_id": state.run_id,
                "tool_name": "get_product_limits",
                "shipment_id_matches": False,
            },
        )
    product_id = state.metrics.product_id
    if type(product_id) is not int or not 1 <= product_id <= _MAX_PRODUCT_ID:
        raise AgentResponseValidationError(
            "product_identity_invalid",
            stage="agent_evidence_validation",
            diagnostics={"product_id_type": type(product_id).__name__},
        )
    resolved_arguments = {"product_id": product_id}
    try:
        limits = tools.get_product_limits(product_id)
    except Exception as exc:
        _record_tool_call(
            state,
            tool_name="get_product_limits",
            arguments=model_arguments,
            resolved_arguments=resolved_arguments,
            status="error",
            error={"exception_class": type(exc).__name__},
        )
        raise AnswerGenerationError(
            "Agent evidence collection failed.",
            failure_code="agent_tool_execution_failed",
            diagnostics={
                "stage": "agent_evidence_collection",
                "tool_name": "get_product_limits",
                "exception_class": type(exc).__name__,
            },
        ) from exc

    if (
        limits.product_id != state.metrics.product_id
        or limits.product_name != state.metrics.product_name
    ):
        _record_tool_call(
            state,
            tool_name="get_product_limits",
            arguments=model_arguments,
            resolved_arguments=resolved_arguments,
            status="error",
            error={"failure_code": "product_limits_identity_mismatch"},
        )
        raise AgentResponseValidationError(
            "product_limits_identity_mismatch",
            stage="agent_evidence_validation",
            diagnostics={
                "product_id_matches_shipment": limits.product_id == state.metrics.product_id,
                "product_name_matches_shipment": (
                    limits.product_name == state.metrics.product_name
                ),
            },
        )

    state.limits = limits
    limits_payload = _json_value(limits)
    summary_output = {
        "product_id": limits.product_id,
        "product_name": limits.product_name,
        "normal_minimum_c": str(limits.normal_minimum_c.value),
        "normal_maximum_c": str(limits.normal_maximum_c.value),
        "maximum_single_event_minutes": str(limits.maximum_single_event.minutes),
        "maximum_cumulative_minutes": str(limits.maximum_cumulative.minutes),
    }
    _record_tool_call(
        state,
        tool_name="get_product_limits",
        arguments=model_arguments,
        resolved_arguments=resolved_arguments,
        status="success",
        output=summary_output,
    )
    return limits_payload


def _is_chunk_eligible(chunk: Any, metrics: tools.ExcursionMetrics | None) -> bool:
    source_path = chunk.source_path.replace("\\", "/").casefold()
    if source_path.startswith("docs/sop/"):
        return True
    if source_path == "docs/stability/stability-rules-overview.md":
        return True
    if metrics is not None:
        product_path = f"docs/stability/{metrics.product_name}.md".casefold()
        if source_path == product_path:
            return True
    return False


def _execute_search_sop(state: _AgentRunState, query: str) -> dict[str, Any]:
    product_name = state.metrics.product_name if state.metrics is not None else None
    try:
        search = tools.search_sop(
            query,
            state.session,
            settings=state.settings,
            product_name=product_name,
        )
    except Exception as exc:
        _record_tool_call(
            state,
            tool_name="search_sop",
            arguments={"query": query},
            status="error",
            error={"exception_class": type(exc).__name__},
        )
        raise AnswerGenerationError(
            "Agent evidence collection failed.",
            failure_code="agent_tool_execution_failed",
            diagnostics={
                "stage": "agent_evidence_collection",
                "tool_name": "search_sop",
                "exception_class": type(exc).__name__,
            },
        ) from exc

    state.search_sop_called = True
    state.retrieved_chunks.extend(search.chunks)
    for chunk in search.chunks:
        if chunk.chunk_id in state.eligible_by_chunk_id:
            continue
        if _is_chunk_eligible(chunk, state.metrics):
            state.eligible_by_chunk_id[chunk.chunk_id] = chunk

    # Rebuild ordered eligible tuple preserving previously assigned citation IDs
    next_index = len(state.chunk_citation_ids) + 1
    eligible_list: list[Any] = []
    for chunk_id, chunk in state.eligible_by_chunk_id.items():
        if chunk_id in state.chunk_citation_ids:
            citation_id = state.chunk_citation_ids[chunk_id]
            annotated = replace(chunk, citation_id=citation_id)
            eligible_list.append(annotated)
            continue
        provisional_id = f"C{next_index}"
        provisional_chunk = replace(chunk, citation_id=provisional_id)
        candidates = _passage_candidates(provisional_chunk)
        if not candidates:
            continue
        state.chunk_citation_ids[chunk_id] = provisional_id
        state.passage_catalog[provisional_id] = candidates
        eligible_list.append(provisional_chunk)
        next_index += 1

    state.eligible = tuple(eligible_list)
    total_candidates = sum(len(state.passage_catalog[item.citation_id]) for item in state.eligible)
    _record_tool_call(
        state,
        tool_name="search_sop",
        arguments={"query": query},
        status="success",
        output={
            "query": query,
            "retrieved_count": len(search.chunks),
            "eligible_count": len(state.eligible),
            "usable_candidate_count": total_candidates,
            "citation_ids": [item.citation_id for item in state.eligible],
        },
    )
    expected_action = (
        {
            "PASS": "RELEASE",
            "FAIL": "QUARANTINE",
            "NOT_EVALUATED": "QUARANTINE",
        }.get(state.metrics.product_rule_status)
        if state.metrics is not None
        else None
    )
    required_reason_codes = (
        sorted({item["code"] for item in (state.metrics.evaluation_reasons or ())})
        if state.metrics is not None and state.metrics.evaluation_reasons_available
        else []
    )
    result_payload: dict[str, Any] = {
        "query": query,
        "retrieved_count": len(search.chunks),
        "eligible_count": len(state.eligible),
        "usable_candidate_count": total_candidates,
        "eligible_evidence": [
            {
                "citation_id": item.citation_id,
                "chunk_id": item.chunk_id,
                "source_path": item.source_path,
                "source_name": item.source_name,
                "section_title": item.section_title,
                "passage_candidates": [
                    {
                        "citation_id": candidate["citation_id"],
                        "candidate_index": candidate["candidate_index"],
                        "text": candidate["text"],
                    }
                    for candidate in state.passage_catalog[item.citation_id]
                ],
                "relevance": item.relevance,
            }
            for item in state.eligible
        ],
    }
    if state.metrics is not None:
        result_payload["required_gold_context"] = {
            "shipment_id": state.metrics.shipment_id,
            "product_name": state.metrics.product_name,
            "gold_status": state.metrics.product_rule_status,
            "required_proposed_action": expected_action,
            "required_reason_codes": required_reason_codes,
            "available_citation_ids": [item.citation_id for item in state.eligible],
        }
    return result_payload


def _ensure_required_evidence_gathered(
    state: _AgentRunState,
    *,
    trigger: str | None = None,
    turn_index: int | None = None,
    done_reason: str | None = None,
    assistant_content_length: int | None = None,
) -> None:
    """Fail closed if the model attempts completion or draft creation without evidence."""
    trigger_diagnostics: dict[str, object] = {}
    if trigger is not None:
        trigger_diagnostics["trigger"] = trigger
        trigger_diagnostics["empty_tool_calls"] = trigger == "empty_tool_calls"
    if turn_index is not None:
        trigger_diagnostics["turn_index"] = turn_index
    if done_reason is not None or trigger == "empty_tool_calls":
        trigger_diagnostics["done_reason"] = done_reason
    if assistant_content_length is not None:
        trigger_diagnostics["assistant_content_length"] = assistant_content_length
    if state.search_sop_called and not state.eligible_by_chunk_id:
        raise InsufficientEvidenceError(
            "No relevant SOP or stability evidence was retrieved.",
            failure_code="no_eligible_chunks",
            diagnostics={
                **_retrieval_diagnostics(tuple(state.retrieved_chunks), ()),
                **trigger_diagnostics,
                "run_id": state.run_id,
                "search_attempt_count": sum(
                    1 for item in state.tool_calls_trace if item["tool"] == "search_sop"
                ),
            },
        )
    if state.search_sop_called and state.eligible_by_chunk_id and not state.eligible:
        raise InsufficientEvidenceError(
            "Retrieved SOP or stability evidence yielded no usable passage candidates.",
            failure_code="no_passage_candidates",
            diagnostics={
                **_retrieval_diagnostics(
                    tuple(state.retrieved_chunks),
                    tuple(state.eligible_by_chunk_id.values()),
                ),
                **trigger_diagnostics,
                "run_id": state.run_id,
                "search_attempt_count": sum(
                    1 for item in state.tool_calls_trace if item["tool"] == "search_sop"
                ),
            },
        )
    if state.metrics is None or state.limits is None or not state.eligible:
        raise InsufficientEvidenceError(
            "Required Gold metrics, product limits, and SOP evidence were not collected.",
            failure_code="missing_required_evidence",
            diagnostics={
                **trigger_diagnostics,
                "run_id": state.run_id,
                "has_metrics": state.metrics is not None,
                "has_limits": state.limits is not None,
                "eligible_chunk_count": len(state.eligible),
            },
        )


def create_disposition_draft(
    state: _AgentRunState,
    arguments: dict[str, Any],
    *,
    require_proposed_action: bool,
    record_tool_step: bool,
) -> dict[str, Any]:
    """Validate proposal arguments against Gold + candidate catalog and optionally persist."""
    try:
        _ensure_required_evidence_gathered(state, trigger="premature_draft_tool_call")
    except InsufficientEvidenceError as exc:
        if record_tool_step:
            try:
                _record_tool_call(
                    state,
                    tool_name="create_disposition_draft",
                    arguments=arguments,
                    status="rejected",
                    error={"failure_code": exc.failure_code},
                )
            except Exception:
                pass
        raise
    assert state.metrics is not None
    assert state.limits is not None

    try:
        proposal = _validate_and_build_proposal(
            shipment_id=state.shipment_id,
            metrics=state.metrics,
            limits=state.limits,
            retrieved_chunks=tuple(state.retrieved_chunks),
            eligible=state.eligible,
            passage_catalog=state.passage_catalog,
            body=arguments,
            require_proposed_action=require_proposed_action,
        )
    except (AgentResponseValidationError, InsufficientEvidenceError) as exc:
        if record_tool_step:
            _record_tool_call(
                state,
                tool_name="create_disposition_draft",
                arguments=arguments,
                status="error",
                error={"failure_code": exc.failure_code},
            )
        raise

    if state.persist:
        if state.actor_user_id is None:
            raise ValueError("actor_user_id is required when persisting a disposition draft")
        # Record the tool step before serializing the persisted audit trace so the
        # stored trace includes the create_disposition_draft execution record.
        draft_result: dict[str, Any] = {
            "validated": True,
            "persisted": True,
            "status": "PENDING",
        }
        if record_tool_step:
            _record_tool_call(
                state,
                tool_name="create_disposition_draft",
                arguments=arguments,
                status="success",
                output={
                    "proposed_action": proposal.proposed_action,
                    "gold_status": proposal.gold_status,
                    "validated": True,
                    "persisted": True,
                },
            )
        persisted_trace = _build_persisted_trace(state, proposal, draft_result)
        agent_rec = AgentRecommendation(
            recommended_action=proposal.proposed_action,
            reasoning=proposal.reasoning,
            product_rule_status=proposal.gold_status,
            trace=persisted_trace,
        )
        result = create_recommendation(
            state.session,
            state.shipment_id,
            state.actor_user_id,
            agent_proposal=agent_rec,
        )
        disposition = getattr(result, "disposition", None)
        disposition_id = getattr(disposition, "disposition_id", None)
        disposition_status = getattr(disposition, "status", "PENDING")
        recommended_action = getattr(
            disposition, "recommended_action", proposal.proposed_action
        )
        draft_result.update(
            disposition_id=disposition_id,
            created=result.created,
            status=disposition_status,
            validated=True,
        )
        state.persistence_result = result
        state.final_proposal = proposal
        state.final_trace = {
            "run_id": state.run_id,
            "tool_calls": list(state.tool_calls_trace),
            "evidence": _build_evidence_summary(state),
            "gold_evidence_snapshot": state.gold_evidence_snapshot,
            "recommendation": _json_value(proposal),
            "draft_creation": draft_result,
        }
        return {
            "disposition_id": disposition_id,
            "created": result.created,
            "status": disposition_status,
            "recommended_action": recommended_action,
            "gold_status": proposal.gold_status,
        }

    draft_result = {"validated": True, "persisted": False, "status": "PROPOSAL_ONLY"}
    if record_tool_step:
        _record_tool_call(
            state,
            tool_name="create_disposition_draft",
            arguments=arguments,
            status="success",
            output={
                "proposed_action": proposal.proposed_action,
                "gold_status": proposal.gold_status,
                "validated": True,
                "persisted": False,
            },
        )
    state.final_proposal = proposal
    state.final_trace = {
        "run_id": state.run_id,
        "tool_calls": list(state.tool_calls_trace),
        "evidence": _build_evidence_summary(state),
        "gold_evidence_snapshot": state.gold_evidence_snapshot,
        "recommendation": _json_value(proposal),
        "draft_creation": draft_result,
    }
    return {
        "validated": True,
        "persisted": False,
        "proposed_action": proposal.proposed_action,
        "gold_status": proposal.gold_status,
    }


def _execute_tool_call(
    state: _AgentRunState,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    if tool_name == "get_excursion_metrics":
        return _execute_get_excursion_metrics(state)
    if tool_name == "get_product_limits":
        return _execute_get_product_limits(state, arguments)
    if tool_name == "search_sop":
        return _execute_search_sop(state, arguments["query"])
    if tool_name == "create_disposition_draft":
        return create_disposition_draft(
            state,
            arguments,
            require_proposed_action=True,
            record_tool_step=True,
        )
    raise AgentResponseValidationError(
        "unknown_tool",
        stage="tool_validation",
        diagnostics={"run_id": state.run_id, "tool_name": tool_name},
    )


def _agent_system_prompt(shipment_id: str) -> str:
    return (
        "You are the ColdChain Sentinel Disposition Agent. Python owns persisted Gold "
        "calculations, validation, persistence, and mandatory human QA approval. Gather "
        f"evidence for shipment '{shipment_id}' one step at a time:\n"
        f"1. Start by calling get_excursion_metrics({{\"shipment_id\": \"{shipment_id}\"}}).\n"
        f"2. After metrics succeed, call get_product_limits({{\"shipment_id\": \"{shipment_id}\"}}).\n"
        "3. After limits succeed, call search_sop with a non-empty descriptive query using "
        "product_name, limits, and Gold product_rule_status/reason codes.\n"
        "4. Only after steps 1-3 succeed, call create_disposition_draft with all four "
        "required fields: proposed_action (PASS->RELEASE, FAIL->QUARANTINE, "
        "NOT_EVALUATED->QUARANTINE matching required_gold_context), abstain (always "
        "present as a genuine JSON boolean: false when supporting evidence exists for a "
        "draft, true only when genuinely abstaining), non-empty evidence_references array "
        "(actual available_citation_ids C1, C2, ... and zero-based integer candidate_index "
        "values from passage_candidates), and non-empty interpretations array covering all "
        "required_reason_codes.\n"
        "Rules: MKT is informational only; cover all required_reason_codes; use genuine "
        "JSON booleans and arrays (never quoted strings or null); never use placeholders; "
        "never generate character offsets or paraphrased evidence quotations; never "
        "repeat identical calls."
    )


def _run_disposition_agent(
    shipment_id: str,
    session: Session,
    *,
    settings: IngestionSettings | None = None,
    chat_client: OllamaChatClient | None = None,
    persist: bool = False,
    actor_user_id: int | None = None,
    max_tool_steps: int = _MAX_TOOL_CALL_STEPS,
    max_workflow_seconds: float | None = None,
) -> _AgentRunState:
    """Run the bounded model-driven tool-calling workflow for a shipment."""
    active = settings or load_ingestion_settings()
    if chat_client is None:
        chat_client = OllamaChatClient(active)
    timeout_limit = (
        active.chat_timeout_seconds
        if max_workflow_seconds is None
        else max_workflow_seconds
    )
    if not math.isfinite(timeout_limit) or timeout_limit <= 0:
        raise ValueError("max_workflow_seconds must be a finite positive number")
    if max_tool_steps < 1:
        raise ValueError("max_tool_steps must be at least 1")

    state = _AgentRunState(
        run_id=f"agent-run-{uuid4().hex}",
        shipment_id=shipment_id,
        session=session,
        settings=active,
        persist=persist,
        actor_user_id=actor_user_id,
        started_at=time.monotonic(),
        workflow_timeout_seconds=float(timeout_limit),
        max_tool_steps=max_tool_steps,
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _agent_system_prompt(shipment_id)},
        {
            "role": "user",
            "content": (
                f"Review shipment '{shipment_id}' and prepare a pending disposition draft. "
                f"Start with the first step now: call get_excursion_metrics with "
                f"{{\"shipment_id\": \"{shipment_id}\"}}. Do not reply with plain text "
                "after a tool result; proceed sequentially through get_product_limits, "
                "search_sop, and create_disposition_draft."
            ),
        },
    ]

    try:
        for _turn_index in range(_MAX_MODEL_TURNS):
            remaining = _remaining_workflow_seconds(state)
            try:
                turn = _invoke_tool_turn(
                    chat_client,
                    messages,
                    AGENT_TOOL_DEFINITIONS,
                    timeout_seconds=remaining,
                )
            except AnswerGenerationError:
                raise
            except Exception as exc:
                raise AnswerGenerationError(
                    "Agent tool selection failed.",
                    failure_code="agent_tool_selection_failed",
                    diagnostics={
                        "stage": "ollama_tool_selection",
                        "run_id": state.run_id,
                        "exception_class": type(exc).__name__,
                    },
                ) from exc

            if (
                turn is None
                or not hasattr(turn, "assistant_message")
                or not hasattr(turn, "tool_calls")
                or not isinstance(turn.assistant_message, dict)
                or not isinstance(turn.tool_calls, (tuple, list))
            ):
                raise AgentResponseValidationError(
                    "invalid_tool_turn_response",
                    stage="ollama_tool_selection",
                    diagnostics={"run_id": state.run_id},
                )

            messages.append(turn.assistant_message)

            if not turn.tool_calls:
                raw_content = turn.assistant_message.get("content")
                assistant_content_length = (
                    len(raw_content) if isinstance(raw_content, str) else 0
                )
                raw_done_reason = getattr(turn, "done_reason", None)
                done_reason = (
                    raw_done_reason.strip()
                    if isinstance(raw_done_reason, str) and raw_done_reason.strip()
                    else None
                )
                # Plain-text or empty tool_calls responses must never create or persist a draft.
                _ensure_required_evidence_gathered(
                    state,
                    trigger="empty_tool_calls",
                    turn_index=_turn_index,
                    done_reason=done_reason,
                    assistant_content_length=assistant_content_length,
                )
                raise AgentResponseValidationError(
                    "missing_draft_tool_call",
                    stage="tool_loop_control",
                    diagnostics={
                        **_retrieval_diagnostics(
                            tuple(state.retrieved_chunks), state.eligible
                        ),
                        "run_id": state.run_id,
                        "trigger": "empty_tool_calls",
                        "empty_tool_calls": True,
                        "turn_index": _turn_index,
                        "done_reason": done_reason,
                        "assistant_content_length": assistant_content_length,
                    },
                )

            for call in turn.tool_calls:
                _remaining_workflow_seconds(state)
                if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                    raise AgentResponseValidationError(
                        "malformed_tool_call",
                        stage="tool_validation",
                        diagnostics={"run_id": state.run_id},
                    )
                function = call["function"]
                tool_name = function.get("name")
                arguments = function.get("arguments")
                if not isinstance(tool_name, str) or not tool_name:
                    raise AgentResponseValidationError(
                        "malformed_tool_call",
                        stage="tool_validation",
                        diagnostics={"run_id": state.run_id},
                    )

                state.step_count += 1
                if state.step_count > state.max_tool_steps:
                    raise AgentResponseValidationError(
                        "max_tool_steps_exceeded",
                        stage="tool_loop_control",
                        diagnostics={
                            "run_id": state.run_id,
                            "max_tool_steps": state.max_tool_steps,
                            "tool_calls_attempted": state.step_count,
                            "last_tool_name": tool_name,
                        },
                    )

                if tool_name not in _ALLOWED_TOOL_NAMES:
                    _record_tool_call(
                        state,
                        tool_name=tool_name,
                        arguments=arguments if isinstance(arguments, dict) else None,
                        status="rejected",
                        error={"failure_code": "unknown_tool"},
                    )
                    raise AgentResponseValidationError(
                        "unknown_tool",
                        stage="tool_validation",
                        diagnostics={
                            "run_id": state.run_id,
                            "tool_name": tool_name,
                        },
                    )

                try:
                    _validate_tool_arguments(tool_name, arguments, state)
                except AgentResponseValidationError as exc:
                    _record_tool_call(
                        state,
                        tool_name=tool_name,
                        arguments=arguments if isinstance(arguments, dict) else None,
                        status="rejected",
                        error={"failure_code": exc.failure_code},
                    )
                    raise

                assert isinstance(arguments, dict)
                canonical_key = (
                    tool_name,
                    _canonical_tool_arguments(tool_name, arguments),
                )
                if canonical_key in state.seen_calls:
                    _record_tool_call(
                        state,
                        tool_name=tool_name,
                        arguments=arguments,
                        status="rejected",
                        error={"failure_code": "repeated_tool_call"},
                    )
                    raise AgentResponseValidationError(
                        "repeated_tool_call",
                        stage="tool_loop_control",
                        diagnostics={
                            "run_id": state.run_id,
                            "tool_name": tool_name,
                            "call_number": state.step_count,
                            "previous_call_number": state.seen_calls[canonical_key],
                            "arguments_match_previous": True,
                        },
                    )
                state.seen_calls[canonical_key] = state.step_count

                tool_output = _execute_tool_call(state, tool_name, arguments)
                messages.append(
                    {
                        "role": "tool",
                        "tool_name": tool_name,
                        "content": json.dumps(
                            tool_output,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            default=str,
                        ),
                    }
                )
                if state.final_proposal is not None:
                    return state

        raise AgentResponseValidationError(
            "max_tool_steps_exceeded",
            stage="tool_loop_control",
            diagnostics={
                "run_id": state.run_id,
                "max_model_turns": _MAX_MODEL_TURNS,
                "tool_calls_completed": len(state.tool_calls_trace),
            },
        )
    except (
        InsufficientEvidenceError,
        AgentResponseValidationError,
        AnswerGenerationError,
    ) as exc:
        failed_trace = _attach_failed_run_diagnostics(state, exc)
        if state.persist:
            record_failed_agent_run(
                state.session,
                shipment_id=state.shipment_id,
                actor_user_id=state.actor_user_id,
                failure_code=failed_trace["failure_code"],
                stage=str(failed_trace["stage"]),
                trace=failed_trace,
            )
        raise


def generate_disposition_proposal(
    shipment_id: str,
    session: Session,
    *,
    settings: IngestionSettings | None = None,
    chat_client: OllamaChatClient | None = None,
    max_tool_steps: int = _MAX_TOOL_CALL_STEPS,
    max_workflow_seconds: float | None = None,
) -> tuple[DispositionProposal, dict[str, Any]]:
    """Run the model-driven tool workflow and return a validated proposal and trace."""
    state = _run_disposition_agent(
        shipment_id,
        session,
        settings=settings,
        chat_client=chat_client,
        persist=False,
        max_tool_steps=max_tool_steps,
        max_workflow_seconds=max_workflow_seconds,
    )
    assert state.final_proposal is not None
    assert state.final_trace is not None
    return state.final_proposal, state.final_trace


def create_agent_recommendation(
    shipment_id: str,
    session: Session,
    actor_user_id: int,
    *,
    settings: IngestionSettings | None = None,
    chat_client: OllamaChatClient | None = None,
    max_tool_steps: int = _MAX_TOOL_CALL_STEPS,
    max_workflow_seconds: float | None = None,
) -> RecommendationResult:
    """Run the model-driven tool workflow and persist a validated pending draft."""
    state = _run_disposition_agent(
        shipment_id,
        session,
        settings=settings,
        chat_client=chat_client,
        persist=True,
        actor_user_id=actor_user_id,
        max_tool_steps=max_tool_steps,
        max_workflow_seconds=max_workflow_seconds,
    )
    assert state.persistence_result is not None
    return state.persistence_result


def get_disposition_agent_trace(session: Session, disposition_id: int) -> dict[str, Any] | None:
    """Fetch the persisted trace from the existing draft audit event."""
    row = session.scalar(
        select(AuditLog)
        .where(
            AuditLog.entity_type == "disposition",
            AuditLog.entity_id == str(disposition_id),
            AuditLog.action == "DISPOSITION_DRAFT_CREATED",
        )
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    return row.details.get("agent_trace") if row else None
