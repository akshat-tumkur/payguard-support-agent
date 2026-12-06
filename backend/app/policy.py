from dataclasses import dataclass

from app.schemas import DISPUTE_REFERENCE, ORDER_REFERENCE, ActionType, ProposedAction


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_approval: bool
    reason: str


def check_action(action: ProposedAction) -> PolicyDecision:
    """Policy is deterministic application code, never a model decision."""
    if action.action_type == ActionType.SUBSCRIPTION_STATUS:
        return PolicyDecision(True, False, "Read-only lookup is allowed.")

    if action.action_type == ActionType.SUBSCRIPTION_CHANGE:
        if action.target_plan is None:
            return PolicyDecision(False, False, "Choose one subscription plan: Starter or Pro.")
        return PolicyDecision(True, True, "Subscription changes require human approval.")

    if action.action_type == ActionType.DISPUTE_STATUS:
        if not DISPUTE_REFERENCE.fullmatch(action.reference_id or ""):
            return PolicyDecision(False, False, "Provide one dispute reference, such as case-demo-01.")
        return PolicyDecision(True, False, "Read-only lookup is allowed.")

    if action.action_type == ActionType.REFUND:
        if not ORDER_REFERENCE.fullmatch(action.reference_id or "") or action.amount_cents is None:
            return PolicyDecision(False, False, "Provide one order reference and one USD amount between $0.01 and $1,000.00.")
        return PolicyDecision(True, True, "Refunds always require human approval in this prototype.")

    return PolicyDecision(False, False, "This action is not on the supported tool allowlist.")
