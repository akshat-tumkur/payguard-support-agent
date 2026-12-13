import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import audit, razorpay_sandbox
from app.main import app

CONFIG = {
    "PAYGUARD_PROVIDER": "razorpay_sandbox", "PAYGUARD_PUBLIC_DEMO": "0", "PAYGUARD_PLANNER": "rules",
    "RAZORPAY_KEY_ID": "rzp_test_Example", "RAZORPAY_KEY_SECRET": "stub",
    "RAZORPAY_TEST_SUBSCRIPTION": "sub_Demo", "RAZORPAY_TEST_PAYMENT": "pay_Demo",
    "RAZORPAY_TEST_STARTER_PLAN": "plan_Starter", "RAZORPAY_TEST_PRO_PLAN": "plan_Pro",
}


class RazorpayContract(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(audit, "DB_PATH", Path(folder) / "eval.db"))
        self.enterContext(patch.dict("os.environ", CONFIG))
        opener = self.enterContext(patch.object(razorpay_sandbox, "build_opener"))
        self.http = opener.return_value.open
        self.http.side_effect = self.reply
        self.plan = "plan_Starter"
        self.refund_keys = []

    def reply(self, request, timeout):
        path = request.full_url.removeprefix("https://api.razorpay.com/v1/")
        if path == "subscriptions/sub_Demo":
            if request.get_method() == "PATCH":
                self.plan = json.loads(request.data)["plan_id"]
            value = {"id": "sub_Demo", "plan_id": self.plan, "status": "active"}
        elif path == "payments/pay_Demo":
            value = {"id": "pay_Demo", "currency": "INR", "status": "captured", "amount": 2500}
        else:
            self.assertEqual(path, "payments/pay_Demo/refund")
            self.assertEqual(json.loads(request.data)["amount"], 2500)
            self.refund_keys.append(request.get_header("X-refund-idempotency"))
            if len(self.refund_keys) == 1:
                raise TimeoutError
            value = {"id": "rfnd_Demo", "status": "processed", "amount": 2500}
        return io.BytesIO(json.dumps(value).encode())

    def test_three_actions_and_timeout_retry(self):
        with TestClient(app) as client:
            def submit(message):
                return client.post("/support/messages", json={
                    "customer_id": "demo-customer", "message": message,
                }).json()

            self.assertEqual(submit("Check subscription status")["result"]["plan"], "Starter")
            change = submit("Switch my subscription to Pro")
            self.assertEqual(change["status"], "pending_approval")
            reviewer = {"reviewer": "sandbox-test"}
            result = client.post(f"/approvals/{change['case_id']}/approve", json=reviewer).json()
            self.assertEqual(result["result"]["status"], "razorpay_subscription_updated")
            self.assertEqual(submit("Check subscription status")["result"]["plan"], "Pro")

            self.assertEqual(submit("Refund $25 for order-demo-01")["status"], "blocked")
            case = submit("Refund ₹25 for order-demo-01")
            self.assertEqual(case["status"], "pending_approval")
            self.assertEqual(self.refund_keys, [])
            url = f"/approvals/{case['case_id']}/approve"
            self.assertEqual(client.post(url, json=reviewer).status_code, 503)
            approved = client.post(url, json=reviewer).json()
            self.assertEqual(approved["result"]["status"], "razorpay_refund_submitted")
            self.assertEqual(client.post(url, json=reviewer).json(), approved)
            self.assertEqual(self.refund_keys, [f"payguard-refund-{case['case_id']}"] * 2)

    def test_live_key_is_rejected_at_startup(self):
        with patch.dict("os.environ", {"RAZORPAY_KEY_ID": "rzp_live_Example"}):
            with self.assertRaisesRegex(RuntimeError, "rzp_test_"):
                with TestClient(app):
                    self.fail("Application started with a live key.")
        self.http.assert_not_called()


if __name__ == "__main__":
    unittest.main()
