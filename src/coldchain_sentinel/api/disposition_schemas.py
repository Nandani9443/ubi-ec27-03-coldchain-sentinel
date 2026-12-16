"""Request and response schemas for deterministic QA disposition workflow."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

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
