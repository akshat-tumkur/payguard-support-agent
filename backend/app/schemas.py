import re
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

ORDER_REFERENCE = re.compile(r"\border-[a-z0-9]+(?:-[a-z0-9]+)*\b")
DISPUTE_REFERENCE = re.compile(r"\bcase-[a-z0-9]+(?:-[a-z0-9]+)*\b")
CHECKOUT_REFERENCE = re.compile(r"\b(?:fixture|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\b")
MAX_REFUND_CENTS = 100_000


class ActionType(str, Enum):
    CHECKOUT_CREATE = "checkout_create"
    CHECKOUT_STATUS = "checkout_status"
    PAYMENT_STATUS = "payment_status"
    SUBSCRIPTION_STATUS = "subscription_status"
    SUBSCRIPTION_CHANGE = "subscription_change"
    DISPUTE_STATUS = "dispute_status"
    DISPUTE_ESCALATE = "dispute_escalate"
    REFUND = "refund"


class SubscriptionPlan(str, Enum):
    STARTER = "Starter"
    PRO = "Pro"


class SupportMessage(BaseModel):
    customer_id: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=2000)


class ProposedAction(BaseModel):
    action_type: ActionType
    customer_id: str
    reference_id: str | None = None
    amount_cents: int | None = Field(default=None, strict=True, ge=1, le=MAX_REFUND_CENTS)
    target_plan: SubscriptionPlan | None = None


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


class RejectionRequest(ApprovalRequest):
    decision_note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] = Field(...)


class ReviewCase(BaseModel):
    case_id: str
    status: str
    action: ProposedAction
    policy_reason: str | None
    source_message: str | None
    requested_at: str | None

