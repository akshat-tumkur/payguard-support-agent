from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import audit
from app.agent import handle_message, provider_mode, review_action
from app.stripe_sandbox import StripeSandbox
from app.public_demo import isolate_demo
from app.schemas import ApprovalRequest, RejectionRequest, ReviewCase, SupportMessage, SupportResponse


@asynccontextmanager
async def lifespan(_: FastAPI):
    if os.getenv("PAYGUARD_PUBLIC_DEMO") != "1":
        mode = provider_mode()
        if mode == "stripe_sandbox":
            StripeSandbox.from_env()
        elif mode != "mock_only":
            raise RuntimeError("Unknown PAYGUARD_PROVIDER.")
        audit.initialize()
    yield


app = FastAPI(
    title="Guarded Payment Support Agent",
    description="A local learning prototype. Every payment operation is simulated.",
    version="0.1.0",
    lifespan=lifespan,
)


app.middleware("http")(isolate_demo)

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def console() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": provider_mode()}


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


@app.get("/approvals", response_model=list[ReviewCase])
def pending_approvals(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)) -> list[dict]:
    return audit.list_approval_cases(limit=limit, offset=offset)


@app.get("/approvals/{case_id}", response_model=ReviewCase)
def review_case(case_id: str) -> dict:
    cases = audit.list_approval_cases(case_id=case_id)
    if not cases:
        raise HTTPException(status_code=404, detail="No approval request exists for this case.")
    return cases[0]


def submit_review(case_id: str, request: ApprovalRequest, *, approved: bool) -> dict:
    result = review_action(case_id, request.reviewer, request.decision_note, approved=approved)
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail=result["message"])
    if result["status"] == "decision_conflict":
        raise HTTPException(status_code=409, detail=result["message"])
    if result["status"] == "provider_unavailable":
        raise HTTPException(status_code=503, detail={**result, "case_id": case_id})
    return result


@app.post("/approvals/{case_id}/approve")
def approve(case_id: str, request: ApprovalRequest) -> dict:
    return submit_review(case_id, request, approved=True)


@app.post("/approvals/{case_id}/reject")
def reject(case_id: str, request: RejectionRequest) -> dict:
    return submit_review(case_id, request, approved=False)


@app.get("/cases/{case_id}/audit")
def case_audit(case_id: str) -> dict:
    events = audit.events_for(case_id)
    if not events:
        raise HTTPException(status_code=404, detail="No audit events found for this case.")
    return {"case_id": case_id, "events": events}
