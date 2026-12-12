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
