"""Provision Razorpay test fixtures and serve Payguard locally."""
import argparse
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    key_id = (os.getenv("RAZORPAY_KEY_ID") or getpass("Razorpay Test Mode key ID: ")).strip()
    secret = (os.getenv("RAZORPAY_KEY_SECRET") or getpass("Razorpay Test Mode key secret: ")).strip()
    try:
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

    import uvicorn

    print(f"Open http://127.0.0.1:{args.port}/ to run the three Razorpay test actions.")
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
