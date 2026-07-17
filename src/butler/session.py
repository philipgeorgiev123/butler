from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any


class SessionStore:
    """Single active conversation transcript (one history at a time)."""

    def __init__(self, path: Path, session_id: str = "default"):
        self.path = path
        self.session_id = session_id
        self._lock = threading.Lock()
        self._messages: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("session_id") == self.session_id:
                self._messages = list(data.get("messages") or [])
        except (json.JSONDecodeError, OSError):
            self._messages = []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"session_id": self.session_id, "messages": self._messages}
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def get_messages(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._messages)

    def get_ui_messages(self) -> list[dict[str, Any]]:
        """User-visible turns only (no tool/system noise)."""
        with self._lock:
            out: list[dict[str, Any]] = []
            for m in self._messages:
                role = m.get("role")
                if role == "user":
                    out.append({"role": "user", "content": m.get("content") or ""})
                elif role == "assistant" and m.get("content"):
                    item: dict[str, Any] = {
                        "role": "assistant",
                        "content": m.get("content") or "",
                    }
                    if m.get("tool_events"):
                        item["tool_events"] = m["tool_events"]
                    out.append(item)
            return out

    def append_user(self, content: str) -> None:
        with self._lock:
            self._messages.append({"role": "user", "content": content})
            self._save()

    def append_assistant(self, content: str, tool_events: list[dict[str, Any]] | None = None) -> None:
        with self._lock:
            msg: dict[str, Any] = {"role": "assistant", "content": content}
            if tool_events:
                msg["tool_events"] = tool_events
            self._messages.append(msg)
            self._save()

    def history_for_agent(self) -> list[dict[str, Any]]:
        """Prior turns for the model (user + assistant text only)."""
        with self._lock:
            out: list[dict[str, Any]] = []
            for m in self._messages:
                role = m.get("role")
                if role in ("user", "assistant") and m.get("content"):
                    out.append({"role": role, "content": m["content"]})
            return out

    def reset(self) -> None:
        with self._lock:
            self._messages = []
            self._save()
