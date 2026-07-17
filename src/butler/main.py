from __future__ import annotations

import json
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from butler.agent import ButlerAgent
from butler.billing import BillingStore
from butler.config import ButlerConfig, ensure_default_config_file, load_config
from butler.debug import collect_debug_dump
from butler.llm import LLMClient
from butler.memory_markdown import build_memory
from butler.pending import PendingActionStore
from butler.proactive import NudgeQueue, ProactiveService
from butler.session import SessionStore
from butler.store.tasks import TaskStore

logger = logging.getLogger(__name__)


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _resolve_frontend_dist() -> Path:
    root = _project_root()
    for candidate in (root / "frontend" / "dist", root / "web" / "dist"):
        if candidate.is_dir():
            return candidate
    return root / "frontend" / "dist"


class AppState:
    cfg: ButlerConfig
    tasks: TaskStore
    llm: LLMClient
    memory: Any
    nudges: NudgeQueue
    proactive: ProactiveService
    session_store: SessionStore
    pending: PendingActionStore
    billing: BillingStore


state = AppState()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    ensure_default_config_file(cfg)
    cfg.ensure_dirs()
    cfg.memory_vault_path.mkdir(parents=True, exist_ok=True)

    tasks = TaskStore(cfg.tasks_uri)
    llm = LLMClient(cfg)
    memory = build_memory(cfg)
    nudges = NudgeQueue()
    proactive = ProactiveService(cfg, tasks, nudges)
    session_store = SessionStore(cfg.transcript_path, session_id=cfg.session_id)
    pending = PendingActionStore()
    billing = BillingStore(
        cfg.data_dir / "billing.json",
        management_key=cfg.billing.management_key,
        team_id=cfg.billing.team_id,
        seed_balance_usd=cfg.billing.seed_balance_usd,
    )

    state.cfg = cfg
    state.tasks = tasks
    state.llm = llm
    state.memory = memory
    state.nudges = nudges
    state.proactive = proactive
    state.session_store = session_store
    state.pending = pending
    state.billing = billing

    proactive.start()

    def _billing_boot_refresh() -> None:
        if not (cfg.billing.enabled and billing.management_key):
            return
        try:
            snap = billing.refresh_live()
            logger.info(
                "Billing balance $%s (source=%s)",
                snap.get("balance_usd"),
                snap.get("source"),
            )
        except Exception:
            logger.debug("initial billing refresh failed", exc_info=True)

    threading.Thread(target=_billing_boot_refresh, name="billing-refresh", daemon=True).start()

    logger.info("Butler listening - API http://%s:%s/api/health", cfg.host, cfg.port)
    yield
    proactive.stop()
    await llm.aclose()


app = FastAPI(title="Butler", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)


class TaskCreate(BaseModel):
    title: str
    notes: str = ""
    priority: int = 0
    due_at: Optional[str] = None
    remind_at: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    status: str = "open"
    extra: dict[str, Any] = Field(default_factory=dict)


class TaskPatch(BaseModel):
    title: Optional[str] = None
    notes: Optional[str] = None
    priority: Optional[int] = None
    due_at: Optional[str] = None
    remind_at: Optional[str] = None
    tags: Optional[list[str]] = None
    status: Optional[str] = None
    extra: Optional[dict[str, Any]] = None


class BillingSet(BaseModel):
    balance_usd: float


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "provider": state.cfg.llm.provider,
        "model": state.cfg.llm.model,
        "memory_enabled": state.cfg.memory.enabled,
        "task_store": "lancedb",
        "memory_store": "markdown",
        "research_enabled": state.cfg.research.enabled,
        "billing_enabled": state.cfg.billing.enabled,
    }


@app.get("/api/billing")
def get_billing(refresh: bool = False) -> dict[str, Any]:
    if not state.cfg.billing.enabled:
        return {"enabled": False, "balance_usd": None}
    if refresh or state.billing.live_ready:
        # Keep UI dynamic: pull prepaid balance when cache is stale (~5 minutes).
        return {
            "enabled": True,
            **state.billing.refresh_if_stale(max_age_s=0.0 if refresh else 300.0),
        }
    return {"enabled": True, **state.billing.snapshot()}


@app.post("/api/billing/refresh")
def refresh_billing() -> dict[str, Any]:
    if not state.cfg.billing.enabled:
        raise HTTPException(400, "billing display disabled")
    return {"enabled": True, **state.billing.refresh_live()}


@app.post("/api/billing")
def set_billing(body: BillingSet) -> dict[str, Any]:
    if not state.cfg.billing.enabled:
        raise HTTPException(400, "billing display disabled")
    return {"enabled": True, **state.billing.set_balance(body.balance_usd, source="manual")}


@app.get("/api/session")
def get_session() -> dict[str, Any]:
    return {
        "session_id": state.cfg.session_id,
        "messages": state.session_store.get_ui_messages(),
    }


