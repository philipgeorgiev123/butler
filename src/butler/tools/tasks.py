from __future__ import annotations

import json
from typing import Any, Callable

from butler.store.tasks import TaskStore
from butler.timeparse import to_iso


def _ok(data: Any, **extra: Any) -> str:
    payload = {"ok": True, "data": data}
    payload.update(extra)
    return json.dumps(payload, default=str)


def _err(message: str) -> str:
    return json.dumps({"ok": False, "error": message})


TASK_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "task_add",
            "description": (
                "Add a task to the global task list. due_at / remind_at may be ISO-8601 "
                "or natural language (e.g. 'tomorrow 9am', 'in 2 hours')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "notes": {"type": "string"},
                    "priority": {"type": "integer", "description": "Higher = more important"},
                    "due_at": {
                        "type": "string",
                        "description": "When the task is due (ISO or natural language)",
                    },
                    "remind_at": {
                        "type": "string",
                        "description": "When to remind (ISO or natural language)",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "extra": {
                        "type": "object",
                        "description": "Any additional flexible fields for this task",
                    },
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_list",
            "description": (
                "List tasks. When the user asks about ONE specific task (e.g. CV, fence), "
                "pass query with keywords so only matching tasks are returned. "
                "Omit query only when they want the full list."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["open", "done", "snoozed"],
                    },
                    "include_done": {"type": "boolean"},
                    "limit": {"type": "integer"},
                    "query": {
                        "type": "string",
                        "description": (
                            "Optional keyword filter on title/notes "
                            "(e.g. 'CV', 'garden fence'). Use for specific task asks."
                        ),
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_update",
            "description": (
                "Update fields on an existing task. Identify with task_id or index "
                "(preferred). When using index/task_id, title is the NEW title. "
                "When finding by current title only, pass new_title to rename."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task UUID"},
                    "index": {
                        "type": "integer",
                        "description": "1-based index from the current open task list",
                    },
                    "title": {
                        "type": "string",
                        "description": (
                            "New title when task_id/index is set; otherwise current "
                            "title used to find the task"
                        ),
                    },
                    "new_title": {
                        "type": "string",
                        "description": "New title when locating the task by current title",
                    },
                    "notes": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["open", "done", "snoozed"],
                    },
                    "priority": {"type": "integer"},
                    "due_at": {"type": "string"},
                    "remind_at": {"type": "string"},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "extra": {"type": "object"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_snooze",
            "description": (
                "Snooze a task reminder. Set remind_at via until (ISO or natural language "
                "like '30m', '2h', 'tomorrow 9am'). Identifies by task_id, index, or title."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "index": {"type": "integer"},
                    "title": {"type": "string"},
                    "until": {
                        "type": "string",
                        "description": "When to remind again (e.g. '30m', 'in 2 hours')",
                    },
                    "remind_at": {
                        "type": "string",
                        "description": "Alias for until",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_complete",
            "description": (
                "Mark a task as done. Identify it with task_id, or index (1-based from "
                "the open list), or title."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "index": {
                        "type": "integer",
                        "description": "1-based index from the current open task list",
                    },
                    "title": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_delete",
            "description": (
                "Permanently remove a task. Identify it with task_id, or index "
                "(1-based from the open list), or title."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "index": {
                        "type": "integer",
                        "description": "1-based index from the current open task list",
                    },
                    "title": {"type": "string"},
                },
            },
        },
    },
]


def find_task_candidates(store: TaskStore, args: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve possible open tasks for index/id/title without picking arbitrarily."""
    open_tasks = store.list(include_done=False, limit=100)
    if args.get("task_id"):
        tid = str(args["task_id"])
        hit = store.get(tid)
        return [hit] if hit else []
    if args.get("index") is not None:
        try:
            idx = int(args["index"])
        except (TypeError, ValueError):
            return []
        if 1 <= idx <= len(open_tasks):
            return [open_tasks[idx - 1]]
        return []
    title = (args.get("title") or "").strip().lower()
    if not title:
        return []
    exact = [
        t for t in open_tasks if (t.get("title") or "").strip().lower() == title
    ]
    if exact:
        return exact
    return [t for t in open_tasks if title in (t.get("title") or "").strip().lower()]


def _resolve_task_id(store: TaskStore, args: dict[str, Any]) -> str | None:
    hits = find_task_candidates(store, args)
    if len(hits) == 1:
        return str(hits[0]["id"])
    return None


def _normalize_when(value: Any, *, tz_name: str | None) -> str | None:
    if value is None or value == "":
        return None
    return to_iso(value, tz_name=tz_name)


def make_task_handlers(
    store: TaskStore,
    *,
    tz_name: str | None = None,
    on_task_inactive: Callable[[str], None] | None = None,
) -> dict[str, Callable[[dict[str, Any]], str]]:
    def _mark_inactive(task_id: str) -> None:
        if on_task_inactive:
            try:
                on_task_inactive(str(task_id))
            except Exception:
                pass
    def task_add(args: dict[str, Any]) -> str:
        title = (args.get("title") or "").strip()
        if not title:
            return _err("title is required")
        task = store.add(
            title,
            notes=args.get("notes") or "",
            priority=int(args.get("priority") or 0),
            due_at=_normalize_when(args.get("due_at"), tz_name=tz_name),
            remind_at=_normalize_when(args.get("remind_at"), tz_name=tz_name),
            tags=args.get("tags"),
            source="chat",
            extra=args.get("extra") if isinstance(args.get("extra"), dict) else None,
        )
        return _ok(task)

    def task_list(args: dict[str, Any]) -> str:
        raw_include = args.get("include_done", False)
        if isinstance(raw_include, str):
            include_done = raw_include.strip().lower() in {"1", "true", "yes", "y"}
        else:
            include_done = bool(raw_include)
        limit_raw = args.get("limit") or 50
        try:
            limit = int(limit_raw)
        except (TypeError, ValueError):
            limit = 50
        status = args.get("status")
        if isinstance(status, str) and not status.strip():
            status = None
        query = (args.get("query") or "").strip().lower()
        # Fetch a wider window when filtering, then apply limit.
        fetch_limit = 200 if query else limit
        tasks = store.list(
            status=status,
            include_done=include_done,
            limit=fetch_limit,
        )
        if query:
            tokens = [t for t in query.replace(",", " ").split() if t]
            scored: list[tuple[int, dict[str, Any]]] = []
            for task in tasks:
                blob = f"{task.get('title') or ''} {task.get('notes') or ''}".lower()
                score = sum(1 for tok in tokens if tok in blob)
                if score:
                    scored.append((score, task))
            scored.sort(key=lambda x: -x[0])
            tasks = [t for _, t in scored]
        return _ok(tasks[:limit])

    def task_update(args: dict[str, Any]) -> str:
        # Prefer id/index for lookup so `title` can mean the new title.
        resolve_args = dict(args)
        located_by_id_or_index = bool(
            args.get("task_id") or args.get("index") is not None
        )
        if located_by_id_or_index:
            resolve_args.pop("title", None)
        hits = find_task_candidates(store, resolve_args)
        if len(hits) > 1:
            titles = [t.get("title") for t in hits[:5]]
            return _err(f"ambiguous title; matches: {titles}")
        task_id = str(hits[0]["id"]) if len(hits) == 1 else None
        if not task_id:
            return _err("provide task_id, index, or title")

        exclude = {"task_id", "index", "new_title"}
        if not located_by_id_or_index:
            # `title` was the lookup key; rename via new_title only
            exclude.add("title")
        fields = {k: v for k, v in args.items() if k not in exclude}
        if args.get("new_title"):
            fields["title"] = args["new_title"]
        elif located_by_id_or_index and args.get("title"):
            fields["title"] = args["title"]

        if "due_at" in fields:
            fields["due_at"] = _normalize_when(fields.get("due_at"), tz_name=tz_name)
        if "remind_at" in fields:
            fields["remind_at"] = _normalize_when(fields.get("remind_at"), tz_name=tz_name)
        task = store.update(task_id, **fields)
        if not task:
            return _err(f"task {task_id} not found")
        if fields.get("status") == "done":
            _mark_inactive(task_id)
        return _ok(task)

    def task_snooze(args: dict[str, Any]) -> str:
        hits = find_task_candidates(store, args)
        if len(hits) > 1:
            titles = [t.get("title") for t in hits[:5]]
            return _err(f"ambiguous title; matches: {titles}")
        if len(hits) != 1:
            return _err("provide task_id, index, or title of an open task")
        until = args.get("until") if args.get("until") is not None else args.get("remind_at")
        if not until:
            return _err("until (or remind_at) is required, e.g. '30m' or 'tomorrow 9am'")
        remind = _normalize_when(until, tz_name=tz_name)
        if not remind:
            return _err(f"could not parse time: {until!r}")
        task = store.update(hits[0]["id"], status="snoozed", remind_at=remind)
        if not task:
            return _err("task not found")
        return _ok(task)

    def task_complete(args: dict[str, Any]) -> str:
        hits = find_task_candidates(store, args)
        if len(hits) > 1:
            titles = [t.get("title") for t in hits[:5]]
            return _err(f"ambiguous title; matches: {titles}")
        if len(hits) != 1:
            return _err("provide task_id, index, or title of an open task")
        task = store.complete(hits[0]["id"])
        if not task:
            return _err("task not found")
        _mark_inactive(hits[0]["id"])
        return _ok(task)

    def task_delete(args: dict[str, Any]) -> str:
        hits = find_task_candidates(store, args)
        if len(hits) > 1:
            titles = [t.get("title") for t in hits[:5]]
            return _err(f"ambiguous title; matches: {titles}")
        if len(hits) != 1:
            return _err("provide task_id, index, or title of an open task")
        task = store.delete(hits[0]["id"])
        if not task:
            return _err("task not found")
        _mark_inactive(hits[0]["id"])
        return _ok(task)

    return {
        "task_add": task_add,
        "task_list": task_list,
        "task_update": task_update,
        "task_snooze": task_snooze,
        "task_complete": task_complete,
        "task_delete": task_delete,
    }
