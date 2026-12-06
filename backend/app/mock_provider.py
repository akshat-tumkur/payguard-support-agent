"""Fake payment data for local demos. This module has no network or payment SDK."""

from sqlite3 import Connection

SUBSCRIPTIONS = {
    "demo-customer": {"plan": "Starter", "status": "active", "renews_on": "2027-01-05"},
}

DISPUTES = {"case-demo-01": {"status": "under_review", "updated": "2026-12-01"}}

ORDERS = {
    "order-demo-01": {"customer_id": "demo-customer", "amount_cents": 2500},
}


def run_read_only(action_type: str, customer_id: str, reference_id: str | None) -> dict:
    if action_type == "subscription_status":
        return SUBSCRIPTIONS.get(customer_id, {"status": "not_found"})
    if action_type == "dispute_status":
        return DISPUTES.get(reference_id or "", {"status": "not_found"})
    raise ValueError("Only read-only actions can run without approval.")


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
