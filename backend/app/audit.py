import json
import os
import sqlite3
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import uuid4


MOCK_DB = Path(os.getenv("PAYGUARD_DB_PATH") or Path(__file__).resolve().parent.parent / "agent.db")
STRIPE_DB = Path(os.getenv("PAYGUARD_STRIPE_DB_PATH") or Path(__file__).resolve().parent.parent / "stripe-sandbox.db")
RAZORPAY_DB = Path(os.getenv("PAYGUARD_RAZORPAY_DB_PATH") or Path(__file__).resolve().parent.parent / "razorpay-sandbox.db")
CHECKOUT_DB = Path(os.getenv("PAYGUARD_CHECKOUT_DB_PATH") or Path(__file__).resolve().parent.parent / "razorpay-checkout.db")
DB_PATH = {
    "stripe_sandbox": STRIPE_DB, "razorpay_sandbox": RAZORPAY_DB, "razorpay_checkout": CHECKOUT_DB,
}.get(os.getenv("PAYGUARD_PROVIDER"), MOCK_DB)

REQUEST_DB: ContextVar[Path | None] = ContextVar("request_db", default=None)


def _connect() -> sqlite3.Connection:
    connection = sqlite3.connect(REQUEST_DB.get() or DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def initialize() -> None:
    with _connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            case_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS pending_approvals (
            case_id TEXT PRIMARY KEY,
            action_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS audit_events_case_type ON audit_events (case_id, event_type, id)")
        db.execute("""CREATE TABLE IF NOT EXISTS idempotency_records (
            idempotency_key TEXT PRIMARY KEY,
            request_hash TEXT NOT NULL,
            case_id TEXT NOT NULL,
            status TEXT NOT NULL,
            response_json TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS simulated_dispute_escalations (
            reference_id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS simulated_refunds (
            order_id TEXT PRIMARY KEY,
            amount_cents INTEGER NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS simulated_subscription_plans (
            customer_id TEXT PRIMARY KEY,
            plan TEXT NOT NULL
        )""")
        db.execute("""INSERT OR IGNORE INTO simulated_refunds (order_id, amount_cents)
            SELECT json_extract(p.action_json, '$.reference_id'),
                   json_extract(e.details_json, '$.result.amount_cents')
            FROM pending_approvals p JOIN audit_events e ON p.case_id = e.case_id
            WHERE e.event_type = 'mock_refund_result'
            AND json_extract(e.details_json, '$.result.status') = 'simulated_refund_complete'
        """)


def claim_idempotency(idempotency_key: str, request_hash: str) -> dict[str, Any]:
    """Atomically reserve a key, or return the existing request state."""
    with _connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT request_hash, case_id, status, response_json FROM idempotency_records WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if row:
            if row["request_hash"] != request_hash:
                return {"status": "conflict", "case_id": row["case_id"]}
            if row["status"] == "completed":
                return {
                    "status": "replay",
                    "case_id": row["case_id"],
                    "response": json.loads(row["response_json"]),
                }
            return {"status": row["status"], "case_id": row["case_id"]}

        case_id = str(uuid4())
        db.execute(
            "INSERT INTO idempotency_records (idempotency_key, request_hash, case_id, status) VALUES (?, ?, ?, 'processing')",
            (idempotency_key, request_hash, case_id),
        )
        return {"status": "new", "case_id": case_id}


def complete_idempotency(idempotency_key: str, response: dict[str, Any]) -> None:
    with _connect() as db:
        db.execute(
            "UPDATE idempotency_records SET status = 'completed', response_json = ? WHERE idempotency_key = ?",
            (json.dumps(response, sort_keys=True), idempotency_key),
        )


def fail_idempotency(idempotency_key: str) -> None:
    with _connect() as db:
        db.execute(
            "UPDATE idempotency_records SET status = 'failed' WHERE idempotency_key = ? AND status = 'processing'",
            (idempotency_key,),
        )


def record(case_id: str, event_type: str, details: dict[str, Any]) -> None:
    with _connect() as db:
        insert_event(db, case_id, event_type, details)


def insert_event(db: sqlite3.Connection, case_id: str, event_type: str, details: dict[str, Any]) -> None:
    db.execute(
        "INSERT INTO audit_events (case_id, event_type, details_json) VALUES (?, ?, ?)",
        (case_id, event_type, json.dumps(details, sort_keys=True)),
    )


def create_approval(case_id: str, action: dict[str, Any], policy_reason: str) -> None:
    with closing(_connect()) as db, db:
        db.execute(
            "INSERT INTO pending_approvals (case_id, action_json) VALUES (?, ?)",
            (case_id, json.dumps(action, sort_keys=True)),
        )
        insert_event(db, case_id, "approval_requested", {"reason": policy_reason})


def list_approval_cases(case_id: str | None = None, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Read saved proposals alongside the evidence recorded at intake."""
    criteria = "p.status = 'pending'" if case_id is None else "p.case_id = ?"
    params = (limit, offset) if case_id is None else (case_id, 1, 0)
    with read_connection() as db:
        rows = db.execute(
            f"""SELECT p.case_id, p.action_json, p.status,
                       json_extract(request.details_json, '$.reason') AS policy_reason,
                       json_extract(message.details_json, '$.message') AS source_message,
                       COALESCE(request.created_at, message.created_at) AS requested_at
                FROM pending_approvals p
                LEFT JOIN audit_events request ON request.id = (
                    SELECT id FROM audit_events WHERE case_id = p.case_id AND event_type = 'approval_requested'
                    ORDER BY id DESC LIMIT 1
                )
                LEFT JOIN audit_events message ON message.id = (
                    SELECT id FROM audit_events WHERE case_id = p.case_id AND event_type = 'message_received'
                    ORDER BY id ASC LIMIT 1
                )
                WHERE {criteria}
                ORDER BY requested_at ASC, p.case_id ASC LIMIT ? OFFSET ?""",
            params,
        ).fetchall()
    cases = []
    for row in rows:
        case = dict(row)
        case["action"] = json.loads(case.pop("action_json"))
        cases.append(case)
    return cases


@contextmanager
def read_connection():
    with closing(_connect()) as db:
        yield db


@contextmanager
def approval_transaction():
    with closing(_connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def get_approval(db: sqlite3.Connection, case_id: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM pending_approvals WHERE case_id = ?", (case_id,)).fetchone()


def provider_attempt_failed(db: sqlite3.Connection, case_id: str) -> bool:
    return db.execute(
        "SELECT 1 FROM audit_events WHERE case_id = ? AND event_type = 'mock_provider_unavailable' LIMIT 1",
        (case_id,),
    ).fetchone() is not None


def reviewer_approved(db: sqlite3.Connection, case_id: str) -> bool:
    row = db.execute(
        """SELECT json_extract(details_json, '$.approved') AS approved
        FROM audit_events WHERE case_id = ? AND event_type = 'human_approval_recorded'
        ORDER BY id DESC LIMIT 1""",
        (case_id,),
    ).fetchone()
    # Older closed cases could only be processed through approval.
    return row is None or bool(row["approved"])


def finish_approval(db: sqlite3.Connection, case_id: str, response: dict[str, Any]) -> None:
    db.execute("UPDATE pending_approvals SET status = ? WHERE case_id = ?", (response["status"], case_id))
    insert_event(db, case_id, "approval_completed", response)


def approval_response(db: sqlite3.Connection, case_id: str, status: str) -> dict[str, Any]:
    row = db.execute(
        """SELECT event_type, details_json FROM audit_events
        WHERE case_id = ? AND event_type IN ('approval_completed', 'mock_refund_result', 'mock_tool_blocked')
        ORDER BY id DESC LIMIT 1""",
        (case_id,),
    ).fetchone()
    if row and row["event_type"] == "approval_completed":
        return json.loads(row["details_json"])
    if row and row["event_type"] == "mock_refund_result":
        return {"status": status, "result": json.loads(row["details_json"])["result"]}
    return {"status": status, "message": "This case has already been decided."}


def events_for(case_id: str) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = db.execute(
            "SELECT id, case_id, event_type, details_json, created_at FROM audit_events WHERE case_id = ? ORDER BY id",
            (case_id,),
        ).fetchall()
    return [
        {"id": row["id"], "case_id": row["case_id"], "event_type": row["event_type"],
         "details": json.loads(row["details_json"]), "created_at": row["created_at"]}
        for row in rows
    ]
