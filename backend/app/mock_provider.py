"""Fake payment data for local demos. This module has no network or payment SDK."""

import json
from sqlite3 import Connection

from app.schemas import ActionType, ProposedAction, SubscriptionPlan


class TemporaryProviderError(Exception):
    """A simulated outage that the reviewer can retry."""


RETRY_DEMO_ORDER = "order-demo-retry"

SUBSCRIPTIONS = {
    "demo-customer": {"plan": "Starter", "status": "active", "renews_on": "2027-01-05"},
    "demo-pro": {"plan": "Pro", "status": "active", "renews_on": "2027-01-12"},
    "demo-expired": {"plan": "Starter", "status": "expired", "renews_on": None},
}

DISPUTES = {
    "case-demo-01": ("demo-customer", {"status": "under_review", "updated": "2026-12-01"}),
    "case-demo-02": ("demo-pro", {"status": "resolved", "updated": "2026-12-04"}),
}

ORDERS = {
    "order-demo-01": {"customer_id": "demo-customer", "amount_cents": 2500},
    "order-demo-02": {"customer_id": "demo-pro", "amount_cents": 4900},
    RETRY_DEMO_ORDER: {"customer_id": "demo-customer", "amount_cents": 1800},
}


def run_read_only(db: Connection, action_type: str, customer_id: str, reference_id: str | None) -> dict:
    if action_type == "subscription_status":
        subscription = SUBSCRIPTIONS.get(customer_id)
        if subscription is None:
            return {"status": "not_found"}
        row = db.execute(
            "SELECT plan FROM simulated_subscription_plans WHERE customer_id = ?", (customer_id,)
        ).fetchone()
        return {**subscription, "plan": row["plan"] if row else subscription["plan"]}
    if action_type in {"checkout_status", "payment_status"}:
        if customer_id != "demo-customer":
            return {"status": "not_found"}
        if reference_id == "fixture":
            return {"status": "paid" if action_type == "checkout_status" else "captured", "amount_paise": 2500}
        event = db.execute(
            "SELECT details_json FROM audit_events WHERE case_id = ? AND event_type = 'mock_checkout_result'",
            (reference_id,),
        ).fetchone()
        result = json.loads(event["details_json"]).get("result", {}) if event else {}
        if result.get("status") != "simulated_checkout_ready":
            return {"status": "not_found"}
        return {"status": "created" if action_type == "checkout_status" else "awaiting_payment", "amount_paise": 2500}
    if action_type == "dispute_status":
        dispute = DISPUTES.get(reference_id or "")
        if dispute is None or dispute[0] != customer_id:
            return {"status": "not_found"}
        escalation = db.execute(
            "SELECT 1 FROM simulated_dispute_escalations WHERE reference_id = ?", (reference_id,),
        ).fetchone()
        return {**dispute[1], "status": "escalated" if escalation else dispute[1]["status"]}
    raise ValueError("Only read-only actions can run without approval.")


def execute_approved_action(db: Connection, action: ProposedAction, *, case_id: str, retry: bool) -> tuple[str, dict]:
    """Execute a policy checked action inside the caller's SQLite transaction."""
    if action.action_type == ActionType.CHECKOUT_CREATE:
        return "mock_checkout_result", {"status": "simulated_checkout_ready", "checkout_case": case_id, "amount_paise": 2500}
    if action.action_type == ActionType.DISPUTE_ESCALATE:
        status = run_read_only(db, "dispute_status", action.customer_id, action.reference_id)["status"]
        if status == "escalated":
            return "mock_dispute_result", {"status": "already_escalated"}
        if status != "under_review":
            return "mock_dispute_result", {"status": "rejected", "reason": "No eligible demo dispute."}
        db.execute("INSERT INTO simulated_dispute_escalations VALUES (?, ?)", (action.reference_id, case_id))
        return "mock_dispute_result", {"status": "simulated_dispute_escalated", "reference_id": action.reference_id}
    if action.action_type == ActionType.SUBSCRIPTION_CHANGE and action.target_plan is not None:
        return "mock_subscription_change_result", change_subscription(db, action.customer_id, action.target_plan)
    if action.action_type == ActionType.REFUND and action.reference_id is not None and action.amount_cents is not None:
        result = execute_refund(db, action.reference_id, action.amount_cents, action.customer_id)
        if action.reference_id == RETRY_DEMO_ORDER and not retry and result["status"] == "simulated_refund_complete":
            raise TemporaryProviderError("The simulated provider timed out. Retry approval for this case.")
        return "mock_refund_result", result
    raise ValueError("Unsupported or incomplete approved action.")


def change_subscription(db: Connection, customer_id: str, target_plan: SubscriptionPlan) -> dict:
    subscription = run_read_only(db, "subscription_status", customer_id, None)
    if subscription["status"] != "active":
        return {"status": "rejected", "reason": "No active demo subscription for this customer."}
    previous_plan = subscription["plan"]
    if previous_plan == target_plan.value:
        return {"status": "already_on_plan", "plan": previous_plan}
    db.execute(
        """INSERT INTO simulated_subscription_plans (customer_id, plan) VALUES (?, ?)
        ON CONFLICT(customer_id) DO UPDATE SET plan = excluded.plan""",
        (customer_id, target_plan.value),
    )
    return {"status": "simulated_subscription_change_complete", "previous_plan": previous_plan, "plan": target_plan.value}


def execute_refund(db: Connection, reference_id: str, amount_cents: int, customer_id: str) -> dict:
    """Record one simulated refund per order in the approval transaction."""
    order = ORDERS.get(reference_id)
    if not order or order["customer_id"] != customer_id:
        return {"status": "rejected", "reason": "Order not found for this demo customer."}
    if amount_cents > order["amount_cents"]:
        return {"status": "rejected", "reason": "Refund exceeds the demo order amount."}
    inserted = db.execute(
        "INSERT INTO simulated_refunds (order_id, amount_cents) VALUES (?, ?) ON CONFLICT(order_id) DO NOTHING",
        (reference_id, amount_cents),
    )
    if not inserted.rowcount:
        return {"status": "already_refunded"}
    return {"status": "simulated_refund_complete", "amount_cents": amount_cents}
