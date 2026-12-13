import json
import os
import re
from decimal import Decimal
from uuid import uuid4

from app import audit, llm_planner, mock_provider
from app.stripe_sandbox import SandboxRejected, StripeSandbox
from app.razorpay_sandbox import RazorpaySandbox
from app.razorpay_checkout import RazorpayCheckout
from app.policy import check_action
from app.schemas import (
    CHECKOUT_REFERENCE,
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


def checkout_intent(text: str) -> ActionType | None:
    if re.fullmatch(r"create (?:a )?(?:razorpay )?test checkout for ₹\s*25(?:\.00)?", text.strip()):
        return ActionType.CHECKOUT_CREATE
    for pattern, action_type in (
        ("check checkout status for ", ActionType.CHECKOUT_STATUS),
        ("check payment status for ", ActionType.PAYMENT_STATUS),
    ):
        if text.startswith(pattern) and CHECKOUT_REFERENCE.fullmatch(text.removeprefix(pattern).strip()):
            return action_type
    return None


def rules_intent(text: str) -> ActionType | None:
    has_subscription = bool(re.search(r"\bsubscription\b", text))
    has_dispute = bool(re.search(r"\bdispute\b", text))
    has_refund = bool(re.search(r"\brefund\b", text))
    if sum((has_subscription, has_dispute, has_refund)) != 1:
        return None
    if has_subscription:
        if re.search(r"\b(?:change|switch|upgrade|downgrade)\b", text):
            return ActionType.SUBSCRIPTION_CHANGE
        if re.search(r"\b(?:status|active|renew\w*)\b", text):
            return ActionType.SUBSCRIPTION_STATUS
    if has_dispute:
        if re.fullmatch(r"(?:please )?escalate (?:the |my )?dispute " + DISPUTE_REFERENCE.pattern, text.strip()):
            return ActionType.DISPUTE_ESCALATE
        return ActionType.DISPUTE_STATUS
    if has_refund:
        return ActionType.REFUND
    return None


def propose_action(request: SupportMessage, intent: ActionType) -> ProposedAction:
    """Build arguments from the original request, including in Gemini mode."""
    text = request.message.lower()
    action = {"action_type": intent, "customer_id": request.customer_id}
    if intent == ActionType.SUBSCRIPTION_CHANGE:
        targets = re.findall(r"\bto\s+(?:the\s+)?(starter|pro)\b", text)
        mentioned_plans = set(re.findall(r"\b(?:starter|pro)\b", text))
        if len(targets) == 1 and len(mentioned_plans) == 1:
            action["target_plan"] = SubscriptionPlan(targets[0].title())
    if intent in {ActionType.DISPUTE_STATUS, ActionType.DISPUTE_ESCALATE, ActionType.REFUND}:
        pattern = ORDER_REFERENCE if intent == ActionType.REFUND else DISPUTE_REFERENCE
        references = pattern.findall(text)
        if len(references) == 1:
            action["reference_id"] = references[0]
    if intent == ActionType.CHECKOUT_CREATE and checkout_intent(text) == intent:
        action["amount_cents"] = 2500
    if intent in {ActionType.CHECKOUT_STATUS, ActionType.PAYMENT_STATUS}:
        matches = CHECKOUT_REFERENCE.findall(text)
        if len(matches) == 1 and checkout_intent(text) == intent:
            action["reference_id"] = matches[0]
    if intent == ActionType.REFUND:
        if provider_mode() == "razorpay_sandbox":
            text = text.replace("₹", "$") if "$" not in text else ""
        action["amount_cents"] = refund_amount_cents(text)
    return ProposedAction.model_validate(action)


def provider_mode() -> str:
    if os.getenv("PAYGUARD_PUBLIC_DEMO") == "1":
        return "mock_only"
    return os.getenv("PAYGUARD_PROVIDER", "mock_only")


SANDBOXES = {
    "stripe_sandbox": ("stripe", "Stripe sandbox", StripeSandbox),
    "razorpay_sandbox": ("razorpay", "Razorpay Test Mode", RazorpaySandbox),
    "razorpay_checkout": ("razorpay_checkout", "Razorpay Test Mode", RazorpayCheckout),
}


def handle_message(request: SupportMessage, case_id: str | None = None) -> SupportResponse:
    case_id = case_id or str(uuid4())
    audit.record(case_id, "message_received", {"customer_id": request.customer_id, "message": request.message})
    planner = "rules" if audit.REQUEST_DB.get() else os.getenv("PAYGUARD_PLANNER", "rules")
    try:
        if provider_mode() == "razorpay_checkout":
            planner = "checkout_rules"
            intent = checkout_intent(request.message.lower())
        elif planner == "gemini":
            intent = llm_planner.classify_intent(request.message)
        elif planner == "rules":
            text = request.message.lower()
            intent = (checkout_intent(text) if provider_mode() == "mock_only" else None) or rules_intent(text)
        else:
            raise llm_planner.PlannerError("unknown_planner")
    except llm_planner.PlannerError as exc:
        audit.record(case_id, "planner_unavailable", {"reason": str(exc)})
        return SupportResponse(
            case_id=case_id,
            status="planner_unavailable",
            message="The action planner could not process this message. Submit a new request after checking the planner configuration.",
        )

    audit.record(case_id, "intent_classified", {"planner": planner, "intent": intent})
    if intent is None:
        audit.record(case_id, "no_supported_intent", {})
        return SupportResponse(
            case_id=case_id,
            status="needs_clarification",
            message=(
                "Use Create test checkout for ₹25, or Check checkout/payment status for a case ID or fixture."
                if provider_mode() == "razorpay_checkout" else
                "Ask about a subscription or dispute, request a subscription change, or request a refund. Please choose one action."
            ),
        )

    if intent == ActionType.DISPUTE_ESCALATE and (
        provider_mode() != "mock_only" or rules_intent(request.message.lower()) != intent
    ):
        audit.record(case_id, "proposal_blocked", {"reason": "Dispute escalation needs an explicit demo request."})
        return SupportResponse(case_id=case_id, status="blocked", message="Use Escalate dispute followed by one demo dispute reference.")

    action = propose_action(request, intent)
    decision = check_action(action)
    audit.record(case_id, "policy_checked", {"action": action.model_dump(mode="json"), "decision": decision.__dict__})
    if not decision.allowed:
        reason = decision.reason
        if provider_mode() == "razorpay_sandbox" and action.action_type == ActionType.REFUND:
            reason = "Provide one order reference and one INR amount between ₹0.01 and ₹1,000.00."
        return SupportResponse(case_id=case_id, status="blocked", message=reason, action=action, policy_reason=reason)

    if decision.requires_approval:
        audit.create_approval(case_id, action.model_dump(mode="json"), decision.reason)
        return SupportResponse(
            case_id=case_id,
            status="pending_approval",
            message="A human reviewer must approve this request before the simulated action runs.",
            action=action,
            policy_reason=decision.reason,
        )

    sandbox = SANDBOXES.get(provider_mode())
    if sandbox:
        prefix, label, adapter = sandbox
        try:
            result = adapter.from_env().run_read_only(action)
        except (SandboxRejected, mock_provider.TemporaryProviderError) as exc:
            audit.record(case_id, f"{prefix}_lookup_failed", {"reason": str(exc)})
            return SupportResponse(case_id=case_id, status="provider_unavailable", message=str(exc))
        event, message = f"{prefix}_lookup_completed", f"Here is the result from {label}."
    else:
        with audit.read_connection() as db:
            result = mock_provider.run_read_only(db, action.action_type.value, action.customer_id, action.reference_id)
        event, message = "mock_tool_executed", "Here is the result from the mock payment system."
    audit.record(case_id, event, {"action": action.model_dump(mode="json"), "result": result})
    return SupportResponse(
        case_id=case_id, status="completed", message=message, action=action,
        policy_reason=decision.reason, result=result,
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

        review_details = {
            "reviewer": reviewer, "note": decision_note, "approved": approved,
        }
        if not approved:
            audit.insert_event(db, case_id, "human_approval_recorded", review_details)
            response = {"status": "rejected", "message": "Rejected by reviewer."}
            audit.finish_approval(db, case_id, response)
            return response

        action = ProposedAction.model_validate(json.loads(approval["action_json"]))
        decision = check_action(action)
        if not decision.allowed or not decision.requires_approval:
            response = {"status": "rejected", "message": "Policy did not permit this action."}
            audit.insert_event(db, case_id, "human_approval_recorded", review_details)
            audit.insert_event(db, case_id, "mock_tool_blocked", {"reason": decision.reason})
        else:
            mode = provider_mode()
            sandbox = SANDBOXES.get(mode)
            prefix = sandbox[0] if sandbox else "mock"
            retry = not sandbox and audit.provider_attempt_failed(db, case_id)
            db.execute("SAVEPOINT provider_attempt")
            try:
                if sandbox:
                    event = f"{prefix}_action_result"
                    result = sandbox[2].from_env().execute(action, case_id)
                else:
                    event, result = mock_provider.execute_approved_action(db, action, case_id=case_id, retry=retry)
            except SandboxRejected as exc:
                result = {"status": "rejected", "reason": str(exc), "provider": mode}
            except mock_provider.TemporaryProviderError as exc:
                db.execute("ROLLBACK TO provider_attempt")
                db.execute("RELEASE provider_attempt")
                failure = f"{prefix}_provider_unavailable"
                audit.insert_event(db, case_id, failure, {
                    "reviewer": reviewer, "message": str(exc),
                })
                return {"status": "provider_unavailable", "message": str(exc)}
            db.execute("RELEASE provider_attempt")
            succeeded = result["status"] in {
                "simulated_subscription_change_complete", "already_on_plan", "simulated_refund_complete",
                "stripe_subscription_updated", "stripe_refund_submitted",
                "razorpay_subscription_updated", "razorpay_refund_submitted", "razorpay_checkout_ready",
                "simulated_checkout_ready", "simulated_dispute_escalated", "already_escalated",
            }
            response = {"status": "approved" if succeeded else "rejected", "result": result}
            audit.insert_event(db, case_id, "human_approval_recorded", review_details)
            audit.insert_event(db, case_id, event, {"result": result})

        audit.finish_approval(db, case_id, response)
        return response