@app.post("/api/chat/reset")
def reset_chat() -> dict[str, Any]:
    """Clear conversation only — tasks and memory stay.

    Also dismisses in-chat nudges/briefs so a fresh chat does not keep
    stale banner apples from the previous session.
    """
    state.session_store.reset()
    state.pending.clear()
    state.nudges.dismiss()
    return {"ok": True, "messages": [], "nudges": []}


@app.post("/api/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    user_message = req.message.strip()
    if not user_message:
        raise HTTPException(400, "message required")

    history = state.session_store.history_for_agent()
    state.session_store.append_user(user_message)

    agent = ButlerAgent(
        state.cfg,
        state.llm,
        state.tasks,
        state.memory,
        nudge_provider=state.nudges.list_pending,
        pending=state.pending,
        on_task_inactive=state.nudges.dismiss_for_task,
    )

    async def event_stream():
        full_text = ""
        tool_events: list[dict[str, Any]] = []
        try:
            async for event in agent.stream_final_text(history, user_message):
                et = event.get("type")
                if et == "token":
                    full_text += event.get("text") or ""
                    yield f"data: {json.dumps(event)}\n\n"
                elif et == "tool":
                    tool_events.append(
                        {
                            "name": event.get("name"),
                            "args": event.get("args"),
                            "result": event.get("result"),
                        }
                    )
                    yield f"data: {json.dumps(event)}\n\n"
                elif et == "done":
                    content = event.get("content") or full_text
                    te = event.get("tool_events") or tool_events
                    state.session_store.append_assistant(content, te)
                    try:
                        state.memory.add_turn(user_message, content)
                    except Exception:
                        logger.debug("add_turn failed", exc_info=True)
                    yield f"data: {json.dumps({'type': 'done', 'content': content, 'tool_events': te})}\n\n"
                elif et == "error":
                    yield f"data: {json.dumps(event)}\n\n"
        except Exception as e:
            logger.exception("chat stream failed")
            yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/tasks")
def list_tasks(status: Optional[str] = None, include_done: bool = False) -> dict[str, Any]:
    tasks = state.tasks.list(status=status, include_done=include_done, limit=100)
    return {"tasks": tasks}


@app.post("/api/tasks")
def create_task(body: TaskCreate) -> dict[str, Any]:
    task = state.tasks.add(
        body.title,
        notes=body.notes,
        priority=body.priority,
        due_at=body.due_at,
        remind_at=body.remind_at,
        tags=body.tags,
        source="manual",
        status=body.status,
        extra=body.extra or None,
    )
    return {"task": task}


@app.patch("/api/tasks/{task_id}")
def patch_task(task_id: str, body: TaskPatch) -> dict[str, Any]:
    fields = body.model_dump(exclude_unset=True)
    task = state.tasks.update(task_id, **fields)
    if not task:
        raise HTTPException(404, "task not found")
    if fields.get("status") == "done":
        _dismiss_task_nudges(task_id)
    return {"task": task}


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: str) -> dict[str, Any]:
    task = state.tasks.delete(task_id)
    if not task:
        raise HTTPException(404, "task not found")
    _dismiss_task_nudges(task_id)
    return {"task": task}


@app.get("/api/nudges")
def get_nudges() -> dict[str, Any]:
    active = {
        str(t["id"])
        for t in state.tasks.list(include_done=False, limit=500)
        if t.get("status") in ("open", "snoozed")
    }
    state.nudges.prune_inactive(active)
    return {"nudges": state.nudges.list_pending()}


@app.post("/api/nudges/dismiss")
def dismiss_nudges(nudge_id: Optional[str] = None) -> dict[str, Any]:
    state.nudges.dismiss(nudge_id)
    return {"ok": True, "nudges": state.nudges.list_pending()}


def _dismiss_task_nudges(task_id: str) -> None:
    state.nudges.dismiss_for_task(task_id)


@app.get("/api/debug")
def debug_dump(section: Optional[str] = None) -> dict[str, Any]:
    """Read-only inspection of local stores (tasks, memory, session, files).

    Secrets in config are masked. Intended for local admin use only.
    """
    return collect_debug_dump(
        cfg=state.cfg,
        tasks=state.tasks,
        memory=state.memory,
        session_store=state.session_store,
        pending=state.pending,
        nudges=state.nudges,
        billing=state.billing,
        section=section,
    )


DIST = _resolve_frontend_dist()
if DIST.is_dir():
    assets = DIST / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/")
    def index():
        return FileResponse(DIST / "index.html")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        # Don't swallow API routes
        if full_path.startswith("api/"):
            raise HTTPException(404)
        candidate = DIST / full_path
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(DIST / "index.html")


def run() -> None:
    import uvicorn

    cfg = load_config()
    ensure_default_config_file(cfg)
    uvicorn.run(
        "butler.main:app",
        host=cfg.host,
        port=cfg.port,
        reload=False,
    )


if __name__ == "__main__":
    run()
