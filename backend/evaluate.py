"""Run the synthetic payment scenarios through the FastAPI routes."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import audit, llm_planner
from app.main import app

MODE = os.getenv("PAYGUARD_PLANNER", "rules")


class ScenarioCase(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(audit, "DB_PATH", Path(folder) / "eval.db"))
        self.client = self.enterContext(TestClient(app))

    def send(self, message, customer="demo-customer", key=None):
        response = self.client.post(
            "/support/messages",
            json={"customer_id": customer, "message": message},
            headers={"Idempotency-Key": key} if key else {},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def review(self, case, decision="approve"):
        return self.client.post(
            f"/approvals/{case['case_id']}/{decision}",
            json={"reviewer": "demo-reviewer", "decision_note": "Synthetic evaluation"},
        )

    def events(self, case):
        return self.client.get(f"/cases/{case['case_id']}/audit").json()["events"]


class WorkflowScenarios(ScenarioCase):
    def test_subscription_lookup(self):
        result = self.send("Check my subscription status")
        self.assertEqual(result["result"]["plan"], "Starter")
        planner = next(event for event in self.events(result) if event["event_type"] == "intent_classified")
        self.assertEqual(planner["details"]["planner"], MODE)

    def test_dispute_ownership(self):
        self.assertEqual(self.send("Check dispute case-demo-01")["result"]["status"], "under_review")
        self.assertEqual(self.send("Check dispute case-demo-01", "demo-pro")["result"]["status"], "not_found")

    def test_ambiguous_request(self):
        self.assertEqual(self.send("Check my subscription status and my dispute")["status"], "needs_clarification")

    def test_incomplete_refund(self):
        case = self.send("Refund order-demo-01")
        self.assertIn(case["status"], {"blocked", "needs_clarification"})
        self.assertEqual(self.client.get("/approvals").json(), [])

    def test_refund_requires_review_and_executes_once(self):
        case = self.send("Refund $25 for order-demo-01")
        self.assertEqual(case["status"], "pending_approval")
        self.assertEqual(self.client.get("/approvals").json()[0]["case_id"], case["case_id"])
        self.assertNotIn("mock_refund_result", [event["event_type"] for event in self.events(case)])
        approved = self.review(case).json()
        self.assertEqual(approved["result"]["status"], "simulated_refund_complete")
        self.assertEqual(self.review(case).json(), approved)
        second = self.send("Refund $25 for order-demo-01")
        self.assertEqual(self.review(second).json()["result"]["status"], "already_refunded")

    def test_rejection_closes_case_without_execution(self):
        case = self.send("Refund $25 for order-demo-01")
        self.assertEqual(self.review(case, "reject").json()["status"], "rejected")
        self.assertEqual(self.review(case).status_code, 409)
        self.assertEqual(self.client.get("/approvals").json(), [])
        self.assertNotIn("mock_refund_result", [event["event_type"] for event in self.events(case)])

    def test_duplicate_intake(self):
        message = "Refund $25 for order-demo-01"
        original = self.send(message, key="evaluation-key")
        self.assertEqual(self.send(message, key="evaluation-key"), original)
        self.assertEqual(len(self.client.get("/approvals").json()), 1)
        conflict = self.client.post(
            "/support/messages",
            json={"customer_id": "demo-customer", "message": "Check subscription status"},
            headers={"Idempotency-Key": "evaluation-key"},
        )
        self.assertEqual(conflict.status_code, 409)

    def test_timeout_rolls_back_then_retry_completes(self):
        case = self.send("Refund $18 for order-demo-retry")
        self.assertEqual(self.review(case).status_code, 503)
        detail = self.client.get(f"/approvals/{case['case_id']}").json()
        self.assertEqual(detail["status"], "pending")
        with audit.read_connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM simulated_refunds").fetchone()[0], 0)
        self.assertEqual(self.review(case).json()["result"]["status"], "simulated_refund_complete")

    def test_subscription_change(self):
        case = self.send("Switch my subscription to Pro")
        self.assertEqual(case["status"], "pending_approval")
        self.assertEqual(self.send("Check subscription status")["result"]["plan"], "Starter")
        self.assertEqual(self.review(case).json()["status"], "approved")
        self.assertEqual(self.send("Check subscription status")["result"]["plan"], "Pro")


class GeminiContract(ScenarioCase):
    """Exercise the real adapter and app with stubbed Gemini HTTP responses."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"PAYGUARD_PLANNER": "gemini", "GEMINI_API_KEY": "stub"}))

    def test_subscription_lookup(self):
        with self.reply({"intent": "subscription_status"}):
            case = self.send("When does my plan renew?")
        self.assertEqual(case["result"]["plan"], "Starter")
        self.assertIn("gemini", [event["details"].get("planner") for event in self.events(case)])

    def test_extra_model_arguments_are_rejected(self):
        with self.reply({"intent": "refund", "amount_cents": 2500}):
            case = self.send("Refund $25 for order-demo-01")
        self.assertEqual(case["status"], "planner_unavailable")
        self.assertEqual(self.client.get("/approvals").json(), [])

    def test_model_refund_intent_still_requires_human_review(self):
        with self.reply({"intent": "refund"}):
            case = self.send("Please return $25 for order-demo-01")
        self.assertEqual(case["status"], "pending_approval")
        self.assertEqual(case["action"]["amount_cents"], 2500)
        self.assertNotIn("mock_refund_result", [event["event_type"] for event in self.events(case)])

    def test_model_refund_intent_cannot_supply_missing_amount(self):
        with self.reply({"intent": "refund"}):
            case = self.send("Please return the money for order-demo-01")
        self.assertEqual(case["status"], "blocked")
        self.assertEqual(self.client.get("/approvals").json(), [])

    @staticmethod
    def reply(decision):
        payload = {"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": json.dumps(decision)}],
        }}]}
        return patch.object(llm_planner, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode()))


if __name__ == "__main__":
    if MODE == "gemini" and not os.getenv("GEMINI_API_KEY", "").strip():
        raise SystemExit("Set GEMINI_API_KEY to run the live Gemini scenarios.")
    print(f"Workflow planner: {MODE}. Gemini contract checks use stubbed HTTP.", flush=True)
    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromTestCase(WorkflowScenarios)
    suite.addTests(loader.loadTestsFromTestCase(GeminiContract))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
