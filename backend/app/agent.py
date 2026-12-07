import json
import re
from decimal import Decimal
from uuid import uuid4

from app import audit, mock_provider
from app.policy import check_action
from app.schemas import (
    DISPUTE_REFERENCE,
    MAX_REFUND_CENTS,
    ORDER_REFERENCE,
    ActionType,
    ProposedAction,
    SubscriptionPlan,
    SupportMessage,
    SupportResponse,
)

USD_AMOUNT = re.compile(r"(?<![\w$+-])\$\s*([0-9]{1,4}(?:\.[0-9]{1,2})?)(?!\w|[.,][0-9])")


def refund_amount_cents(text: str) -> int | None:
    matches = USD_AMOUNT.findall(text)
    if text.count("$") != 1 or len(matches) != 1 or re.search(r"[+-]\s*\$", text):
        return None
    cents = int(Decimal(matches[0]) * 100)
    return cents if 1 <= cents <= MAX_REFUND_CENTS else None


def propose_action(request: SupportMessage) -> ProposedAction | None:
    """Small deterministic intent parser; a future LLM may propose typed actions here."""
    text = request.message.lower()
    has_subscription = bool(re.search(r"\bsubscription\b", text))
    has_dispute = bool(re.search(r"\bdispute\b", text))
    has_refund = bool(re.search(r"\brefund\b", text))
    if sum((has_subscription, has_dispute, has_refund)) != 1:
        return None
    if has_subscription:
        if re.search(r"\b(?:change|switch|upgrade|downgrade)\b", text):
            targets = re.findall(r"\bto\s+(?:the\s+)?(starter|pro)\b", text)
            mentioned_plans = set(re.findall(r"\b(?:starter|pro)\b", text))
            target_plan = SubscriptionPlan(targets[0].title()) if len(targets) == 1 and len(mentioned_plans) == 1 else None
            return ProposedAction(
                action_type=ActionType.SUBSCRIPTION_CHANGE,
                customer_id=request.customer_id,
                target_plan=target_plan,
            )
        if re.search(r"\b(?:status|active|renew\w*)\b", text):
            return ProposedAction(action_type=ActionType.SUBSCRIPTION_STATUS, customer_id=request.customer_id)
    if has_dispute:
        references = DISPUTE_REFERENCE.findall(text)
        reference = references[0] if len(references) == 1 else None
        return ProposedAction(action_type=ActionType.DISPUTE_STATUS, customer_id=request.customer_id, reference_id=reference)
    if has_refund:
        references = ORDER_REFERENCE.findall(text)
        return ProposedAction(
            action_type=ActionType.REFUND,
            customer_id=request.customer_id,
            reference_id=references[0] if len(references) == 1 else None,
            amount_cents=refund_amount_cents(text),
        )
    return None


def handle_message(request: SupportMessage, case_id: str | None = None) -> SupportResponse:
    case_id = case_id or str(uuid4())
    audit.record(case_id, "message_received", {"customer_id": request.customer_id, "message": request.message})
    action = propose_action(request)
    if action is None:
        audit.record(case_id, "no_supported_intent", {})
        return SupportResponse(
            case_id=case_id,
            status="needs_clarification",
            message="Ask about a subscription or dispute, request a subscription change, or request a refund. Please choose one action.",
        )

    decision = check_action(action)
    audit.record(case_id, "policy_checked", {"action": action.model_dump(mode="json"), "decision": decision.__dict__})
    if not decision.allowed:
        return SupportResponse(case_id=case_id, status="blocked", message=decision.reason, action=action, policy_reason=decision.reason)

    if decision.requires_approval:
        audit.create_approval(case_id, action.model_dump(mode="json"), decision.reason)
        return SupportResponse(
            case_id=case_id,
            status="pending_approval",
            message="A human reviewer must approve this request before the simulated action runs.",
            action=action,
            policy_reason=decision.reason,
        )

    with audit.read_connection() as db:
        result = mock_provider.run_read_only(db, action.action_type.value, action.customer_id, action.reference_id)
    audit.record(case_id, "mock_tool_executed", {"action": action.model_dump(mode="json"), "result": result})
    return SupportResponse(
        case_id=case_id,
        status="completed",
        message="Here is the result from the mock payment system.",
        action=action,
        policy_reason=decision.reason,
        result=result,
    )


def review_action(case_id: str, reviewer: str, decision_note: str, *, approved: bool) -> dict:
    with audit.approval_transaction() as db:
        approval = audit.get_approval(db, case_id)
        if approval is None:
            return {"status": "not_found", "message": "No approval request exists for this case."}
        if approval["status"] != "pending":
            if audit.reviewer_approved(db, case_id) != approved:
                return {"status": "decision_conflict", "message": "This case already has a different reviewer decision."}
            return audit.approval_response(db, case_id, approval["status"])

        audit.insert_event(db, case_id, "human_approval_recorded", {
            "reviewer": reviewer, "note": decision_note, "approved": approved,
        })
        if not approved:
            response = {"status": "rejected", "message": "Rejected by reviewer."}
            audit.finish_approval(db, case_id, response)
            return response

        action = ProposedAction.model_validate(json.loads(approval["action_json"]))
        decision = check_action(action)
        if not decision.allowed or not decision.requires_approval:
            response = {"status": "rejected", "message": "Policy did not permit this action."}
            audit.insert_event(db, case_id, "mock_tool_blocked", {"reason": decision.reason})
        elif action.action_type == ActionType.SUBSCRIPTION_CHANGE and action.target_plan is not None:
            result = mock_provider.change_subscription(db, action.customer_id, action.target_plan)
            status = "rejected" if result["status"] == "rejected" else "approved"
            response = {"status": status, "result": result}
            audit.insert_event(db, case_id, "mock_subscription_change_result", {"result": result})
        elif action.action_type == ActionType.REFUND:
            result = mock_provider.execute_refund(db, action.reference_id or "", action.amount_cents or 0, action.customer_id)
            status = "approved" if result["status"] == "simulated_refund_complete" else "rejected"
            response = {"status": status, "result": result}
            audit.insert_event(db, case_id, "mock_refund_result", {"result": result})
        else:
            response = {"status": "rejected", "message": "This action cannot be executed through approvals."}
            audit.insert_event(db, case_id, "mock_tool_blocked", {"reason": response["message"]})

        audit.finish_approval(db, case_id, response)
        return response
