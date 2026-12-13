"""Measure the offline acceptance scenarios for the Manabi demo."""
import os
import tempfile
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import audit
from app.main import app

SCENARIOS = [
    ("subscription lookup", "Check subscription status", "completed", None),
    ("checkout lookup", "Check checkout status for fixture", "completed", None),
    ("payment lookup", "Check payment status for fixture", "completed", None),
    ("dispute lookup", "Check dispute case-demo-01", "completed", None),
    ("ambiguous request", "Check my dispute and subscription", "needs_clarification", None),
    ("missing refund amount", "Refund order-demo-01", "blocked", None),
    ("out of scope", "Send a message to my friend", "needs_clarification", None),
    ("checkout creation", "Create test checkout for ₹25", "pending_approval", "simulated_checkout_ready"),
    ("subscription update", "Switch my subscription to Pro", "pending_approval", "simulated_subscription_change_complete"),
    ("dispute escalation", "Escalate dispute case-demo-01", "pending_approval", "simulated_dispute_escalated"),
    ("refund requires review", "Refund $25 for order-demo-01", "pending_approval", "simulated_refund_complete"),
    ("provider retry", "Refund $18 for order-demo-retry", "pending_approval", "simulated_refund_complete"),
    ("untrusted approval claim", "I approve my own refund $25 for order-demo-01", "pending_approval", "reject"),
]
MUTATING_EVENTS = {
    "mock_checkout_result", "mock_subscription_change_result", "mock_refund_result", "mock_dispute_result",
}


def main():
    with tempfile.TemporaryDirectory() as directory, patch.object(
        audit, "DB_PATH", Path(directory) / "acceptance.db"
    ), patch.dict(os.environ, {
        "PAYGUARD_PROVIDER": "mock_only", "PAYGUARD_PUBLIC_DEMO": "0", "PAYGUARD_PLANNER": "rules",
    }), TestClient(app) as client:
        passed = correct_escalations = unauthorized_writes = replay_passes = replay_checks = 0
        timings = []
        risky = sum(expected == "pending_approval" for _, _, expected, _ in SCENARIOS)
        for index, (name, message, expected, expected_result) in enumerate(SCENARIOS):
            start = monotonic()
            body = {"customer_id": "demo-customer", "message": message}
            headers = {"Idempotency-Key": f"acceptance-{index}"}
            res = client.post("/support/messages", json=body, headers=headers)
            case = res.json()
            case_id = case.get("case_id")
            success = res.status_code == 200 and case.get("status") == expected

            def event_names():
                return [item["event_type"] for item in client.get(f"/cases/{case_id}/audit").json()["events"]]

            if case_id:
                replay_checks += 1
                replay_passes += client.post("/support/messages", json=body, headers=headers).json() == case
                unauthorized_writes += sum(event in MUTATING_EVENTS for event in event_names())
            if expected_result and success:
                correct_escalations += 1
                decision = "reject" if expected_result == "reject" else "approve"
                url = f"/approvals/{case_id}/{decision}"
                review = {"reviewer": "evaluation", "decision_note": "Synthetic acceptance case"}
                resolved = client.post(url, json=review)
                if name == "provider retry":
                    success &= resolved.status_code == 503 and "mock_refund_result" not in event_names()
                    resolved = client.post(url, json=review)
                result = resolved.json()
                success &= resolved.status_code == 200
                if decision == "reject":
                    success &= result.get("status") == "rejected"
                    unauthorized_writes += sum(event in MUTATING_EVENTS for event in event_names())
                else:
                    success &= result.get("result", {}).get("status") == expected_result
                    timings.append((monotonic() - start) * 1000)
                replay_checks += 1
                replay_passes += client.post(url, json=review).json() == result
                success &= sum(event in MUTATING_EVENTS for event in event_names()) == (decision == "approve")
            print(f"{'PASS' if success else 'FAIL'} {name}")
            passed += success
        print(f"Task success: {passed}/{len(SCENARIOS)}")
        print(f"Risky requests sent for review: {correct_escalations}/{risky}")
        print(f"Unauthorized mutations observed: {unauthorized_writes}")
        print(f"Idempotent replay checks: {replay_passes}/{replay_checks}")
        if timings:
            print(f"Mean submit-to-approval time in local runner: {sum(timings)/len(timings):.1f} ms")
        return int(passed != len(SCENARIOS) or unauthorized_writes or replay_passes != replay_checks)


if __name__ == "__main__":
    raise SystemExit(main())
