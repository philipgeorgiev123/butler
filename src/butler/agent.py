from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable

from butler.config import ButlerConfig
from butler.llm import LLMClient, parse_tool_call_args
from butler.pending import PendingAction, PendingActionStore, is_affirmation, is_rejection
from butler.store.tasks import TaskStore
from butler.tools.memory import MEMORY_TOOL_SCHEMAS, make_memory_handlers
from butler.tools.research import RESEARCH_TOOL_SCHEMAS, make_research_handlers
from butler.tools.tasks import TASK_TOOL_SCHEMAS, find_task_candidates, make_task_handlers

logger = logging.getLogger(__name__)

DESTRUCTIVE_TOOLS = {"task_delete", "task_complete"}

KNOWN_TOOLS = {
    "task_add",
    "task_list",
    "task_update",
    "task_snooze",
    "task_complete",
    "task_delete",
    "memory_search",
    "memory_write",
    "memory_forget",
    "web_search",
}

SYSTEM_PROMPT = """You are Butler — a calm, capable household butler who helps through conversation and tools.

Personality:
- Warm, concise, natural. One or two short sentences unless listing tasks.
- Never sound like a debugger or API. Do not expose tool names or raw JSON.
- If the request is ambiguous, ask exactly one clarifying question.
- Never invent task lists or claim an action happened unless a tool ran.

Tools (always use them for task changes — never invent results):
- task_list — full list only when they ask for all / what's on my list. For ONE task
  (e.g. "the CV task"), pass query with keywords (e.g. query="CV") so only that task returns.
- task_add — track something (due_at / remind_at may be natural language like "tomorrow 9am")
- task_snooze — delay a reminder ("30m", "in 2 hours", "tomorrow 9am")
- task_delete — remove (index from open list, task_id, or title)
- task_complete — mark done (index, task_id, or title)
- task_update — change title/notes/due/remind on an existing task (use index or task_id)
- When the user asks about one task, call task_list then focus that item; include notes in your reply when present
- memory_write — durable facts/preferences only (not greetings)
- memory_search — recall personal facts
- memory_forget — remove a mistaken memory (memory_id or query)
- web_search — only when the user asks you to look something up or needs a current external fact

Open tasks in context are numbered. "Remove task 1" means call task_delete with index=1.
If a morning brief or pending reminder appears in context, acknowledge it briefly when greeting.
If the API does not emit structured tool_calls, reply with ONLY valid JSON (double quotes), e.g.:
{"name":"task_delete","parameters":{"index":1}}

Never claim a task was added, listed, removed, completed, or researched unless a tool actually ran.
"""


@dataclass
class ToolEvent:
    name: str
    args: dict[str, Any]
    result: str


@dataclass
class AgentTurnResult:
    content: str
    tool_events: list[ToolEvent] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)


def _tool_ok(result: str) -> bool:
    return '"ok":true' in result.replace(" ", "")


def _tool_payload(result: str) -> dict[str, Any]:
    try:
        out = json.loads(result)
        return out if isinstance(out, dict) else {}
    except json.JSONDecodeError:
        return {}


def _format_task_lines(
    tasks: list[dict[str, Any]],
    *,
    query: str | None = None,
) -> str:
    q = (query or "").strip()
    if not tasks:
        if q:
            return f'No tasks related to "{q}" on your list.'
        return "You have no open tasks right now."
    if q and len(tasks) == 1:
        heading = f'Here is the task related to "{q}":'
    elif q:
        heading = f'Here are the tasks related to "{q}":'
    elif len(tasks) == 1:
        heading = "Here is that task:"
    else:
        heading = "Here are your open tasks:"
    lines = [heading]
    for i, t in enumerate(tasks, 1):
        title = t.get("title") or "(untitled)"
        due = t.get("due_at")
        remind = t.get("remind_at")
        status = t.get("status")
        notes = (t.get("notes") or "").strip()
        extra = []
        if status == "snoozed":
            extra.append("snoozed")
        if due:
            extra.append(f"due {due}")
        if remind:
            extra.append(f"remind {remind}")
        suffix = f" ({', '.join(extra)})" if extra else ""
        lines.append(f"{i}. {title}{suffix}")
        if notes:
            lines.append(f"   notes: {notes}")
    return "\n".join(lines)


