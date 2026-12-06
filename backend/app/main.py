from contextlib import asynccontextmanager
import hashlib
import json

from fastapi import FastAPI, Header, HTTPException

from app import audit
from app.agent import approve_action, handle_message
from app.schemas import ApprovalRequest, SupportMessage, SupportResponse


@asynccontextmanager
async def lifespan(_: FastAPI):
    audit.initialize()
    yield


app = FastAPI(
    title="Guarded Payment Support Agent",
    description="A local learning prototype. Every payment operation is simulated.",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": "mock_only"}


@app.post("/support/messages", response_model=SupportResponse)
def support_message(
    request: SupportMessage,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
    ),
) -> SupportResponse:
    case_id = None
    if idempotency_key is not None:
        idempotency_key = idempotency_key.strip()
        if not idempotency_key:
            raise HTTPException(status_code=422, detail="Idempotency-Key cannot be blank.")

        request_body = json.dumps(request.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        request_hash = hashlib.sha256(request_body.encode("utf-8")).hexdigest()
        claim = audit.claim_idempotency(idempotency_key, request_hash)

        if claim["status"] == "replay":
            audit.record(claim["case_id"], "idempotency_replayed", {})
            return SupportResponse.model_validate(claim["response"])
        if claim["status"] == "conflict":
            raise HTTPException(
                status_code=409,
                detail="This Idempotency-Key was already used with a different request body.",
            )
        if claim["status"] == "processing":
            raise HTTPException(
                status_code=409,
                detail="This request is already being processed. Retry with the same key.",
            )
        if claim["status"] == "failed":
            raise HTTPException(
                status_code=409,
                detail="The earlier attempt did not finish. Check its case audit before trying again.",
            )
        case_id = claim["case_id"]

    try:
        response = handle_message(request, case_id=case_id)
    except Exception:
        if idempotency_key is not None:
            audit.fail_idempotency(idempotency_key)
        raise

    if idempotency_key is not None:
        audit.complete_idempotency(idempotency_key, response.model_dump(mode="json"))
    return response


@app.post("/approvals/{case_id}/approve")
def approve(case_id: str, request: ApprovalRequest) -> dict:
    result = approve_action(case_id, request.reviewer, request.decision_note)
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail=result["message"])
    return result


@app.get("/cases/{case_id}/audit")
def case_audit(case_id: str) -> dict:
    events = audit.events_for(case_id)
    if not events:
        raise HTTPException(status_code=404, detail="No audit events found for this case.")
    return {"case_id": case_id, "events": events}
