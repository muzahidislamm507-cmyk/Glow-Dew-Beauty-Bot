from __future__ import annotations

import hmac
import json
import logging
import os
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field

from app.email_service import send_handoff_email
from app.orders import build_router
from app.admin import build_admin_router
from app.rag import GlowDewRAG

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR_VALUE = Path(os.getenv("DATA_DIR", str(BASE_DIR / ".runtime_data")))
DATA_DIR = DATA_DIR_VALUE if DATA_DIR_VALUE.is_absolute() else (BASE_DIR / DATA_DIR_VALUE).resolve()
STATIC_DIR = BASE_DIR / "static"
KNOWLEDGE_BASE_PATH = BASE_DIR / "data" / "knowledge_base.md"
HANDOFF_LOG_PATH = Path(os.getenv("HANDOFF_LOG_PATH", str(DATA_DIR / "handoffs.jsonl")))
ADMIN_KEY = os.getenv("ADMIN_KEY", "").strip()
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "30"))

app = FastAPI(title="Glow & Dew Beauty RAG Bot", version="1.1.0")

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_rag_instance: GlowDewRAG | None = None
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


def _admin_key_is_configured() -> bool:
    placeholder_values = {"", "change_this_admin_key", "your_admin_key", "replace_with_a_long_random_secret"}
    return ADMIN_KEY not in placeholder_values and len(ADMIN_KEY) >= 24


def _require_admin(x_admin_key: str | None) -> None:
    if not _admin_key_is_configured():
        raise HTTPException(status_code=503, detail="Admin access is not configured on this server.")
    if not x_admin_key or not hmac.compare_digest(x_admin_key, ADMIN_KEY):
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.on_event("startup")
async def validate_admin_configuration() -> None:
    if not _admin_key_is_configured():
        raise RuntimeError(
            "ADMIN_KEY is missing, too short, or still a placeholder. "
            "Set a unique secret of at least 24 characters before starting the server."
        )


def get_rag() -> GlowDewRAG:
    global _rag_instance
    if _rag_instance is None:
        _rag_instance = GlowDewRAG(
            kb_path=str(KNOWLEDGE_BASE_PATH),
            index_dir=str(DATA_DIR / ".rag_index"),
            api_key=os.getenv("GEMINI_API_KEY"),
            chat_model=os.getenv("GEMINI_CHAT_MODEL", "gemini-3.5-flash-lite"),
            embedding_model=os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"),
        )
    return _rag_instance


def _check_rate_limit(client_ip: str) -> None:
    now = time.time()
    bucket = _rate_buckets[client_ip]
    while bucket and now - bucket[0] > 60.0:
        bucket.popleft()
    if len(bucket) >= RATE_LIMIT_PER_MIN:
        raise HTTPException(status_code=429, detail="Too many requests. Please wait a minute.")
    bucket.append(now)


app.include_router(build_router(DATA_DIR / "orders.json", _check_rate_limit, _require_admin))
app.include_router(build_admin_router(DATA_DIR, _check_rate_limit))


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=12)


class HandoffRequest(BaseModel):
    email: EmailStr
    reason: str = Field(..., min_length=2, max_length=1000)
    order_id: str | None = Field(default=None, max_length=100)


@app.get("/")
def serve_home() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="index.html not found")
    return FileResponse(index_file)


@app.get("/health")
def health() -> dict[str, Any]:
    rag = get_rag()
    return {
        "status": "ok",
        "kb_hash": rag.kb_hash,
        "chunks": len(rag.chunks),
    }


@app.post("/reindex")
def reindex(x_admin_key: str | None = Header(default=None)) -> dict[str, Any]:
    _require_admin(x_admin_key)
    rag = get_rag()
    return rag.sync_index(force=True)


@app.post("/chat")
def chat(req: ChatRequest, request: Request) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    _check_rate_limit(client_ip)
    try:
        rag = get_rag()
        history_payload = [{"role": m.role, "content": m.content} for m in req.history]
        return rag.answer(message=req.message, history=history_payload)
    except Exception as exc:
        # Log the real error on the server; keep it out of the public response.
        logging.getLogger("uvicorn.error").exception("Chat failed")
        raise HTTPException(status_code=503, detail="The chat service is temporarily unavailable. Please try again shortly.") from exc


@app.post("/handoff")
def create_handoff(req: HandoffRequest, request: Request, background_tasks: BackgroundTasks) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    _check_rate_limit(f"handoff:{client_ip}")
    HANDOFF_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "email": req.email,
        "order_id": req.order_id,
        "reason": req.reason,
    }
    with HANDOFF_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    background_tasks.add_task(send_handoff_email, record)
    return {"status": "submitted", "message": "Your request has been received by our support team."}


@app.get("/handoffs")
def list_handoffs(x_admin_key: str | None = Header(default=None)) -> dict[str, Any]:
    _require_admin(x_admin_key)
    if not HANDOFF_LOG_PATH.exists():
        return {"count": 0, "items": []}
    items = [
        json.loads(line)
        for line in HANDOFF_LOG_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return {"count": len(items), "items": items}
