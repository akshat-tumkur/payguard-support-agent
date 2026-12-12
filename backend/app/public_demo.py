"""Isolate hosted demo visitors in short lived SQLite sessions."""
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from threading import Lock

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app import audit

COOKIE = "payguard_demo"
SESSION_TTL = 2 * 60 * 60
MAX_SESSIONS = 300
SESSION_ID = re.compile(r"[0-9a-f]{48}")
SESSION_DIR = Path(tempfile.gettempdir()) / "payguard-demo"
SESSION_LOCK = Lock()
SESSION_ROUTES = ("/support/", "/approvals", "/cases/")


def new_session() -> str | None:
    with SESSION_LOCK:
        SESSION_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        active = 0
        for path in SESSION_DIR.glob("*.db"):
            if time.time() - path.stat().st_mtime > SESSION_TTL:
                path.unlink()
            else:
                active += 1
        if active >= MAX_SESSIONS:
            return None

        session = secrets.token_hex(24)
        path = SESSION_DIR / f"{session}.db"
        token = audit.REQUEST_DB.set(path)
        try:
            audit.initialize()
        finally:
            audit.REQUEST_DB.reset(token)
        return session


async def isolate_demo(request: Request, call_next):
    if os.getenv("PAYGUARD_PUBLIC_DEMO") != "1":
        return await call_next(request)

    session = request.cookies.get(COOKIE, "")
    path = SESSION_DIR / f"{session}.db" if SESSION_ID.fullmatch(session) else None
    active = path is not None and path.is_file()
    if request.url.path == "/" and request.method == "GET":
        if active:
            response = await call_next(request)
        else:
            session = await run_in_threadpool(new_session)
            if session is None:
                return JSONResponse({"detail": "The demo is at capacity. Try again later."}, status_code=503)
            response = await call_next(request)
            response.set_cookie(COOKIE, session, max_age=SESSION_TTL, secure=True, httponly=True, samesite="strict")
        response.headers["Cache-Control"] = "no-store"
        return response

    if request.url.path.startswith(SESSION_ROUTES):
        if not active:
            return JSONResponse({"detail": "Open the demo home page to start a new session."}, status_code=403)
        token = audit.REQUEST_DB.set(path)
        try:
            response = await call_next(request)
        finally:
            audit.REQUEST_DB.reset(token)
        response.headers["Cache-Control"] = "no-store"
        return response

    return await call_next(request)
