# Payguard Support Agent — Build Plan

**Build window:** December 5–15, 2026  
**Goal:** Finish a small, demoable payment-support agent with strong safety boundaries. All payment behavior stays simulated.

| Target date | Milestone | What we want working |
|---|---|---|
| Dec 5 | Foundation and roadmap | FastAPI scaffold, typed actions, mock provider, policy gate, approval endpoint, audit log, and this plan. |
| Dec 6 | Request handling and idempotency | Clear request identifiers and duplicate-message handling so retries replay a result instead of running an action again. |
| Dec 7 | Supported support actions | Subscription lookup/change, dispute lookup, and refund requests with strict input validation and action-specific policies. |
| Dec 8 | Human review workflow | Approve or reject risky actions, show the proposed action and policy reason, and prevent decisions on closed cases. |
| Dec 9 | Reliable mock provider | Provider interface, realistic fake data, provider failures, and safe retry behavior. |
| Dec 10 | LLM action proposer | Add an LLM that proposes typed actions; keep policy enforcement and execution outside the model. |
| Dec 11 | Scenario evaluation | A repeatable scenario runner for routine, ambiguous, risky, duplicate, and prompt-injection requests; report success, policy violations, and escalation results. |
| Dec 12 | Support interface | Build a focused web screen for entering messages and seeing case status and proposed actions. |
| Dec 13 | Reviewer console | Add approval/rejection controls and a readable audit timeline for each case. |
| Dec 14 | Integration and polish | Connect the interface to FastAPI, improve errors and setup docs, and prepare the demo flow. |
| Dec 15 | Final demo and resume evidence | Run the scenario evaluation, capture real metrics, finalize the README and demo script, and write a resume bullet using measured results. |

Dates are targets for the build sequence. Commit each real, reviewable slice as it is completed; multiple commits on a day are fine, and no changes should be made just to create commit activity.

## Current status

- **Done:** Initial FastAPI, policy, mock-provider, approval, and audit-log scaffold.
- **Done:** Request idempotency reserves a key atomically, replays completed responses, and rejects key reuse with a different request body.
- **Done:** Approval retries return the saved outcome, and SQLite prevents duplicate simulated refunds across cases and restarts.
- **Done:** Subscription changes require approval and persist locally. Dispute lookups require an explicit reference, and refund proposals validate one order and one USD amount.
- **Done:** Reviewers can list pending cases, inspect the proposed action and evidence, and submit a final approval or rejection.
- **Done:** The mock provider has more demo customers, orders, and disputes, plus a refund scenario that rolls back on a temporary failure and can be retried on the same case.
- **Next:** Add the LLM action proposer behind the existing policy and review flow.
- **Not added yet:** LLM integration, web interface, and measured evaluation results.
