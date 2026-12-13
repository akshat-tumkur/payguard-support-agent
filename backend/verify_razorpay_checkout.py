"""Verify three Payguard actions against Razorpay Test Mode."""
import os
import tempfile

from pathlib import Path


def main():
    if os.getenv("PAYGUARD_PROVIDER") != "razorpay_checkout" or os.getenv("PAYGUARD_PUBLIC_DEMO") != "0":
        raise SystemExit("Use a private service configured for razorpay_checkout.")
    with tempfile.TemporaryDirectory() as directory:
        os.environ["PAYGUARD_CHECKOUT_DB_PATH"] = str(Path(directory) / "verify.db")
        verify()


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def verify():
    from app import audit
    from app.agent import handle_message, review_action
    from app.razorpay_checkout import RazorpayCheckout
    from app.schemas import SupportMessage

    RazorpayCheckout.from_env()
    audit.initialize()

    def submit(message):
        return handle_message(SupportMessage(customer_id="demo-customer", message=message))

    proposed = submit("Create test checkout for ₹25")
    require(proposed.status == "pending_approval", "CHECKOUT FAIL: proposal did not reach review")
    ready = review_action(proposed.case_id, "sandbox-verification", "Authorized synthetic checkout", approved=True)
    require(ready.get("result", {}).get("status") == "razorpay_checkout_ready",
            f"CHECKOUT FAIL: {ready.get('result', {}).get('reason', ready.get('message', 'unconfirmed'))}")
    require(ready["result"]["created"], "CHECKOUT FAIL: run did not create a fresh checkout")
    replay = review_action(proposed.case_id, "sandbox-verification", "Retry", approved=True)
    require(replay == ready, "CHECKOUT FAIL: repeated approval did not replay")
    print("CHECKOUT PASS created and recorded a ₹25 test link; approval replay matched.", flush=True)

    link = submit(f"Check checkout status for {proposed.case_id}")
    require((link.result or {}).get("link_id") == ready["result"]["link_id"], f"LINK FAIL: {link.message}")
    print(f"LINK PASS fetched the created test link ({link.result['status']}).", flush=True)

    payment = submit("Check payment status for fixture")
    require((payment.result or {}).get("status") in {"captured", "refunded"} and payment.result["amount_paise"] == 2500,
            f"PAYMENT FAIL: {payment.message}")
    print(f"PAYMENT PASS fetched the captured ₹25 payment from the configured paid test link.", flush=True)
    require(any(event["event_type"] == "approval_completed" for event in audit.events_for(proposed.case_id)),
            "AUDIT FAIL: approval event missing")
    print("AUDIT PASS Payguard recorded the approval and provider result.", flush=True)


if __name__ == "__main__":
    main()
