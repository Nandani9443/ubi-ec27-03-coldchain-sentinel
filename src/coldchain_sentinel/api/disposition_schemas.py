"""Request and response schemas for deterministic QA disposition workflow."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DispositionAction(StrEnum):
    RELEASE = "RELEASE"
    QUARANTINE = "QUARANTINE"
    REJECT = "REJECT"


class ApprovalDecision(StrEnum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"


class DispositionStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ApprovalDecision
    final_action: DispositionAction | None = None
    comments: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def validate_final_action(self) -> ApprovalRequest:
        if self.decision is ApprovalDecision.APPROVE and self.final_action is None:
            raise ValueError("final_action is required when decision is APPROVE")
        if self.decision is ApprovalDecision.REJECT and self.final_action is not None:
            raise ValueError("final_action must be omitted when decision is REJECT")
        return self


class DispositionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    disposition_id: int
    shipment_id: str
    recommended_action: DispositionAction
    reasoning: str
    status: DispositionStatus
    created_at: datetime


class ApprovalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    approval_id: int
    disposition_id: int
    approver_id: int
    decision: ApprovalDecision
    final_action: DispositionAction | None
    comments: str | None
    decided_at: datetime


class DispositionApprovalResponse(BaseModel):
    disposition: DispositionResponse
    approval: ApprovalResponse


class AgentTraceToolCall(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sequence_number: int
    tool: str
    arguments: dict[str, Any] | None = None
    status: str
    output: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class AgentTraceCitation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    citation_id: str
    chunk_id: int | None = None
    source_name: str | None = None
    source_path: str | None = None
    section_title: str | None = None


class AgentTraceEvidenceQuote(BaseModel):
    model_config = ConfigDict(extra="ignore")

    citation_id: str
    candidate_index: int | None = None
    chunk_id: int | None = None
    source_name: str | None = None
    source_path: str | None = None
    section_title: str | None = None
    quote: str


class AgentTraceRecommendation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    proposed_action: DispositionAction | None = None
    gold_status: str | None = None
    rationale: str | None = None
    findings: str | None = None
    evidence_interpretation: str | None = None
    citations: list[AgentTraceCitation] = Field(default_factory=list)
    evidence_quotes: list[AgentTraceEvidenceQuote] = Field(default_factory=list)


class DispositionAgentTraceResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    disposition_id: int
    available: bool
    run_id: str | None = None
    shipment_id: str | None = None
    recorded_at: datetime | str | None = None
    tool_calls: list[AgentTraceToolCall] = Field(default_factory=list)
    recommendation: AgentTraceRecommendation | None = None
    validation: dict[str, Any] | None = None
    draft_creation: dict[str, Any] | None = None
