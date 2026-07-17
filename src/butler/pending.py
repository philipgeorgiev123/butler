from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class PendingAction:
    """Held destructive tool calls awaiting user yes/no."""

    summary: str
    actions: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "actions": list(self.actions)}


class PendingActionStore:
    def __init__(self) -> None:
        self._pending: PendingAction | None = None

    def get(self) -> PendingAction | None:
        return self._pending

    def set(self, action: PendingAction) -> None:
        self._pending = action

    def clear(self) -> None:
        self._pending = None


def is_affirmation(text: str) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return False
    tokens = {
        "yes",
        "y",
        "yeah",
        "yep",
        "ok",
        "okay",
        "sure",
        "confirm",
        "please",
        "go ahead",
        "do it",
        "proceed",
        "affirmative",
    }
    if t in tokens:
        return True
    return t.startswith("yes ") or t.startswith("ok ") or t.startswith("sure ")


def is_rejection(text: str) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return False
    tokens = {
        "no",
        "n",
        "nope",
        "cancel",
        "stop",
        "don't",
        "dont",
        "nevermind",
        "never mind",
        "abort",
    }
    if t in tokens:
        return True
    return t.startswith("no ") or t.startswith("don't ") or t.startswith("dont ")
