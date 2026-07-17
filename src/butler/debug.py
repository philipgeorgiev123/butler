"""Read-only dump of Butler stores for the local debug / admin panel."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _mask_secret(value: str | None) -> str | None:
    if not value:
        return None
    s = str(value)
    if len(s) <= 8:
        return "***"
    return f"{s[:4]}…{s[-2:]} (len={len(s)})"


def redacted_config(cfg: Any) -> dict[str, Any]:
    return {
        "host": cfg.host,
        "port": cfg.port,
        "session_id": cfg.session_id,
        "data_dir": str(cfg.data_dir),
        "llm": {
            "provider": cfg.llm.provider,
            "base_url": cfg.llm.base_url,
            "model": cfg.llm.model,
            "timeout_s": cfg.llm.timeout_s,
            "max_tool_rounds": cfg.llm.max_tool_rounds,
            "api_key": _mask_secret(cfg.llm.api_key),
        },
        "proactive": cfg.proactive.model_dump(),
        "memory": cfg.memory.model_dump(),
        "research": cfg.research.model_dump(),
        "billing": {
            "enabled": cfg.billing.enabled,
            "seed_balance_usd": cfg.billing.seed_balance_usd,
            "team_id": cfg.billing.team_id or None,
            "management_key": _mask_secret(cfg.billing.management_key),
        },
        "paths": {
            "config": str(cfg.config_path),
            "tasks_lancedb": str(cfg.tasks_uri),
            "memory_vault": str(cfg.memory_vault_path),
            "session": str(cfg.transcript_path),
            "billing": str(cfg.data_dir / "billing.json"),
            "last_brief": str(cfg.data_dir / "last_brief_date.txt"),
        },
    }


def _memory_entries(memory: Any) -> list[dict[str, Any]]:
    if hasattr(memory, "list_entries"):
        return list(memory.list_entries())
    if hasattr(memory, "_iter_entries"):
        return list(memory._iter_entries())
    return []


def _read_text_if_exists(path: Path) -> str | None:
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    except OSError:
        return None
    return None


def store_catalog(cfg: Any) -> dict[str, Any]:
    """Human-readable map of each debug section → storage engine.

    Butler does not use SQL. Tasks live in LanceDB (local vector/doc table);
    memory is a Markdown vault; session/billing/config are flat files;
    pending/nudges are process memory only.
    """
    return {
        "sql_used": False,
        "note": "No SQL database. Tasks use LanceDB; memory uses Markdown files.",
        "sections": {
            "meta": {
                "engine": "runtime",
                "kind": "process",
                "label": "Runtime",
                "path": None,
                "description": "Live process flags (provider, model, store types).",
            },
            "counts": {
                "engine": "derived",
                "kind": "summary",
                "label": "Summary",
                "path": None,
                "description": "Row counts derived from the dump below.",
            },
            "config": {
                "engine": "toml",
                "kind": "file",
                "label": "TOML file",
                "path": str(cfg.config_path),
                "description": "Butler config (secrets masked in API).",
            },
            "tasks": {
                "engine": "lancedb",
                "kind": "vector_doc_table",
                "label": "LanceDB (vector / doc table)",
                "path": str(cfg.tasks_uri),
                "table": "tasks",
                "description": "Task rows in a local LanceDB table — not SQL.",
            },
            "memory": {
                "engine": "markdown",
                "kind": "file_vault",
                "label": "Markdown vault",
                "path": str(cfg.memory_vault_path),
                "description": "preferences.md + notes/*.md (Obsidian-style).",
            },
            "session": {
                "engine": "json",
                "kind": "file",
                "label": "JSON file",
                "path": str(cfg.transcript_path),
                "description": "Single chat transcript (session.json).",
            },
            "pending": {
                "engine": "memory",
                "kind": "in_memory",
                "label": "In-memory",
                "path": None,
                "description": "Destructive actions waiting for yes/no — not persisted.",
            },
            "nudges": {
                "engine": "memory",
                "kind": "in_memory",
                "label": "In-memory",
                "path": None,
                "description": "Active reminder/brief banners — not persisted.",
            },
            "billing": {
                "engine": "json",
                "kind": "file",
                "label": "JSON file",
                "path": str(cfg.data_dir / "billing.json"),
                "description": "Cached credit balance snapshot.",
            },
            "proactive": {
                "engine": "mixed",
                "kind": "file+lancedb",
                "label": "Text stamp + LanceDB",
                "path": str(cfg.data_dir / "last_brief_date.txt"),
                "description": "Brief date file plus due-task preview from LanceDB.",
            },
            "files": {
                "engine": "filesystem",
                "kind": "raw_files",
                "label": "Raw files",
                "path": str(cfg.data_dir),
                "description": "Direct text of config/session/memory/billing files.",
            },
            "stores": {
                "engine": "catalog",
                "kind": "meta",
                "label": "Store map",
                "path": None,
                "description": "This catalog: which engine backs each section.",
            },
        },
    }


def collect_debug_dump(
    *,
    cfg: Any,
    tasks: Any,
    memory: Any,
    session_store: Any,
    pending: Any,
    nudges: Any,
    billing: Any,
    section: str | None = None,
) -> dict[str, Any]:
    """Build a read-only snapshot. Optional `section` returns only that key."""
    brief_path = Path(cfg.data_dir) / "last_brief_date.txt"
    pending_obj = pending.get() if pending is not None else None
    stores = store_catalog(cfg)

    sections: dict[str, Any] = {
        "meta": {
            "ok": True,
            "read_only": True,
            "provider": cfg.llm.provider,
            "model": cfg.llm.model,
            "sql_used": False,
            "task_store": {
                "engine": "lancedb",
                "kind": "vector_doc_table",
                "path": str(cfg.tasks_uri),
                "table": "tasks",
            },
            "memory_store": {
                "engine": "markdown" if cfg.memory.enabled else "disabled",
                "kind": "file_vault",
                "path": str(cfg.memory_vault_path),
            },
            "session_store": {
                "engine": "json",
                "kind": "file",
                "path": str(cfg.transcript_path),
            },
            "billing_store": {
                "engine": "json",
                "kind": "file",
                "path": str(cfg.data_dir / "billing.json"),
            },
        },
        "stores": stores,
        "config": redacted_config(cfg),
        "tasks": tasks.list(include_done=True, limit=500),
        "memory": _memory_entries(memory),
        "session": {
            "session_id": cfg.session_id,
            "messages": session_store.get_messages(),
            "ui_messages": session_store.get_ui_messages(),
        },
        "pending": pending_obj.to_dict() if pending_obj else None,
        "nudges": nudges.list_pending(),
        "billing": {
            "enabled": cfg.billing.enabled,
            **(billing.snapshot() if cfg.billing.enabled else {"balance_usd": None}),
        },
        "proactive": {
            "last_brief_date": (_read_text_if_exists(brief_path) or "").strip() or None,
            "due_for_notification": tasks.due_for_notification(
                overdue_repeat_hours=cfg.proactive.overdue_repeat_hours
            ),
        },
        "files": {
            "preferences.md": _read_text_if_exists(
                Path(cfg.memory_vault_path) / "preferences.md"
            ),
            "session.json": _read_text_if_exists(cfg.transcript_path),
            "billing.json": _read_text_if_exists(cfg.data_dir / "billing.json"),
            "last_brief_date.txt": _read_text_if_exists(brief_path),
            "config.toml": _read_text_if_exists(cfg.config_path),
        },
    }

    # Never leak secrets from raw file dumps
    if isinstance(sections["files"].get("config.toml"), str):
        text = sections["files"]["config.toml"]
        lines = []
        for line in text.splitlines():
            stripped = line.strip()
            if "=" in stripped and (
                stripped.startswith("api_key") or stripped.startswith("management_key")
            ):
                key = stripped.split("=", 1)[0].strip()
                lines.append(f'{key} = "***"')
            else:
                lines.append(line)
        sections["files"]["config.toml"] = "\n".join(lines)

    if section:
        key = section.strip().lower()
        if key not in sections:
            return {
                "ok": False,
                "error": f"unknown section: {key}",
                "sections": list(sections),
                "stores": stores,
            }
        info = stores["sections"].get(key)
        return {
            "ok": True,
            "section": key,
            "store": info,
            "data": sections[key],
        }

    return {
        "ok": True,
        "counts": {
            "tasks": len(sections["tasks"]),
            "memory": len(sections["memory"]),
            "session_messages": len(sections["session"]["messages"]),
            "nudges": len(sections["nudges"]),
        },
        **sections,
    }
