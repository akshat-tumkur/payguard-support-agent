"""Checkout actions for Razorpay accounts with Payments and Payment Links access."""
import os
import re
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from app import audit
from app.mock_provider import TemporaryProviderError
from app.razorpay_sandbox import RazorpayClient, SandboxRejected
from app.schemas import ActionType, ProposedAction

LINK_ID = re.compile(r"plink_[A-Za-z0-9]+")
PAYMENT_ID = re.compile(r"pay_[A-Za-z0-9]+")
CREATE_AMOUNT_PAISE = 2500


@dataclass(frozen=True)
class RazorpayCheckout:
    client: RazorpayClient
    paid_fixture: str | None

    @classmethod
    def from_env(cls):
        client = RazorpayClient(os.getenv("RAZORPAY_KEY_ID", "").strip(),
                                os.getenv("RAZORPAY_KEY_SECRET", "").strip())
        fixture = os.getenv("RAZORPAY_TEST_PAYMENT_LINK", "").strip()
        if fixture and not LINK_ID.fullmatch(fixture):
            raise RuntimeError("RAZORPAY_TEST_PAYMENT_LINK must be a Test Mode Payment Link ID.")
        return cls(client, fixture or None)

    def execute(self, action: ProposedAction, case_id: str):
        if (action.customer_id != "demo-customer" or action.action_type != ActionType.CHECKOUT_CREATE
                or action.amount_cents != CREATE_AMOUNT_PAISE):
            raise SandboxRejected("Checkout creation is limited to the ₹25 demo fixture.")
        reference = "pg-" + case_id.replace("-", "")
        query = urlencode({"reference_id": reference})
        listing = self.client.request("payment_links?" + query)
        items = listing.get("payment_links", listing.get("items"))
        if not isinstance(items, list):
            raise TemporaryProviderError("Razorpay did not confirm the checkout replay lookup.")
        matches = [link for link in items if link.get("reference_id") == reference]
        if len(matches) > 1:
            raise SandboxRejected("Razorpay returned multiple links for the same case.")
        if matches:
            link = matches[0]
        else:
            link = self.client.request("payment_links", method="POST", data={
                "amount": CREATE_AMOUNT_PAISE, "currency": "INR", "accept_partial": False,
                "description": "Payguard TEST checkout", "reference_id": reference,
                "notify": {"sms": False, "email": False}, "reminder_enable": False,
            })
        if (link.get("reference_id") != reference or link.get("amount") != CREATE_AMOUNT_PAISE
                or link.get("currency") != "INR" or not LINK_ID.fullmatch(link.get("id") or "")):
            raise TemporaryProviderError("Razorpay did not confirm the matching checkout.")
        url = urlsplit(link.get("short_url") or "")
        if url.scheme != "https" or url.netloc not in {"rzp.io", "rzp.me", "razorpay.com"}:
            raise SandboxRejected("Razorpay did not return an expected checkout address.")
        return {"status": "razorpay_checkout_ready", "provider": "razorpay_checkout",
                "link_id": link["id"], "checkout_url": url.geturl(), "reference_id": reference,
                "created": not matches}

    def _link_for(self, case_reference: str | None):
        if case_reference == "fixture":
            return self.paid_fixture
        if case_reference:
            for event in reversed(audit.events_for(case_reference)):
                if event["event_type"] != "razorpay_checkout_action_result":
                    continue
                result = event["details"].get("result") or {}
                link_id = result.get("link_id") or ""
                if result.get("status") == "razorpay_checkout_ready" and LINK_ID.fullmatch(link_id):
                    return link_id
        return None

    def run_read_only(self, action: ProposedAction):
        if action.action_type not in {ActionType.CHECKOUT_STATUS, ActionType.PAYMENT_STATUS}:
            raise SandboxRejected("This account's checkout mode supports checkout and payment lookups only.")
        link_id = self._link_for(action.reference_id) if action.customer_id == "demo-customer" else None
        if not link_id:
            return {"status": "not_found", "provider": "razorpay_checkout"}
        link = self.client.request("payment_links/" + link_id)
        if link.get("id") != link_id or link.get("currency") != "INR" or link.get("amount") != CREATE_AMOUNT_PAISE:
            raise SandboxRejected("The payment link does not match the test fixture.")
        if action.action_type == ActionType.CHECKOUT_STATUS:
            return {"status": link.get("status"), "link_id": link_id, "provider": "razorpay_checkout"}
        payments = link.get("payments") or []
        if link.get("status") != "paid" or len(payments) != 1:
            return {"status": "awaiting_payment", "provider": "razorpay_checkout"}
        payment_id = payments[0].get("payment_id") or ""
        if not PAYMENT_ID.fullmatch(payment_id):
            raise SandboxRejected("Razorpay did not return a matching payment ID.")
        payment = self.client.request("payments/" + payment_id)
        if (payment.get("id") != payment_id or payment.get("currency") != "INR"
                or payment.get("amount") != CREATE_AMOUNT_PAISE):
            raise SandboxRejected("The payment does not match the test fixture.")
        return {"status": payment.get("status"), "payment_id": payment_id,
                "amount_paise": payment["amount"], "provider": "razorpay_checkout"}
