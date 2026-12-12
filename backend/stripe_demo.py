"""Create synthetic Stripe fixtures, then serve Payguard on localhost."""
import argparse
import os
import re
from getpass import getpass
from pathlib import Path
from uuid import uuid4

from app.mock_provider import TemporaryProviderError
from app.stripe_sandbox import SandboxRejected, request_sandbox, validate_test_key


def seed(key, run_id):
    def create(label, path, data):
        return request_sandbox(key, path, data=data, idempotency_key=f"payguard-seed-{run_id}-{label}")

    # Stripe's sandbox token attaches a synthetic default source for the subscription invoice.
    customer = create("customer", "customers", {"name": "Payguard Demo Customer", "source": "tok_visa"})["id"]
    product = create("product", "products", {"name": "Payguard Sandbox Plans"})["id"]
    prices = [
        create(label, "prices", {"product": product, "unit_amount": amount, "currency": "usd",
                                 "recurring[interval]": "month"})["id"]
        for label, amount in (("starter", 1000), ("pro", 2000))
    ]
    subscription = create("subscription", "subscriptions", {
        "customer": customer, "items[0][price]": prices[0], "payment_behavior": "error_if_incomplete",
    })
    if subscription.get("status") not in {"active", "trialing"}:
        raise SandboxRejected("The sandbox subscription did not become active or trialing.")

    payment = create("payment", "payment_intents", {
        "customer": customer, "amount": 2500, "currency": "usd", "payment_method": "pm_card_visa",
        "confirm": "true", "payment_method_types[0]": "card",
    })
    charge = payment.get("latest_charge")
    if payment.get("status") != "succeeded" or not isinstance(charge, str):
        raise SandboxRejected("The sandbox payment did not produce a captured charge.")

    return {
        "PAYGUARD_PROVIDER": "stripe_sandbox", "PAYGUARD_PUBLIC_DEMO": "0",
        "PAYGUARD_PLANNER": "rules", "STRIPE_SECRET_KEY": key,
        "STRIPE_TEST_CUSTOMER": customer, "STRIPE_TEST_SUBSCRIPTION": subscription["id"],
        "STRIPE_TEST_CHARGE": charge, "STRIPE_TEST_STARTER_PRICE": prices[0], "STRIPE_TEST_PRO_PRICE": prices[1],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default=uuid4().hex, help="Reuse a printed ID to retry an interrupted setup.")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", args.run_id):
        parser.error("--run-id must be 1–80 letters, digits, hyphens, or underscores.")
    key = (os.getenv("STRIPE_SECRET_KEY") or getpass("Stripe sandbox test secret key: ")).strip()
    try:
        validate_test_key(key)
        print(f"Sandbox setup run ID: {args.run_id}", flush=True)
        os.environ.update(seed(key, args.run_id))
        os.environ["PAYGUARD_STRIPE_DB_PATH"] = str(Path(__file__).with_name(f"stripe-sandbox-{args.run_id}.db"))
    except (RuntimeError, TemporaryProviderError, SandboxRejected) as exc:
        raise SystemExit(str(exc)) from None

    import uvicorn

    print(f"Open http://127.0.0.1:{args.port}/ to try the Stripe sandbox workflow.")
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