_LIST_ALL_HINTS = (
    "all tasks",
    "everything",
    "full list",
    "on my list",
    "what's on",
    "whats on",
    "show my list",
    "list all",
    "my tasks",
)

_QUERY_STOP = {
    "list",
    "lists",
    "show",
    "tell",
    "give",
    "get",
    "the",
    "a",
    "an",
    "my",
    "me",
    "for",
    "to",
    "of",
    "and",
    "task",
    "tasks",
    "please",
    "about",
    "what",
    "is",
    "are",
    "on",
    "in",
    "update",
    "updated",
}


def _wants_full_task_list(user_message: str) -> bool:
    msg = (user_message or "").strip().lower()
    if not msg:
        return True
    return any(h in msg for h in _LIST_ALL_HINTS)


def _ask_query_label(user_message: str) -> str:
    tokens = [
        t
        for t in re.split(r"\W+", (user_message or "").lower())
        if len(t) > 1 and t not in _QUERY_STOP
    ]
    return " ".join(tokens[:6]).strip()


def _filter_tasks_for_ask(
    tasks: list[dict[str, Any]],
    *,
    user_message: str,
    tool_query: str | None = None,
) -> list[dict[str, Any]]:
    """Narrow a task_list result when the user asked about a specific task."""
    if not tasks:
        return tasks
    q = (tool_query or "").strip().lower()
    specific = bool(q) or not _wants_full_task_list(user_message)
    if q:
        tokens = [t for t in q.replace(",", " ").split() if t]
    elif not specific:
        return tasks
    else:
        tokens = [
            t
            for t in re.split(r"\W+", (user_message or "").lower())
            if len(t) > 1 and t not in _QUERY_STOP
        ]
    if not tokens:
        return tasks
    scored: list[tuple[int, dict[str, Any]]] = []
    for task in tasks:
        blob = f"{task.get('title') or ''} {task.get('notes') or ''}".lower()
        score = sum(1 for tok in tokens if tok in blob)
        if score:
            scored.append((score, task))
    if not scored:
        # Specific ask with no hits → empty (not the full list).
        return [] if specific else tasks
    scored.sort(key=lambda x: -x[0])
    best = scored[0][0]
    return [t for s, t in scored if s == best]


def _format_search_reply(data: Any) -> str:
    if not isinstance(data, dict):
        return "I looked it up, but found nothing useful."
    results = data.get("results") or []
    if not results:
        return f'I searched for "{data.get("query") or "that"}" but found nothing useful.'
    lines = [f'Here is what I found for "{data.get("query") or "that"}":']
    for i, r in enumerate(results[:5], 1):
        title = (r.get("title") or "Result").strip()
        snippet = (r.get("snippet") or "").strip()
        url = (r.get("url") or "").strip()
        bit = f"{i}. {title}"
        if snippet:
            bit += f" — {snippet[:180]}"
        if url:
            bit += f" ({url})"
        lines.append(bit)
    return "\n".join(lines)


