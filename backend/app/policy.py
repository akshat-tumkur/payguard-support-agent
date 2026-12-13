from dataclasses import dataclass

from app.schemas import CHECKOUT_REFERENCE, DISPUTE_REFERENCE, ORDER_REFERENCE, ActionType, ProposedAction


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_approval: bool
    reason: str


def check_action(action: ProposedAction) -> PolicyDecision:
    """Policy is deterministic application code, never a model decision."""
    if action.action_type == ActionType.CHECKOUT_CREATE:
        if action.amount_cents != 2500 or action.customer_id != "demo-customer":
            return PolicyDecision(False, False, "Only a ₹25 checkout for the demo customer is supported.")
        return PolicyDecision(True, True, "Creating a test checkout requires reviewer approval.")

    if action.action_type in {ActionType.CHECKOUT_STATUS, ActionType.PAYMENT_STATUS}:
        if not CHECKOUT_REFERENCE.fullmatch(action.reference_id or ""):
            return PolicyDecision(False, False, "Supply an approved checkout case ID or the configured fixture alias.")
        return PolicyDecision(True, False, "Read-only checkout lookup is allowed.")

    if action.action_type == ActionType.SUBSCRIPTION_STATUS:
        return PolicyDecision(True, False, "Read-only lookup is allowed.")

    if action.action_type == ActionType.SUBSCRIPTION_CHANGE:
        if action.target_plan is None:
            return PolicyDecision(False, False, "Choose one subscription plan: Starter or Pro.")
        return PolicyDecision(True, True, "Subscription changes require human approval.")

    if action.action_type in {ActionType.DISPUTE_STATUS, ActionType.DISPUTE_ESCALATE}:
        if not DISPUTE_REFERENCE.fullmatch(action.reference_id or ""):
            return PolicyDecision(False, False, "Provide one dispute reference, such as case-demo-01.")
        if action.action_type == ActionType.DISPUTE_ESCALATE:
            return PolicyDecision(True, True, "Escalating a dispute to specialist review requires approval.")
        return PolicyDecision(True, False, "Read-only lookup is allowed.")

    if action.action_type == ActionType.REFUND:
        if not ORDER_REFERENCE.fullmatch(action.reference_id or "") or action.amount_cents is None:
            return PolicyDecision(False, False, "Provide one order reference and one USD amount between $0.01 and $1,000.00.")
        return PolicyDecision(True, True, "Refunds always require human approval in this prototype.")

    return PolicyDecision(False, False, "This action is not on the supported tool allowlist.")
