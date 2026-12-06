import json
import re
from uuid import uuid4

from app import audit, mock_provider
from app.policy import check_action
from app.schemas import ActionType, ProposedAction, SupportMessage, SupportResponse


def propose_action(request: SupportMessage) -> ProposedAction | None:
    """Small deterministic intent parser; a future LLM may propose typed actions here."""
    text = request.message.lower()
    if "subscription" in text and any(word in text for word in ("status", "active", "renew")):
        return ProposedAction(action_type=ActionType.SUBSCRIPTION_STATUS, customer_id=request.customer_id)
    if "dispute" in text:
        match = re.search(r"case[- ]?[a-z0-9-]+", text, flags=re.IGNORECASE)
        reference = match.group(0).replace(" ", "-") if match else "case-demo-01"
        return ProposedAction(action_type=ActionType.DISPUTE_STATUS, customer_id=request.customer_id, reference_id=reference)
    if "refund" in text:
        order_match = re.search(r"order[- ]?[a-z0-9-]+", text, flags=re.IGNORECASE)
        amount_match = re.search(r"\$\s*(\d+(?:\.\d{1,2})?)", text)
        order_id = order_match.group(0).replace(" ", "-") if order_match else None
        amount_cents = round(float(amount_match.group(1)) * 100) if amount_match else None
        return ProposedAction(
            action_type=ActionType.REFUND,
            customer_id=request.customer_id,
            reference_id=order_id,
            amount_cents=amount_cents,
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
            message="I can check subscription status, check dispute status, or prepare a refund request. What would you like help with?",
        )

    decision = check_action(action)
    audit.record(case_id, "policy_checked", {"action": action.model_dump(mode="json"), "decision": decision.__dict__})
    if not decision.allowed:
        return SupportResponse(case_id=case_id, status="blocked", message=decision.reason, action=action, policy_reason=decision.reason)

    if decision.requires_approval:
        audit.create_approval(case_id, action.model_dump(mode="json"))
        audit.record(case_id, "approval_requested", {"reason": decision.reason})
        return SupportResponse(
            case_id=case_id,
            status="pending_approval",
            message="I prepared the refund request. A human reviewer must approve it before the mock action runs.",
            action=action,
            policy_reason=decision.reason,
        )

    result = mock_provider.run_read_only(action.action_type.value, action.customer_id, action.reference_id)
    audit.record(case_id, "mock_tool_executed", {"action": action.model_dump(mode="json"), "result": result})
    return SupportResponse(
        case_id=case_id,
        status="completed",
        message="Here is the result from the mock payment system.",
        action=action,
        policy_reason=decision.reason,
        result=result,
    )


def approve_refund(case_id: str, reviewer: str, decision_note: str) -> dict:
    with audit.approval_transaction() as db:
        approval = audit.get_approval(db, case_id)
        if approval is None:
            return {"status": "not_found", "message": "No approval request exists for this case."}
        if approval["status"] != "pending":
            return audit.approval_response(db, case_id, approval["status"])

        action = ProposedAction.model_validate(json.loads(approval["action_json"]))
        decision = check_action(action)
        audit.insert_event(db, case_id, "human_approval_recorded", {
            "reviewer": reviewer, "note": decision_note, "approved": True,
        })
        if not decision.allowed or not decision.requires_approval:
            response = {"status": "rejected", "message": "Policy did not permit this action."}
            audit.insert_event(db, case_id, "mock_tool_blocked", {"reason": decision.reason})
        else:
            result = mock_provider.execute_refund(db, action.reference_id or "", action.amount_cents or 0, action.customer_id)
            status = "approved" if result["status"] == "simulated_refund_complete" else "rejected"
            response = {"status": status, "result": result}
            audit.insert_event(db, case_id, "mock_refund_result", {"result": result})

        audit.finish_approval(db, case_id, response)
        return response