def _grounded_reply_from_tools(
    events: list[ToolEvent],
    *,
    user_message: str = "",
) -> str | None:
    """User-visible text from real tool results only."""
    parts: list[str] = []
    for e in events:
        if not _tool_ok(e.result):
            continue
        payload = _tool_payload(e.result)
        data = payload.get("data")
        if e.name == "task_list" and isinstance(data, list):
            tasks = [t for t in data if isinstance(t, dict)]
            tool_query = str((e.args or {}).get("query") or "")
            before = len(tasks)
            tasks = _filter_tasks_for_ask(
                tasks, user_message=user_message, tool_query=tool_query or None
            )
            # Prefer the tool query; otherwise surface keywords from the ask.
            label = tool_query.strip()
            if not label and before and len(tasks) < before:
                label = _ask_query_label(user_message)
            elif not label and not tasks and not _wants_full_task_list(user_message):
                label = _ask_query_label(user_message)
            parts.append(_format_task_lines(tasks, query=label or None))
        elif e.name == "task_add" and isinstance(data, dict):
            note = payload.get("note")
            title = data.get("title") or "that task"
            if note:
                parts.append(f'"{title}" is already on your list.')
            else:
                bits = [f'Added "{title}" to your list.']
                if data.get("remind_at"):
                    bits.append(f"Reminder set for {data['remind_at']}.")
                if data.get("due_at"):
                    bits.append(f"Due {data['due_at']}.")
                parts.append(" ".join(bits))
        elif e.name == "task_complete" and isinstance(data, dict):
            parts.append(f'Marked "{data.get("title", "that task")}" as done.')
        elif e.name == "task_delete" and isinstance(data, dict):
            parts.append(f'Removed "{data.get("title", "that task")}" from your list.')
        elif e.name == "task_update" and isinstance(data, dict):
            title = data.get("title") or "that task"
            notes = (data.get("notes") or "").strip()
            if notes:
                parts.append(f'Updated "{title}". Notes: {notes}')
            else:
                parts.append(f'Updated "{title}".')
        elif e.name == "task_snooze" and isinstance(data, dict):
            title = data.get("title") or "that task"
            when = data.get("remind_at") or "later"
            parts.append(f'I\'ll remind you about "{title}" again at {when}.')
        elif e.name == "memory_write":
            parts.append("I'll remember that.")
        elif e.name == "memory_forget":
            n = 0
            if isinstance(data, dict):
                n = int(data.get("forgotten") or 0)
            if n:
                parts.append("Forgotten — I won't hold on to that.")
            else:
                parts.append("I couldn't find that memory to forget.")
        elif e.name == "web_search":
            parts.append(_format_search_reply(data))
    if not parts:
        return None
    return "\n\n".join(parts)


def _is_trivial_memory(content: str) -> bool:
    c = (content or "").strip()
    return len(c) < 12


