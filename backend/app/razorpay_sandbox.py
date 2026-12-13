"""Razorpay Test Mode adapter for explicitly configured demo records."""
import base64
import json
import os
import re
from dataclasses import dataclass, field
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from app.mock_provider import TemporaryProviderError
from app.schemas import ActionType, ProposedAction, SubscriptionPlan
from app.stripe_sandbox import NoRedirect, SandboxRejected


@dataclass(frozen=True)
class RazorpayClient:
    key_id: str
    secret: str = field(repr=False)

    def __post_init__(self):
        if not re.fullmatch(r"rzp_test_[A-Za-z0-9]+", self.key_id) or not self.secret:
            raise RuntimeError("Razorpay Test Mode requires an rzp_test_ key ID and its secret.")

    def request(self, path, *, method="GET", data=None, refund_key=None):
        credentials = base64.b64encode(f"{self.key_id}:{self.secret}".encode()).decode()
        headers = {"Authorization": f"Basic {credentials}"}
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode()
        if refund_key:
            headers["X-Refund-Idempotency"] = refund_key
        request = Request("https://api.razorpay.com/v1/" + path, data=body, headers=headers, method=method)
        try:
            with build_opener(NoRedirect()).open(request, timeout=6) as response:
                result = json.load(response)
        except HTTPError as exc:
            if exc.code in {409, 429} or exc.code >= 500:
                raise TemporaryProviderError("Razorpay Test Mode is temporarily unavailable. Retry the same case.") from exc
            raise SandboxRejected(f"Razorpay Test Mode rejected the request (HTTP {exc.code}).") from exc
        except (OSError, ValueError) as exc:
            raise TemporaryProviderError("Razorpay did not confirm the result. Retry the same case.") from exc
        if not isinstance(result, dict):
            raise TemporaryProviderError("Razorpay did not return a usable result.")
        return result


@dataclass(frozen=True)
class RazorpaySandbox:
    client: RazorpayClient
    subscription: str
    payment: str
    starter: str
    pro: str

    @classmethod
    def from_env(cls):
        client = RazorpayClient(os.getenv("RAZORPAY_KEY_ID", "").strip(), os.getenv("RAZORPAY_KEY_SECRET", "").strip())
        values = []
        for name, prefix in [("SUBSCRIPTION", "sub"), ("PAYMENT", "pay"), ("STARTER_PLAN", "plan"), ("PRO_PLAN", "plan")]:
            variable = f"RAZORPAY_TEST_{name}"
            value = os.getenv(variable, "").strip()
            if not re.fullmatch(prefix + r"_[A-Za-z0-9]+", value):
                raise RuntimeError(f"Set {variable} from your Razorpay Test Mode dashboard.")
            values.append(value)
        if values[-1] == values[-2]:
            raise RuntimeError("Starter and Pro must use distinct Razorpay test plans.")
        return cls(client, *values)

    def subscription_data(self):
        result = self.client.request(f"subscriptions/{self.subscription}")
        if result.get("id") != self.subscription or result.get("plan_id") not in {self.starter, self.pro}:
            raise SandboxRejected("The subscription does not match the configured test fixture.")
        return result

    def run_read_only(self, action: ProposedAction):
        if action.action_type != ActionType.SUBSCRIPTION_STATUS:
            return {"status": "not_supported", "provider": "razorpay_sandbox"}
        if action.customer_id != "demo-customer":
            return {"status": "not_found", "provider": "razorpay_sandbox"}
        result = self.subscription_data()
        return {"provider": "razorpay_sandbox", "status": result.get("status"),
                "plan": "Starter" if result["plan_id"] == self.starter else "Pro"}

    def execute(self, action: ProposedAction, case_id: str):
        if action.customer_id != "demo-customer":
            raise SandboxRejected("Only the configured demo customer can use Razorpay test actions.")
        if action.action_type == ActionType.SUBSCRIPTION_CHANGE and action.target_plan is not None:
            subscription = self.subscription_data()
            target = self.starter if action.target_plan == SubscriptionPlan.STARTER else self.pro
            if subscription["plan_id"] == target:
                return {"status": "already_on_plan", "plan": action.target_plan.value, "provider": "razorpay_sandbox"}
            if subscription.get("status") not in {"active", "authenticated"} or subscription.get("payment_method") in {"upi", "emandate"}:
                raise SandboxRejected("Use an authenticated or active test subscription authorised by test card.")
            updated = self.client.request(
                f"subscriptions/{self.subscription}", method="PATCH",
                data={"plan_id": target, "schedule_change_at": "now", "customer_notify": False},
            )
            if updated.get("id") != self.subscription or updated.get("plan_id") != target:
                raise TemporaryProviderError("Razorpay did not confirm the new plan. Retry the same case.")
            return {"status": "razorpay_subscription_updated", "plan": action.target_plan.value,
                    "provider": "razorpay_sandbox"}

        if action.action_type == ActionType.REFUND and action.reference_id == "order-demo-01":
            payment = self.client.request(f"payments/{self.payment}")
            if (payment.get("id") != self.payment or payment.get("currency") != "INR"
                or payment.get("amount") != action.amount_cents or payment.get("status") not in {"captured", "refunded"}):
                raise SandboxRejected("Use the full INR amount of the configured captured test payment.")
            key = f"payguard-refund-{case_id}"
            result = self.client.request(
                f"payments/{self.payment}/refund", method="POST",
                data={"amount": action.amount_cents, "speed": "normal"}, refund_key=key,
            )
            status = result.get("status")
            return {"status": "razorpay_refund_submitted" if status in {"processed", "pending"} else "rejected",
                    "provider": "razorpay_sandbox", "razorpay_status": status, "refund_id": result.get("id"),
                    "amount_cents": result.get("amount"), "idempotency_key": key}
        raise SandboxRejected("This action is outside the configured Razorpay test fixture.")
