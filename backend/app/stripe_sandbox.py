"""Stripe API adapter for one explicitly configured sandbox fixture."""
import json
import os
import re
from dataclasses import dataclass
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.mock_provider import TemporaryProviderError
from app.schemas import ActionType, ProposedAction, SubscriptionPlan


class SandboxRejected(Exception):
    """Stripe or the local fixture checks rejected the operation."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_test_key(key):
    if not re.fullmatch(r"(?:sk|rk)_test_[A-Za-z0-9_]+", key):
        raise RuntimeError("Stripe sandbox mode requires a Stripe test secret or restricted key.")


def request_sandbox(key, path, *, data=None, idempotency_key=None):
    validate_test_key(key)
    headers = {"Authorization": f"Bearer {key}"}
    body = None
    if data is not None:
        if not idempotency_key:
            raise ValueError("Stripe writes require an idempotency key.")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["Idempotency-Key"] = idempotency_key
        body = urlencode(data).encode()
    request = Request("https://api.stripe.com/v1/" + path, data=body, headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=6) as response:
            result = json.load(response)
    except HTTPError as exc:
        if exc.code in {409, 429} or exc.code >= 500:
            raise TemporaryProviderError("Stripe sandbox is temporarily unavailable. Retry the same case.") from exc
        raise SandboxRejected(f"Stripe sandbox rejected the request (HTTP {exc.code}).") from exc
    except (OSError, ValueError) as exc:
        raise TemporaryProviderError("Stripe sandbox response could not be confirmed. Retry the same case.") from exc
    if not isinstance(result, dict) or result.get("livemode") is not False:
        raise SandboxRejected("Stripe did not return a sandbox object.")
    return result

@dataclass(frozen=True)
class StripeSandbox:
    key: str
    customer: str
    subscription: str
    charge: str
    starter_price: str
    pro_price: str

    @classmethod
    def from_env(cls):
        key = os.getenv("STRIPE_SECRET_KEY", "").strip()
        validate_test_key(key)
        fields = [
            ("STRIPE_TEST_CUSTOMER", "cus_"),
            ("STRIPE_TEST_SUBSCRIPTION", "sub_"),
            ("STRIPE_TEST_CHARGE", "ch_"),
            ("STRIPE_TEST_STARTER_PRICE", "price_"),
            ("STRIPE_TEST_PRO_PRICE", "price_"),
        ]
        values = []
        for name, prefix in fields:
            value = os.getenv(name, "").strip()
            if not re.fullmatch(prefix + r"[A-Za-z0-9]+", value):
                raise RuntimeError(f"Set {name} to an object ID from your Stripe sandbox.")
            values.append(value)
        if values[-1] == values[-2]:
            raise RuntimeError("Starter and Pro must use distinct sandbox prices.")
        return cls(key, *values)

    def request(self, path, *, data=None, idempotency_key=None):
        return request_sandbox(self.key, path, data=data, idempotency_key=idempotency_key)

    def subscription_data(self):
        result = self.request(f"subscriptions/{self.subscription}")
        if result.get("customer") != self.customer:
            raise SandboxRejected("The subscription does not belong to the configured sandbox customer.")
        items = result.get("items", {}).get("data", [])
        if len(items) != 1 or result["items"].get("has_more"):
            raise SandboxRejected("The demo requires a subscription with exactly one item.")
        return result, items[0]

    def run_read_only(self, action: ProposedAction):
        if action.action_type != ActionType.SUBSCRIPTION_STATUS:
            return {"status": "not_supported", "provider": "stripe_sandbox"}
        if action.customer_id != "demo-customer":
            return {"status": "not_found", "provider": "stripe_sandbox"}
        result, item = self.subscription_data()
        names = {self.starter_price: "Starter", self.pro_price: "Pro"}
        return {
            "provider": "stripe_sandbox",
            "status": result.get("status"),
            "plan": names.get(item.get("price", {}).get("id"), "Unmapped sandbox price"),
        }

    def execute(self, action: ProposedAction, case_id: str):
        if action.customer_id != "demo-customer":
            raise SandboxRejected("Only the configured demo customer can use Stripe sandbox actions.")
        key = f"payguard-{action.action_type.value}-{case_id}"
        if action.action_type == ActionType.SUBSCRIPTION_CHANGE and action.target_plan is not None:
            result, item = self.subscription_data()
            if result.get("status") not in {"active", "trialing"}:
                raise SandboxRejected("The sandbox subscription must be active or trialing.")
            target = self.starter_price if action.target_plan == SubscriptionPlan.STARTER else self.pro_price
            old_price = item.get("price", {}).get("id")
            if old_price not in {self.starter_price, self.pro_price}:
                raise SandboxRejected("The current sandbox price is outside the configured plans.")
            if old_price == target:
                return {"status": "already_on_plan", "plan": action.target_plan.value, "provider": "stripe_sandbox"}
            result = self.request(
                f"subscriptions/{self.subscription}",
                data={"items[0][id]": item["id"], "items[0][price]": target,
                      "items[0][quantity]": item.get("quantity", 1), "proration_behavior": "none"},
                idempotency_key=key,
            )
            if result.get("id") != self.subscription or not any(
                changed.get("price", {}).get("id") == target for changed in result.get("items", {}).get("data", [])
            ):
                raise TemporaryProviderError("Stripe did not confirm the requested plan. Retry the same case.")
            return {"status": "stripe_subscription_updated", "plan": action.target_plan.value,
                    "provider": "stripe_sandbox", "idempotency_key": key}

        if action.action_type == ActionType.REFUND and action.reference_id == "order-demo-01":
            charge = self.request(f"charges/{self.charge}")
            if (charge.get("customer") != self.customer or charge.get("currency") != "usd"
                or charge.get("amount_captured") != action.amount_cents or not charge.get("paid")):
                raise SandboxRejected("Use the full captured USD amount of the configured sandbox charge.")
            result = self.request("refunds", data={"charge": self.charge, "amount": action.amount_cents},
                                  idempotency_key=key)
            status = result.get("status")
            return {"status": "stripe_refund_submitted" if status in {"succeeded", "pending"} else "rejected",
                    "provider": "stripe_sandbox", "stripe_status": status, "refund_id": result.get("id"),
                    "amount_cents": result.get("amount"), "idempotency_key": key}
        raise SandboxRejected("This action is outside the configured sandbox fixture.")