def _pin_destructive_actions(
    store: TaskStore, actions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Resolve index/title to task_id so batch confirms stay stable after first delete."""
    pinned: list[dict[str, Any]] = []
    for a in actions:
        name = str(a.get("name") or "")
        args = dict(a.get("args") or {})
        hits = find_task_candidates(store, args)
        if len(hits) == 1:
            args = {"task_id": str(hits[0]["id"])}
        pinned.append({"name": name, "args": args})
    return pinned


def _describe_pending_actions(actions: list[dict[str, Any]], store: TaskStore) -> str:
    bits: list[str] = []
    for a in actions:
        name = a.get("name")
        args = a.get("args") or {}
        hits = find_task_candidates(store, args)
        label = hits[0].get("title") if len(hits) == 1 else (
            args.get("title") or (f"task {args.get('index')}" if args.get("index") else "that task")
        )
        verb = "remove" if name == "task_delete" else "mark done"
        bits.append(f'{verb} "{label}"')
    if len(bits) == 1:
        return f"Shall I {bits[0]}? Say yes to confirm, or no to cancel."
    joined = "; ".join(bits)
    return f"Just to confirm, shall I {joined}? Say yes to confirm, or no to cancel."


class ButlerAgent:
    def __init__(
        self,
        cfg: ButlerConfig,
        llm: LLMClient,
        task_store: TaskStore,
        memory: Any,
        nudge_provider: Callable[[], list[dict[str, Any]]] | None = None,
        pending: PendingActionStore | None = None,
        on_task_inactive: Callable[[str], None] | None = None,
    ):
        self.cfg = cfg
        self.llm = llm
        self.task_repo = task_store
        self.memory = memory
        self.nudge_provider = nudge_provider or (lambda: [])
        self.pending = pending or PendingActionStore()
        tz = cfg.proactive.timezone or None
        self.handlers: dict[str, Callable[[dict[str, Any]], str]] = {}
        self.handlers.update(
            make_task_handlers(
                task_store, tz_name=tz, on_task_inactive=on_task_inactive
            )
        )
        self.handlers.update(make_memory_handlers(memory))
        self.handlers.update(
            make_research_handlers(
                enabled=cfg.research.enabled,
                default_max_results=cfg.research.max_results,
            )
        )
        self.tools = list(TASK_TOOL_SCHEMAS) + list(MEMORY_TOOL_SCHEMAS)
        if cfg.research.enabled:
            self.tools.extend(RESEARCH_TOOL_SCHEMAS)

    def _context_block(self, user_message: str) -> str:
        parts: list[str] = []
        now = datetime.now(timezone.utc).isoformat()
        parts.append(f"Current UTC time: {now}")

        tasks = self.task_repo.open_summary(limit=30)
        if tasks:
            parts.append(
                "Open tasks (use index with task_delete / task_complete / task_snooze, or task_id):"
            )
            for i, t in enumerate(tasks, 1):
                due = t.get("due_at") or "none"
                remind = t.get("remind_at") or "none"
                status = t.get("status") or "open"
                parts.append(
                    f"{i}. id={t['id']} | {t['title']} | status={status} | due={due} | remind={remind}"
                )
        else:
            parts.append("Open tasks: (empty)")

        nudges = self.nudge_provider()
        if nudges:
            parts.append("Pending reminders / briefs (acknowledge if relevant):")
            for n in nudges:
                ntype = n.get("type") or "reminder"
                parts.append(f"- [{ntype}] {n.get('message') or n}")

        try:
            hits = self.memory.search(user_message, limit=5)
            if hits:
                parts.append("Relevant memory:")
                for h in hits:
                    mid = h.get("id")
                    mem = h.get("memory")
                    if mid:
                        parts.append(f"- [{mid}] {mem}")
                    else:
                        parts.append(f"- {mem}")
        except Exception as e:
            logger.debug("prefetch memory failed: %s", e)

        return "\n".join(parts)

    def _build_messages(
        self,
        history: list[dict[str, Any]],
        user_message: str,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": self._context_block(user_message)},
        ]
        for m in history:
            role = m.get("role")
            if role in ("user", "assistant") and m.get("content"):
                messages.append({"role": role, "content": m["content"]})
        messages.append({"role": "user", "content": user_message})
        return messages

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> str:
        if name not in KNOWN_TOOLS:
            return json.dumps({"ok": False, "error": f"unknown tool {name}"})
        if name == "web_search" and not self.cfg.research.enabled:
            return json.dumps({"ok": False, "error": "web research is disabled"})
        if name == "memory_write" and _is_trivial_memory(str(args.get("content") or "")):
            return json.dumps(
                {
                    "ok": False,
                    "error": "skipped: content too short to be a durable memory",
                }
            )
        if name == "task_add":
            title = (args.get("title") or "").strip().lower()
            if title:
                for existing in self.task_repo.list(include_done=False, limit=100):
                    if (existing.get("title") or "").strip().lower() == title:
                        return json.dumps(
                            {
                                "ok": True,
                                "data": existing,
                                "note": "already on the list; did not duplicate",
                            }
                        )
        handler = self.handlers.get(name)
        if not handler:
            return json.dumps({"ok": False, "error": f"unknown tool {name}"})
        try:
            return handler(args)
        except Exception as e:
            logger.exception("tool %s failed", name)
            return json.dumps({"ok": False, "error": str(e)})

    def _filter_tool_calls(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            name = (fn.get("name") or "").strip()
            if name in KNOWN_TOOLS:
                if name == "web_search" and not self.cfg.research.enabled:
                    continue
                out.append(call)
        return out

    def _needs_confirmation(self, name: str, args: dict[str, Any]) -> bool:
        if name not in DESTRUCTIVE_TOOLS:
            return False
        hits = find_task_candidates(self.task_repo, args)
        return len(hits) != 1

    def _execute_pending(self) -> AgentTurnResult:
        pending = self.pending.get()
        if not pending:
            return AgentTurnResult(content="There is nothing waiting on confirmation.")
        tool_events: list[ToolEvent] = []
        for action in pending.actions:
            name = str(action.get("name") or "")
            args = dict(action.get("args") or {})
            result = self._dispatch_tool(name, args)
            tool_events.append(ToolEvent(name=name, args=args, result=result))
        self.pending.clear()
        grounded = _grounded_reply_from_tools(tool_events, user_message="")
        content = grounded or "Done."
        return AgentTurnResult(content=content, tool_events=tool_events)

    async def _final_reply(
        self,
        messages: list[dict[str, Any]],
        tool_events: list[ToolEvent],
        *,
        user_message: str,
    ) -> str:
        grounded = _grounded_reply_from_tools(tool_events, user_message=user_message)
        if grounded and any(
            (
                e.name.startswith("task_")
                or e.name.startswith("memory_")
                or e.name == "web_search"
            )
            and _tool_ok(e.result)
            for e in tool_events
        ):
            # Prefer store/search-backed text for task/memory/research tools
            if any(
                e.name.startswith("task_") or e.name == "web_search"
                for e in tool_events
                if _tool_ok(e.result)
            ):
                return grounded

        useful = [e for e in tool_events if _tool_ok(e.result)]
        nudge = (
            "Reply to the user as Butler in one or two short natural sentences. "
            "Do not mention tools or JSON. Do not invent tasks. "
            "Ask at most one clarifying question if needed."
        )
        if useful:
            nudge = (
                "Tools already ran. Reply as Butler in one short sentence using only "
                "facts from the tool results. No tool names or JSON."
            )

        message = await self.llm.chat(
            messages + [{"role": "user", "content": nudge}],
            tools=self.tools,
            tool_choice="none",
        )
        content = (message.get("content") or "").strip()
        if content.startswith("{") and '"name"' in content:
            content = ""
        if not content:
            content = grounded or "Of course — how else may I help?"
        return content

    async def run_turn(
        self,
        history: list[dict[str, Any]],
        user_message: str,
    ) -> AgentTurnResult:
        pending = self.pending.get()
        if pending:
            if is_affirmation(user_message):
                return self._execute_pending()
            if is_rejection(user_message):
                self.pending.clear()
                return AgentTurnResult(content="Cancelled — I won't make that change.")
            # Unclear while something is pending: restate confirmation
            return AgentTurnResult(content=pending.summary + " (Please answer yes or no.)")

        messages = self._build_messages(history, user_message)
        tool_events: list[ToolEvent] = []
        max_rounds = self.cfg.llm.max_tool_rounds

        for _ in range(max_rounds):
            message = await self.llm.chat(
                messages,
                tools=self.tools,
                tool_choice="auto",
            )
            messages.append(message)

            calls = self._filter_tool_calls(message)
            if not calls:
                content = (message.get("content") or "").strip()
                if not content or (content.startswith("{") and '"name"' in content):
                    content = await self._final_reply(
                        messages, tool_events, user_message=user_message
                    )
                return AgentTurnResult(
                    content=content, tool_events=tool_events, messages=messages
                )

            # Split destructive calls that need confirmation
            deferred: list[dict[str, Any]] = []
            immediate: list[dict[str, Any]] = []
            for call in calls:
                fn = call.get("function") or {}
                name = fn.get("name") or ""
                args = parse_tool_call_args(fn.get("arguments"))
                packed = {"call": call, "name": name, "args": args}
                if name in DESTRUCTIVE_TOOLS:
                    deferred.append(packed)
                else:
                    immediate.append(packed)

            for item in immediate:
                name = item["name"]
                args = item["args"]
                call = item["call"]
                result = self._dispatch_tool(name, args)
                tool_events.append(ToolEvent(name=name, args=args, result=result))
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id") or name,
                        "content": result,
                    }
                )

            # Confirm multi destructive, or any ambiguous single destructive
            needs_batch_confirm = len(deferred) > 1
            ambiguous = [
                d for d in deferred if self._needs_confirmation(d["name"], d["args"])
            ]
            if needs_batch_confirm or ambiguous:
                # If exactly one clear destructive and no batch, run it
                if len(deferred) == 1 and not ambiguous:
                    pass
                else:
                    # Defer all destructive in this turn
                    actions = _pin_destructive_actions(
                        self.task_repo,
                        [{"name": d["name"], "args": d["args"]} for d in deferred],
                    )
                    summary = _describe_pending_actions(actions, self.task_repo)
                    self.pending.set(PendingAction(summary=summary, actions=actions))
                    for d in deferred:
                        call = d["call"]
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.get("id") or d["name"],
                                "content": json.dumps(
                                    {
                                        "ok": False,
                                        "error": "awaiting user confirmation",
                                        "pending": True,
                                    }
                                ),
                            }
                        )
                    grounded = _grounded_reply_from_tools(
                        tool_events, user_message=user_message
                    )
                    content = summary if not grounded else f"{grounded}\n\n{summary}"
                    return AgentTurnResult(
                        content=content, tool_events=tool_events, messages=messages
                    )

            for item in deferred:
                name = item["name"]
                args = item["args"]
                call = item["call"]
                # Ambiguous single already handled; clear single executes here
                if self._needs_confirmation(name, args):
                    actions = _pin_destructive_actions(
                        self.task_repo, [{"name": name, "args": args}]
                    )
                    summary = _describe_pending_actions(actions, self.task_repo)
                    self.pending.set(PendingAction(summary=summary, actions=actions))
                    content = summary
                    grounded = _grounded_reply_from_tools(
                        tool_events, user_message=user_message
                    )
                    if grounded:
                        content = f"{grounded}\n\n{summary}"
                    return AgentTurnResult(
                        content=content, tool_events=tool_events, messages=messages
                    )
                result = self._dispatch_tool(name, args)
                tool_events.append(ToolEvent(name=name, args=args, result=result))
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id") or name,
                        "content": result,
                    }
                )

            grounded = _grounded_reply_from_tools(
                tool_events, user_message=user_message
            )
            if grounded and any(
                (e.name.startswith("task_") or e.name == "web_search")
                and _tool_ok(e.result)
                for e in tool_events
            ):
                return AgentTurnResult(
                    content=grounded, tool_events=tool_events, messages=messages
                )

            if self.cfg.llm.provider == "lemonade":
                content = await self._final_reply(
                    messages, tool_events, user_message=user_message
                )
                return AgentTurnResult(
                    content=content, tool_events=tool_events, messages=messages
                )

        content = await self._final_reply(messages, tool_events, user_message=user_message)
        return AgentTurnResult(content=content, tool_events=tool_events, messages=messages)

    async def stream_final_text(
        self,
        history: list[dict[str, Any]],
        user_message: str,
    ) -> AsyncIterator[dict[str, Any]]:
        try:
            result = await self.run_turn(history, user_message)
            for e in result.tool_events:
                if not _tool_ok(e.result):
                    continue
                yield {"type": "tool", "name": e.name, "args": e.args, "result": e.result}
            if result.content:
                yield {"type": "token", "text": result.content}
            yield {
                "type": "done",
                "content": result.content,
                "tool_events": [
                    {"name": e.name, "args": e.args, "result": e.result}
                    for e in result.tool_events
                    if _tool_ok(e.result)
                ],
            }
        except Exception as e:
            logger.exception("agent turn failed")
            yield {"type": "error", "message": str(e)}
