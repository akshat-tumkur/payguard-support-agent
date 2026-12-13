"""Provision Razorpay test fixtures and serve Payguard locally."""
import argparse
import csv
import os
from getpass import getpass
from pathlib import Path
from uuid import uuid4

from app.mock_provider import TemporaryProviderError
from app.razorpay_sandbox import RazorpayClient
from app.stripe_sandbox import SandboxRejected


def create_fixtures(client: RazorpayClient):
    def create(path, **data):
        return client.request(path, method="POST", data=data)

    starter, pro = [
        create("plans", period="monthly", interval=1,
               item={"name": f"Payguard {name}", "amount": amount, "currency": "INR"})["id"]
        for name, amount in (("Starter", 10000), ("Pro", 20000))
    ]
    subscription = create("subscriptions", plan_id=starter, total_count=6, customer_notify=0)
    link = create("payment_links", amount=2500, currency="INR", accept_partial=False,
                  description="Payguard TEST refund fixture",
                  notify={"sms": False, "email": False}, reminder_enable=False)
    return starter, pro, subscription, link


def read_test_key_csv(path: Path) -> tuple[str, str]:
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            matches = [
                (row[0].strip(), row[1].strip())
                for row in csv.reader(stream)
                if len(row) == 2 and row[0].strip().startswith("rzp_test_")
            ]
    except (OSError, UnicodeError, csv.Error):
        raise RuntimeError("Could not read the Razorpay CSV.") from None
    if len(matches) != 1:
        raise RuntimeError("Expected one Razorpay Test Mode key pair in the CSV.")
    return matches[0]


def verify_actions():
    from app import audit
    from app.agent import handle_message, review_action
    from app.schemas import SupportMessage

    audit.initialize()

    def submit(message):
        return handle_message(SupportMessage(customer_id="demo-customer", message=message))

    first = submit("Check my subscription status")
    if first.status != "completed" or (first.result or {}).get("plan") != "Starter":
        raise RuntimeError(f"Subscription lookup failed: {first.message}")
    print("PASS: Razorpay subscription lookup returned Starter.")

    for message, expected in (
        ("Switch my subscription to Pro", "razorpay_subscription_updated"),
        ("Refund ₹25 for order-demo-01", "razorpay_refund_submitted"),
    ):
        proposal = submit(message)
        if proposal.status != "pending_approval":
            raise RuntimeError(f"Test action could not enter review: {proposal.message}")
        result = review_action(proposal.case_id, "sandbox-verification", "Approved by --verify", approved=True)
        outcome = result.get("result", {})
        if result["status"] != "approved" or outcome.get("status") != expected:
            raise RuntimeError(f"Test action failed: {outcome.get('reason', result.get('message', result['status']))}")
        if expected == "razorpay_refund_submitted":
            print(f"PASS: Razorpay test refund submitted ({outcome['razorpay_status']}).")
        else:
            print("PASS: Razorpay updated the subscription to Pro.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--keys-csv", type=Path, help="Read the downloaded test keys locally.")
    parser.add_argument("--verify", action="store_true",
                        help="Approve and verify both sandbox writes after the checkouts.")
    args = parser.parse_args()
    try:
        if args.keys_csv:
            key_id, secret = read_test_key_csv(args.keys_csv)
        else:
            key_id = (os.getenv("RAZORPAY_KEY_ID") or getpass("Razorpay Test Mode key ID: ")).strip()
            secret = (os.getenv("RAZORPAY_KEY_SECRET") or getpass("Razorpay Test Mode key secret: ")).strip()
        client = RazorpayClient(key_id, secret)
        starter, pro, subscription, link = create_fixtures(client)
        print(f"Authorise the test subscription by test card: {subscription['short_url']}")
        print(f"Complete the ₹25 test payment: {link['short_url']}")
        print("Use Razorpay's test payment details. For the subscription choose Card, since UPI mandates cannot change plans.")
        while True:
            value = input("After both checkouts succeed, press Enter to check them (q quits): ").strip()
            if value.lower() == "q":
                return
            current = client.request(f"subscriptions/{subscription['id']}")
            paid = client.request(f"payment_links/{link['id']}")
            payments = paid.get("payments") or []
            if current.get("status") in {"authenticated", "active"} and paid.get("status") == "paid" and payments:
                payment_id = payments[0]["payment_id"]
                break
            print(f"Subscription: {current.get('status')}; payment link: {paid.get('status')}.")
    except (RuntimeError, SandboxRejected, TemporaryProviderError, KeyError) as exc:
        raise SystemExit(str(exc)) from None

    os.environ.update({
        "PAYGUARD_PROVIDER": "razorpay_sandbox", "PAYGUARD_PUBLIC_DEMO": "0", "PAYGUARD_PLANNER": "rules",
        "RAZORPAY_KEY_ID": key_id, "RAZORPAY_KEY_SECRET": secret,
        "RAZORPAY_TEST_SUBSCRIPTION": subscription["id"], "RAZORPAY_TEST_PAYMENT": payment_id,
        "RAZORPAY_TEST_STARTER_PLAN": starter, "RAZORPAY_TEST_PRO_PLAN": pro,
        "PAYGUARD_RAZORPAY_DB_PATH": str(Path(__file__).with_name(f"razorpay-sandbox-{uuid4().hex}.db")),
    })

    if args.verify:
        try:
            verify_actions()
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from None
        return

    import uvicorn

    print(f"Open http://127.0.0.1:{args.port}/ to run the three Razorpay test actions.")
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
