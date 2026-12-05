from enum import Enum

from pydantic import BaseModel, Field


class ActionType(str, Enum):
    SUBSCRIPTION_STATUS = "subscription_status"
    DISPUTE_STATUS = "dispute_status"
    REFUND = "refund"


class SupportMessage(BaseModel):
    customer_id: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=2000)


class ProposedAction(BaseModel):
    action_type: ActionType
    customer_id: str
    reference_id: str | None = None
    amount_cents: int | None = Field(default=None, ge=1, le=100_000)


class SupportResponse(BaseModel):
    case_id: str
    status: str
    message: str
    action: ProposedAction | None = None
    policy_reason: str | None = None
    result: dict | None = None


class ApprovalRequest(BaseModel):
    reviewer: str = Field(min_length=1, max_length=80)
    decision_note: str = Field(default="", max_length=500)

