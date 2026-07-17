from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from butler.config import ButlerConfig

logger = logging.getLogger(__name__)


class NullMemory:
    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        return []

    def list_entries(self) -> list[dict[str, Any]]:
        return []

    def write(self, content: str, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"stored": False, "reason": "memory disabled"}

    def forget(self, *, memory_id: str | None = None, query: str | None = None) -> dict[str, Any]:
        return {"forgotten": 0, "reason": "memory disabled"}

    def add_turn(self, user: str, assistant: str) -> None:
        return None


class MarkdownMemory:
    """Obsidian-compatible Markdown vault for preferences and durable notes."""

    def __init__(self, root: Path):
        self.root = root
        self.preferences_path = root / "preferences.md"
        self.notes_dir = root / "notes"
        self.root.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        if not self.preferences_path.is_file():
            self.preferences_path.write_text(
                "# Preferences\n\nDurable preferences about the user live here.\n",
                encoding="utf-8",
            )

    def list_entries(self) -> list[dict[str, Any]]:
        """All vault entries for search / debug inspection."""
        return self._iter_entries()

    def _iter_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        # Preferences as one logical doc, plus bullet lines as searchable atoms
        pref_text = self.preferences_path.read_text(encoding="utf-8")
        entries.append(
            {
                "id": "preferences",
                "memory": pref_text.strip(),
                "path": str(self.preferences_path),
                "kind": "preferences",
            }
        )
        for line in pref_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("- "):
                entries.append(
                    {
                        "id": f"pref:{hash(stripped) & 0xFFFFFFFF:08x}",
                        "memory": stripped[2:].strip(),
                        "path": str(self.preferences_path),
                        "kind": "preference_bullet",
                    }
                )
        for path in sorted(self.notes_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8").strip()
            if not text:
                continue
            note_id = path.stem
            entries.append(
                {
                    "id": note_id,
                    "memory": text,
                    "path": str(path),
                    "kind": "note",
                }
            )
        return entries

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        tokens = [t for t in re.split(r"\W+", query.lower()) if t]
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in self._iter_entries():
            if item.get("kind") == "preferences":
                continue  # prefer bullets/notes for retrieval
            text = (item.get("memory") or "").lower()
            if not tokens:
                score = 1
            else:
                score = sum(1 for t in tokens if t in text)
            if score:
                scored.append((score, item))
        scored.sort(key=lambda x: x[0], reverse=True)
        out: list[dict[str, Any]] = []
        for s, item in scored[:limit]:
            out.append(
                {
                    "id": item["id"],
                    "memory": item["memory"],
                    "score": float(s),
                    "path": item.get("path"),
                }
            )
        return out

    def write(self, content: str, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        text = content.strip()
        meta = metadata or {}
        as_pref = bool(meta.get("preference")) or any(
            k in text.lower() for k in ("prefer", "always", "never call me", "my name")
        )
        if as_pref:
            with self.preferences_path.open("a", encoding="utf-8") as f:
                f.write(f"\n- {text}\n")
            return {
                "stored": True,
                "id": "preferences",
                "backend": "markdown",
                "path": str(self.preferences_path),
            }

        note_id = str(uuid.uuid4())
        path = self.notes_dir / f"{note_id}.md"
        stamp = datetime.now(timezone.utc).isoformat()
        path.write_text(f"---\nid: {note_id}\ncreated: {stamp}\n---\n\n{text}\n", encoding="utf-8")
        return {"stored": True, "id": note_id, "backend": "markdown", "path": str(path)}

    def forget(self, *, memory_id: str | None = None, query: str | None = None) -> dict[str, Any]:
        forgotten = 0
        mid = (memory_id or "").strip()
        q = (query or "").strip().lower()

        if mid and mid != "preferences":
            path = self.notes_dir / f"{mid}.md"
            if path.is_file():
                path.unlink()
                forgotten += 1
                return {"forgotten": forgotten, "id": mid}

        if q:
            # Drop matching preference bullets
            lines = self.preferences_path.read_text(encoding="utf-8").splitlines()
            kept: list[str] = []
            for line in lines:
                stripped = line.strip()
                if stripped.startswith("- ") and q in stripped.lower():
                    forgotten += 1
                    continue
                kept.append(line)
            if forgotten:
                self.preferences_path.write_text("\n".join(kept).rstrip() + "\n", encoding="utf-8")

            # Drop matching notes
            for path in list(self.notes_dir.glob("*.md")):
                text = path.read_text(encoding="utf-8")
                if q in text.lower():
                    path.unlink()
                    forgotten += 1

        return {"forgotten": forgotten}

    def add_turn(self, user: str, assistant: str) -> None:
        u = user.lower()
        if any(k in u for k in ("prefer", "my name", "i am", "i'm", "remember", "always")):
            self.write(f"User said: {user[:240]}", metadata={"source": "turn"})


def build_memory(cfg: ButlerConfig) -> NullMemory | MarkdownMemory:
    if not cfg.memory.enabled:
        return NullMemory()
    vault = Path(cfg.memory.vault_dir) if cfg.memory.vault_dir else (cfg.data_dir / "memory")
    if not vault.is_absolute():
        vault = cfg.data_dir / vault
    logger.info("Memory backend: Markdown vault at %s", vault)
    return MarkdownMemory(vault)
