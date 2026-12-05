from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from app import audit
from app.agent import approve_refund, handle_message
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
def support_message(request: SupportMessage) -> SupportResponse:
    return handle_message(request)


@app.post("/approvals/{case_id}/approve")
def approve(case_id: str, request: ApprovalRequest) -> dict:
    result = approve_refund(case_id, request.reviewer, request.decision_note)
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail=result["message"])
    return result


@app.get("/cases/{case_id}/audit")
def case_audit(case_id: str) -> dict:
    events = audit.events_for(case_id)
    if not events:
        raise HTTPException(status_code=404, detail="No audit events found for this case.")
    return {"case_id": case_id, "events": events}
