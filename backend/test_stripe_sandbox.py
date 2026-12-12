import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

from fastapi.testclient import TestClient

from app import audit, stripe_sandbox
from app.main import app

CONFIG = {
    "PAYGUARD_PROVIDER": "stripe_sandbox",
    "PAYGUARD_PUBLIC_DEMO": "0",
    "PAYGUARD_PLANNER": "rules",
    "STRIPE_SECRET_KEY": "sk_test_example",
    "STRIPE_TEST_CUSTOMER": "cus_demo",
    "STRIPE_TEST_SUBSCRIPTION": "sub_demo",
    "STRIPE_TEST_CHARGE": "ch_demo",
    "STRIPE_TEST_STARTER_PRICE": "price_starter",
    "STRIPE_TEST_PRO_PRICE": "price_pro",
}


class SandboxContract(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(audit, "DB_PATH", Path(directory) / "sandbox.db"))
        self.enterContext(patch.dict("os.environ", CONFIG))
        self.opener = self.enterContext(patch.object(stripe_sandbox, "build_opener")).return_value
        self.opener.open.side_effect = self.reply
        self.calls = []
        self.price = "price_starter"

    def reply(self, request, timeout):
        self.calls.append(request)
        path = request.full_url.removeprefix("https://api.stripe.com/v1/")
        if path == "subscriptions/sub_demo":
            if request.data:
                self.price = parse_qs(request.data.decode())["items[0][price]"][0]
            result = {"id": "sub_demo", "customer": "cus_demo", "status": "active",
                      "items": {"data": [{"id": "si_demo", "price": {"id": self.price}}]}}
        elif path == "charges/ch_demo":
            result = {"customer": "cus_demo", "currency": "usd", "amount_captured": 2500, "paid": True}
        else:
            self.assertEqual(path, "refunds")
            result = {"id": "re_demo", "status": "succeeded", "amount": 2500}
        return io.BytesIO(json.dumps({"livemode": False, **result}).encode())

    def test_three_actions_through_http_routes(self):
        with TestClient(app) as client:
            def submit(message):
                return client.post("/support/messages", json={
                    "customer_id": "demo-customer", "message": message,
                }).json()

            self.assertEqual(submit("Check my subscription status")["result"]["plan"], "Starter")
            for message, expected in [
                ("Switch my subscription to Pro", "stripe_subscription_updated"),
                ("Refund $25 for order-demo-01", "stripe_refund_submitted"),
            ]:
                before = len(self.calls)
                case = submit(message)
                self.assertEqual(case["status"], "pending_approval")
                self.assertEqual(len(self.calls), before)
                url = f"/approvals/{case['case_id']}/approve"
                approval = {"reviewer": "sandbox-test"}
                result = client.post(url, json=approval).json()
                self.assertEqual(result["result"]["status"], expected)
                self.assertEqual(client.post(url, json=approval).json(), result)
                self.assertEqual(self.calls[-1].get_header("Idempotency-key"), result["result"]["idempotency_key"])
                self.assertTrue(self.calls[-1].get_header("Idempotency-key").endswith(case["case_id"]))

    def test_live_key_is_rejected_at_startup(self):
        with patch.dict("os.environ", {"STRIPE_SECRET_KEY": "sk_live_example"}):
            with self.assertRaisesRegex(RuntimeError, "test secret"):
                with TestClient(app):
                    self.fail("Application started with a live key.")
        self.opener.open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
