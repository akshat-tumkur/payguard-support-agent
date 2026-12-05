from dataclasses import dataclass

from app.schemas import ActionType, ProposedAction


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_approval: bool
    reason: str


def check_action(action: ProposedAction) -> PolicyDecision:
    """Policy is deterministic application code, never a model decision."""
    if action.action_type in {
        ActionType.SUBSCRIPTION_STATUS,
        ActionType.DISPUTE_STATUS,
    }:
        return PolicyDecision(True, False, "Read-only lookup is allowed.")

    if action.action_type == ActionType.REFUND:
        if action.amount_cents is None or action.reference_id is None:
            return PolicyDecision(False, False, "A refund needs an order reference and amount.")
        return PolicyDecision(True, True, "Refunds always require human approval in this prototype.")

    return PolicyDecision(False, False, "This action is not on the supported tool allowlist.")
