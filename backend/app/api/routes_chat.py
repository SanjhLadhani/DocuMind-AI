import json
import logging
import queue
import threading
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import require_auth, tenant_user
from app.database.db import get_conn, one, query
from app.intelligence import qa

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_auth)])


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    document_ids: list[uuid.UUID] | None = None
    session_id: uuid.UUID | None = None
    fresh: bool = False  # regenerate: skip the answer cache


@router.post("/chat/stream")
def chat_stream(req: ChatRequest):
    q: "queue.Queue" = queue.Queue()
    stop = threading.Event()

    def producer():  # one thread for the whole request so usage accounting context stays intact
        try:
            for ev in qa.answer_stream(req.question, req.document_ids, req.session_id, fresh=req.fresh):
                if stop.is_set():
                    break
                q.put(ev)
        except Exception as e:
            logger.exception("chat stream failed")
            q.put({"event": "error", "data": {"message": f"internal error: {type(e).__name__}", "retryable": False}})
        finally:
            q.put(None)

    threading.Thread(target=producer, daemon=True).start()

    def gen():
        try:
            while True:
                ev = q.get()
                if ev is None:
                    return
                yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], default=str)}\n\n"
        finally:
            stop.set()

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/chat/sessions")
def sessions(limit: int = 50):
    _, user_id = tenant_user()
    with get_conn() as conn:
        rows = query(conn, "SELECT id, title, document_ids, created_at FROM chat_sessions WHERE user_id=%s ORDER BY created_at DESC LIMIT %s", (user_id, min(limit, 200)))
    return {"sessions": rows}


@router.get("/chat/history")
def history(session_id: uuid.UUID):
    _, user_id = tenant_user()
    with get_conn() as conn:
        if not one(conn, "SELECT 1 x FROM chat_sessions WHERE id=%s AND user_id=%s", (session_id, user_id)):
            raise HTTPException(404, "session not found")
        msgs = query(conn, "SELECT id, role, content, refused, meta, created_at FROM chat_messages WHERE session_id=%s ORDER BY created_at", (session_id,))
        for m in msgs:
            if m["role"] != "assistant" or m["refused"]:
                m["claims"] = []
                continue
            claims = query(conn, "SELECT id, claim_text AS text, formula, computed_value AS computed, position FROM claims WHERE message_id=%s ORDER BY position", (m["id"],))
            for c in claims:
                c["citations"] = query(
                    conn,
                    """SELECT ci.id, ci.page_no, ci.bbox, ci.evidence_text AS label, ci.table_cell_id, v.document_id, d.original_filename AS document_name
                       FROM citations ci JOIN document_versions v ON v.id=ci.document_version_id JOIN documents d ON d.id=v.document_id
                       WHERE ci.claim_id=%s""",
                    (c["id"],),
                )
            m["claims"] = claims
    return {"session_id": session_id, "messages": msgs}
