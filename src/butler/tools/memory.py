from __future__ import annotations

import json
from typing import Any, Callable, Protocol


class MemoryBackend(Protocol):
    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]: ...

    def write(self, content: str, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]: ...

    def forget(self, *, memory_id: str | None = None, query: str | None = None) -> dict[str, Any]: ...

    def add_turn(self, user: str, assistant: str) -> None: ...


def _ok(data: Any) -> str:
    return json.dumps({"ok": True, "data": data}, default=str)


def _err(message: str) -> str:
    return json.dumps({"ok": False, "error": message})


MEMORY_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "memory_search",
            "description": "Search long-term personal memory (preferences, people, facts about the user).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_write",
            "description": "Store a durable fact or preference about the user in long-term memory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_forget",
            "description": (
                "Forget a stored memory. Pass memory_id from a search hit, or a query "
                "substring to remove matching preference bullets / notes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "string"},
                    "query": {"type": "string"},
                },
            },
        },
    },
]


def make_memory_handlers(backend: MemoryBackend | None) -> dict[str, Callable[[dict[str, Any]], str]]:
    def memory_search(args: dict[str, Any]) -> str:
        if backend is None:
            return _err("memory is disabled")
        query = (args.get("query") or "").strip()
        if not query:
            return _err("query is required")
        hits = backend.search(query, limit=int(args.get("limit") or 5))
        return _ok(hits)

    def memory_write(args: dict[str, Any]) -> str:
        if backend is None:
            return _err("memory is disabled")
        content = (args.get("content") or "").strip()
        if not content:
            return _err("content is required")
        return _ok(backend.write(content))

    def memory_forget(args: dict[str, Any]) -> str:
        if backend is None:
            return _err("memory is disabled")
        memory_id = (args.get("memory_id") or "").strip() or None
        query = (args.get("query") or "").strip() or None
        if not memory_id and not query:
            return _err("provide memory_id or query")
        return _ok(backend.forget(memory_id=memory_id, query=query))

    return {
        "memory_search": memory_search,
        "memory_write": memory_write,
        "memory_forget": memory_forget,
    }
