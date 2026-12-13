# Payguard Support Agent

Payguard is a local FastAPI demo for AI-assisted payment support. It routes synthetic requests through a Python policy gate, a human review queue for payment changes, and a SQLite audit timeline.

## What it does

1. Accepts a support message.
2. Turns a small set of supported requests into a typed action proposal.
3. Checks that proposal with ordinary Python policy rules.
4. Automatically runs safe read-only actions; holds refunds and subscription changes for human approval.
5. Records decisions and tool calls in a local SQLite audit log.

Payguard runs locally with a rules-based intent planner by default. An optional Gemini planner can classify the same synthetic requests into the supported action types. Python extracts the arguments and applies the same policy and approval requirements in either mode.

## Run locally

Use Python 3.11 or later. From the project root, run the commands for your operating system.

### Windows PowerShell

```bash
cd backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload
```

### macOS / Linux

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open [the support console](http://127.0.0.1:8000/) in your browser. [Interactive API docs](http://127.0.0.1:8000/docs) are available alongside the console.

## Demo in 90 seconds

1. Choose **Check plan** and select **Submit request**. The demo account returns its current plan.
2. Choose **Refund with retry** and submit it. The reviewer sees the proposed $18 refund and the policy reason. The audit timeline shows the request awaiting approval.
3. Select **Approve**. The mock provider times out, SQLite rolls back the attempted refund, and the case stays in the queue. Select **Approve** again to complete it.
4. Open the audit timeline for the failure and successful retry. To show rejection, submit another case and reject it with a reason.

The timeout fixture works once per database. To run the demo again against an empty database, set `PAYGUARD_DB_PATH` to a new filename before starting the server. For example, use `$env:PAYGUARD_DB_PATH = "demo-run-2.db"` in PowerShell or `export PAYGUARD_DB_PATH=demo-run-2.db` on macOS or Linux.

## Evaluation

From `backend`, run:

```bash
python -m pip install -r requirements-dev.txt
python evaluate.py
```

The offline run passed **9 workflow scenarios and 4 Gemini adapter checks**. It covers read-only access, approval and rejection, duplicate intake, duplicate refunds, and timeout recovery. The adapter checks use stubbed Gemini responses to verify that model output goes through validation and human review. They measure app behavior with those responses, not live model accuracy. Set the Gemini variables below before running the suite to evaluate the live planner on the workflow cases.

**Resume bullet:** Built Payguard, a simulated payment support console using FastAPI, SQLite, and optional Gemini intent classification. Implemented human approval, idempotency, and audited retry handling, verified across 9 offline workflow scenarios and 4 stubbed Gemini adapter checks.

## Enable Gemini planning

Set `PAYGUARD_PLANNER=gemini` and `GEMINI_API_KEY` in the shell before starting the server. In PowerShell, use `$env:PAYGUARD_PLANNER = "gemini"` and set `$env:GEMINI_API_KEY` in that same session. The default model is `gemini-3.1-flash-lite`, overrideable through `PAYGUARD_GEMINI_MODEL`.

Use synthetic messages in this mode. Payguard sends the message text to Gemini and keeps the separate customer ID field, saved case records, provider access, and approval decisions inside the application. The audit timeline records which planner classified the intent. If Gemini fails or returns invalid output, the request yields `planner_unavailable`. After fixing the configuration, submit a new request with a fresh idempotency key, or restart with `PAYGUARD_PLANNER=rules` for the offline demo.

## Example

Pass the same `Idempotency-Key` when retrying the same request. The API returns the original response instead of opening another case. Reusing that key with a different request body returns `409 Conflict`.

```bash
curl -X POST http://127.0.0.1:8000/support/messages \
  -H 'Idempotency-Key: demo-subscription-check-001' \
  -H 'Content-Type: application/json' \
  -d '{"customer_id":"demo-customer","message":"Can you check my subscription status?"}'
```

Try a refund request next. It is created as pending approval and does not execute until a reviewer approves it.

```bash
curl -X POST http://127.0.0.1:8000/support/messages \
  -H 'Content-Type: application/json' \
  -d '{"customer_id":"demo-customer","message":"Please refund $25 for order-demo-01"}'
```

Copy the returned `case_id`, then approve the simulated refund:

```bash
curl -X POST http://127.0.0.1:8000/approvals/CASE_ID/approve \
  -H 'Content-Type: application/json' \
  -d '{"reviewer":"demo-reviewer","decision_note":"Approved for the local demo"}'
```

View the append-only event history at `GET /cases/CASE_ID/audit`.

For a subscription change, send `Switch my subscription to Pro` as `demo-customer`, then approve the returned case through the same approval endpoint. A subsequent `Check my subscription status` request with a fresh idempotency key shows the saved plan. The demo supports Starter and Pro.

For dispute status, include one explicit reference such as `Check dispute case-demo-01`. For refunds, include one order reference and one USD amount (for example, `$25.00`). Requests that mention multiple action types ask for clarification.

If the approval response gets lost, repeat the approval request with the same case ID to retrieve the saved result. SQLite commits the simulated refund, final approval status, and audit events together. The demo allows one simulated refund per order, even if two different cases request it.

## Reviewer API

To try a temporary provider failure, request `Refund $18 for order-demo-retry` as `demo-customer` on a fresh demo database. The first approval returns HTTP `503` and rolls back the attempted refund. The case stays pending and the audit log records the failure. Approve the same case again to complete the refund. A later repeat returns the saved result.

- `GET /approvals?limit=50&offset=0` lists pending cases with the proposed action, policy reason, original message, and request time.
- `GET /approvals/CASE_ID` shows one case, including its status after review.
- `POST /approvals/CASE_ID/approve` accepts a reviewer and an optional decision note.
- `POST /approvals/CASE_ID/reject` accepts a reviewer and a required decision note, for example `{"reviewer":"demo-reviewer","decision_note":"Amount could not be confirmed"}`.

The first recorded reviewer decision wins. Retrying the same decision returns its saved outcome. Submitting the opposite decision returns `409 Conflict`. Reviewer names are demo labels supplied by the caller. Run the prototype locally with synthetic data.

## Safety boundary

- All provider data is fake. Simulated refunds are stored in local SQLite so restarting the server preserves them.
- There is no payment SDK, live key, card data, or real customer information.
- The API rejects unknown action types and malformed amounts.
- Refunds and subscription changes require a reviewer.
- The audit table is append-only through the application code.

This is a learning prototype, not a production payment system.

## Stripe sandbox integration

The public portfolio demo uses the mock provider. To provision the test data automatically, run `python stripe_demo.py` from `backend` after installing the requirements. Enter your sandbox test key in the hidden terminal prompt. The script creates the synthetic customer, plans, subscription and separate $25 test charge, then starts Payguard on localhost. If provisioning is interrupted, rerun with `--run-id` and the printed ID to reuse the same Stripe idempotency keys.

To supply existing test objects instead, open a Stripe sandbox and create one synthetic customer, two recurring USD Prices at the same billing interval, and one active subscription with a single item on the Starter price. Create a separate captured USD test charge for that same customer using Stripe's test payment data. The repository maps `demo-customer` and `order-demo-01` to these configured sandbox objects.

Set these environment variables before starting the backend:

| Variable | Value |
|---|---|
| `PAYGUARD_PROVIDER` | `stripe_sandbox` |
| `STRIPE_SECRET_KEY` | Sandbox secret or restricted test key with subscription read/write, charge read, and refund write access |
| `STRIPE_TEST_CUSTOMER` | Sandbox customer ID (`cus_…`) |
| `STRIPE_TEST_SUBSCRIPTION` | Sandbox subscription ID (`sub_…`) |
| `STRIPE_TEST_CHARGE` | Separate captured sandbox charge ID (`ch_…`) |
| `STRIPE_TEST_STARTER_PRICE` | Starter sandbox Price ID (`price_…`) |
| `STRIPE_TEST_PRO_PRICE` | Pro sandbox Price ID (`price_…`) |

Use a local shell for the secret. The app refuses live keys at startup, checks Stripe's sandbox flag on returned objects, and stores sandbox cases in a separate `backend/stripe-sandbox.db`. For the demo, run locally with the default Uvicorn loopback binding.

1. Submit **Check my subscription status** as `demo-customer`. Confirm the plan matches the Stripe Dashboard.
2. Submit **Switch my subscription to Pro**, then approve it. Verify the new price in Stripe, with proration disabled.
3. Submit **Refund $25 for order-demo-01** for a $25 fixture, or substitute the fixture's full captured amount. Approve the case and confirm the refund status in Stripe. Use a fresh sandbox charge for a new refund demonstration.

The contract checks run through FastAPI with stubbed Stripe HTTP responses. From `backend`, run `python test_stripe_sandbox.py` after installing `requirements-dev.txt`. Live sandbox verification requires your account and fixture objects. Stripe mode covers these three actions. Dispute status remains available in the mock demo.

## Razorpay Test Mode

From `backend`, run `python razorpay_demo.py`. Enter the `rzp_test_` key ID and its secret in the hidden prompts. The script uses Test Mode credentials to create two INR plans, a subscription, and a separate ₹25 Payment Link, then prints two test checkout URLs. Use Razorpay's [subscription test card instructions](https://razorpay.com/docs/payments/subscriptions/test/) to authorise the subscription by **Card**. Complete the separate payment using [test payment details](https://razorpay.com/docs/payments/payments/test-card-details/). After both succeed, return to the terminal and press Enter. The script starts the console on localhost using its own scenario database.

Run these actions as the default demo customer:

1. **Check plan** to fetch the subscription.
2. **Change plan**, then **Approve**, to apply the test Pro plan. The app checks the current plan before attempting an update.
3. **Refund test payment**, then **Approve**, to refund the captured ₹25 fixture. The refund request uses Razorpay's idempotency header so retrying the same case reuses the same key.

To load a downloaded test key CSV locally and verify all three actions after the test checkouts, run `python razorpay_demo.py --keys-csv PATH_TO_CSV --verify` from `backend`. This verifies the Starter lookup, approves the plan change and submits the test refund, then exits. Keep the CSV outside your Git repository.

If you already have sandbox fixtures, run Uvicorn with `PAYGUARD_PROVIDER=razorpay_sandbox`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_TEST_SUBSCRIPTION`, `RAZORPAY_TEST_PAYMENT`, `RAZORPAY_TEST_STARTER_PLAN`, and `RAZORPAY_TEST_PRO_PLAN` set locally. Use a single authenticated or active card subscription and a separate captured INR payment. The public demo uses mock mode.

### Checkout-only Razorpay accounts

Use `PAYGUARD_PROVIDER=razorpay_checkout` on a private instance with `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` set to Test Mode credentials. The optional `RAZORPAY_TEST_PAYMENT_LINK` is an existing paid ₹25 test link. This profile uses Payment Links and Payments, so it does not depend on Razorpay Plans or Subscriptions access.

- **Create test checkout for ₹25** opens a case for approval. Approval creates a test-only Payment Link with a unique reference derived from the case ID. Payguard checks that reference for an existing link before retrying creation.
- **Check checkout status for CASE_ID** retrieves the link created by that approval. Use `fixture` in place of the case ID to inspect the configured test link.
- **Check payment status for CASE_ID** fetches the payment associated with the paid link. The `fixture` alias works here too.

Run `python verify_razorpay_checkout.py` from `backend` with a paid fixture configured to verify the three application actions with real Razorpay Test Mode responses. The script creates a fresh checkout link and reads the payment from the separately configured paid test fixture.

#### Verified Razorpay results — December 13, 2026

| Live Test Mode action through Payguard | Observed result |
| --- | --- |
| Create checkout after reviewer approval | Razorpay created a new ₹25 link. Repeating the approval returned the saved result. |
| Fetch checkout status | Razorpay returned the same link with status `created`. |
| Fetch payment status | Razorpay returned the captured ₹25 payment associated with the separately configured paid test link. |

The private run passed **3 out of 3 checkout actions**. The single mutating action entered the approval queue, completed after approval, and produced a stored audit event. The public demo uses simulated operations. The separate Razorpay subscription profile and refund path have stubbed checks; this account returned HTTP 401 for Plans and Subscriptions and HTTP 400 for refund creation.

### Manabi acceptance evidence

The [public demo](https://payguard-production-4a794129.up.railway.app/) now includes checkout help, plan changes, refunds, and dispute lookup and escalation. All writes go through review. A dispute escalation records a simulated handoff to a specialist, and the dispute status reflects that handoff.

Run `python evaluate_manabi.py` from `backend` with the development dependencies installed. The December 13 offline run passed **13/13 scenarios**, escalated **6/6 risky requests**, observed **0 unauthorized mutations**, and passed **19/19 idempotent replay checks**. These numbers describe the scripted rules-mode suite, including a customer claiming their own refund approval. They do not measure live Gemini or guarantee prompt-injection resistance outside the suite. The separate private Razorpay run above verified three real test API actions for checkout.

**Provider limits observed:** Razorpay returned HTTP 401 for Plans and Subscriptions and HTTP 400 for refund creation on the available account. Those writes remain simulated in the public demo. No live Gemini credentials were used for this acceptance run.
