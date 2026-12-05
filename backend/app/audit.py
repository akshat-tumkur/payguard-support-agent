import json
import sqlite3
from pathlib import Path
from typing import Any
from uuid import uuid4


DB_PATH = Path(__file__).resolve().parent.parent / "agent.db"


def _connect() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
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
        db.execute("""CREATE TABLE IF NOT EXISTS idempotency_records (
            idempotency_key TEXT PRIMARY KEY,
            request_hash TEXT NOT NULL,
            case_id TEXT NOT NULL,
            status TEXT NOT NULL,
            response_json TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")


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
        db.execute(
            "INSERT INTO audit_events (case_id, event_type, details_json) VALUES (?, ?, ?)",
            (case_id, event_type, json.dumps(details, sort_keys=True)),
        )


def create_approval(case_id: str, action: dict[str, Any]) -> None:
    with _connect() as db:
        db.execute(
            "INSERT INTO pending_approvals (case_id, action_json) VALUES (?, ?)",
            (case_id, json.dumps(action, sort_keys=True)),
        )


def get_approval(case_id: str) -> dict[str, Any] | None:
    with _connect() as db:
        row = db.execute("SELECT * FROM pending_approvals WHERE case_id = ?", (case_id,)).fetchone()
    if row is None:
        return None
    return {"case_id": row["case_id"], "action": json.loads(row["action_json"]), "status": row["status"]}


def set_approval_status(case_id: str, status: str) -> None:
    with _connect() as db:
        db.execute("UPDATE pending_approvals SET status = ? WHERE case_id = ?", (status, case_id))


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
