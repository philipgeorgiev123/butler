from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import lancedb
import pyarrow as pa


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _parse_dt(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _iso(value)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return _iso(dt)
    except ValueError:
        from butler.timeparse import parse_when

        dt = parse_when(text)
        return _iso(dt) if dt else None


def _as_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class TaskStore:
    """Flexible document task store on LanceDB (not a rigid SQL schema).

    Core fields are queryable; anything else lives in `extra` JSON.
    """

    TABLE = "tasks"

    def __init__(self, uri: Path | str):
        self.uri = Path(uri)
        self.uri.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = lancedb.connect(str(self.uri))
        self._ensure_table()

    def _schema(self) -> pa.Schema:
        return pa.schema(
            [
                ("id", pa.string()),
                ("title", pa.string()),
                ("notes", pa.string()),
                ("status", pa.string()),
                ("priority", pa.int32()),
                ("due_at", pa.string()),
                ("remind_at", pa.string()),
                ("tags_json", pa.string()),
                ("source", pa.string()),
                ("extra_json", pa.string()),
                ("created_at", pa.string()),
                ("updated_at", pa.string()),
                ("last_notified_at", pa.string()),
            ]
        )

    def _ensure_table(self) -> None:
        names = set(self._db.table_names())
        if self.TABLE not in names:
            empty = pa.Table.from_pylist([], schema=self._schema())
            self._db.create_table(self.TABLE, data=empty, mode="overwrite")

    def _table(self):
        return self._db.open_table(self.TABLE)

    def _row_to_dict(self, row: dict[str, Any]) -> dict[str, Any]:
        tags: list[str] = []
        try:
            tags = json.loads(row.get("tags_json") or "[]")
        except json.JSONDecodeError:
            tags = []
        extra: dict[str, Any] = {}
        try:
            extra = json.loads(row.get("extra_json") or "{}")
        except json.JSONDecodeError:
            extra = {}
        out = {
            "id": row.get("id"),
            "title": row.get("title") or "",
            "notes": row.get("notes") or "",
            "status": row.get("status") or "open",
            "priority": int(row.get("priority") or 0),
            "due_at": row.get("due_at") or None,
            "remind_at": row.get("remind_at") or None,
            "tags": tags if isinstance(tags, list) else [],
            "source": row.get("source") or "chat",
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "last_notified_at": row.get("last_notified_at") or None,
        }
        if extra:
            out["extra"] = extra
            # Surface flexible fields at top level without clobbering core keys
            for k, v in extra.items():
                if k not in out:
                    out[k] = v
        return out

    def _all_rows(self) -> list[dict[str, Any]]:
        tbl = self._table()
        try:
            df = tbl.to_pandas()
        except Exception:
            return []
        if df is None or df.empty:
            return []
        return df.to_dict(orient="records")

    def add(
        self,
        title: str,
        *,
        notes: str = "",
        priority: int = 0,
        due_at: Any = None,
        remind_at: Any = None,
        tags: Iterable[str] | str | None = None,
        source: str = "chat",
        status: str = "open",
        extra: dict[str, Any] | None = None,
        **flexible: Any,
    ) -> dict[str, Any]:
        with self._lock:
            now = _iso(_utcnow()) or ""
            tag_list: list[str]
            if isinstance(tags, (list, tuple, set)):
                tag_list = [str(t) for t in tags]
            elif isinstance(tags, str) and tags.strip():
                tag_list = [t.strip() for t in tags.split(",") if t.strip()]
            else:
                tag_list = []
            payload_extra = dict(extra or {})
            payload_extra.update({k: v for k, v in flexible.items() if v is not None})
            row = {
                "id": str(uuid.uuid4()),
                "title": title.strip(),
                "notes": notes or "",
                "status": status,
                "priority": int(priority or 0),
                "due_at": _parse_dt(due_at) or "",
                "remind_at": _parse_dt(remind_at) or "",
                "tags_json": json.dumps(tag_list),
                "source": source,
                "extra_json": json.dumps(payload_extra),
                "created_at": now,
                "updated_at": now,
                "last_notified_at": "",
            }
            self._table().add([row])
            return self._row_to_dict(row)

    def get(self, task_id: str | int) -> Optional[dict[str, Any]]:
        tid = str(task_id)
        with self._lock:
            for row in self._all_rows():
                if str(row.get("id")) == tid:
                    return self._row_to_dict(row)
        return None

    def list(
        self,
        *,
        status: str | None = None,
        include_done: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = [self._row_to_dict(r) for r in self._all_rows()]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        elif not include_done:
            rows = [r for r in rows if r.get("status") != "done"]

        def sort_key(r: dict[str, Any]):
            return (
                -int(r.get("priority") or 0),
                r.get("due_at") or "9999",
                r.get("created_at") or "",
            )

        rows.sort(key=sort_key)
        return rows[:limit]

    def update(self, task_id: str | int, **fields: Any) -> Optional[dict[str, Any]]:
        tid = str(task_id)
        with self._lock:
            rows = self._all_rows()
            idx = next((i for i, r in enumerate(rows) if str(r.get("id")) == tid), None)
            if idx is None:
                return None
            row = dict(rows[idx])
            if "title" in fields and fields["title"] is not None:
                row["title"] = str(fields["title"]).strip()
            if "notes" in fields and fields["notes"] is not None:
                row["notes"] = str(fields["notes"])
            if "status" in fields and fields["status"] is not None:
                row["status"] = str(fields["status"])
            if "priority" in fields and fields["priority"] is not None:
                row["priority"] = int(fields["priority"])
            if "due_at" in fields:
                row["due_at"] = _parse_dt(fields["due_at"]) or ""
            if "remind_at" in fields:
                row["remind_at"] = _parse_dt(fields["remind_at"]) or ""
            if "tags" in fields and fields["tags"] is not None:
                tags = fields["tags"]
                tag_list = (
                    [str(t) for t in tags]
                    if isinstance(tags, (list, tuple, set))
                    else [t.strip() for t in str(tags).split(",") if t.strip()]
                )
                row["tags_json"] = json.dumps(tag_list)
            if "last_notified_at" in fields:
                row["last_notified_at"] = _parse_dt(fields["last_notified_at"]) or ""
            if "source" in fields and fields["source"] is not None:
                row["source"] = str(fields["source"])

            try:
                extra = json.loads(row.get("extra_json") or "{}")
            except json.JSONDecodeError:
                extra = {}
            if "extra" in fields and isinstance(fields["extra"], dict):
                extra.update(fields["extra"])
            reserved = {
                "title",
                "notes",
                "status",
                "priority",
                "due_at",
                "remind_at",
                "tags",
                "last_notified_at",
                "source",
                "extra",
                "task_id",
                "id",
            }
            for k, v in fields.items():
                if k not in reserved and v is not None:
                    extra[k] = v
            row["extra_json"] = json.dumps(extra)
            row["updated_at"] = _iso(_utcnow()) or ""

            rows[idx] = row
            # Rewrite table (small local store; fine for personal butler scale)
            table = pa.Table.from_pylist(rows, schema=self._schema())
            self._db.create_table(self.TABLE, data=table, mode="overwrite")
            return self._row_to_dict(row)

    def complete(self, task_id: str | int) -> Optional[dict[str, Any]]:
        return self.update(task_id, status="done")

    def delete(self, task_id: str | int) -> Optional[dict[str, Any]]:
        """Permanently remove a task from the store."""
        tid = str(task_id)
        with self._lock:
            rows = self._all_rows()
            idx = next((i for i, r in enumerate(rows) if str(r.get("id")) == tid), None)
            if idx is None:
                return None
            removed = self._row_to_dict(rows[idx])
            del rows[idx]
            table = pa.Table.from_pylist(rows, schema=self._schema())
            self._db.create_table(self.TABLE, data=table, mode="overwrite")
            return removed

    def due_for_notification(
        self,
        *,
        now: datetime | None = None,
        overdue_repeat_hours: float = 4.0,
    ) -> list[dict[str, Any]]:
        """Tasks that need a first reminder or a rate-limited overdue check-in."""
        now_dt = now or _utcnow()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        out: list[dict[str, Any]] = []
        repeat = max(0.25, float(overdue_repeat_hours or 4.0))
        for task in self.list(include_done=False, limit=500):
            if task.get("status") not in ("open", "snoozed"):
                continue
            remind = _as_utc(task.get("remind_at"))
            due = _as_utc(task.get("due_at"))
            trigger = None
            kind = "remind"
            if remind is not None and remind <= now_dt:
                trigger = remind
                kind = "remind"
            elif due is not None and due <= now_dt:
                trigger = due
                kind = "due"
            if trigger is None:
                continue
            last = _as_utc(task.get("last_notified_at"))
            if last is None or last < trigger:
                item = dict(task)
                item["_nudge_kind"] = kind
                out.append(item)
                continue
            # Still overdue/past remind: gentle re-nudge after repeat window
            age_h = (now_dt - last).total_seconds() / 3600.0
            if age_h >= repeat:
                item = dict(task)
                item["_nudge_kind"] = "overdue"
                out.append(item)
        return out

    def open_summary(self, *, limit: int = 20) -> list[dict[str, Any]]:
        return self.list(include_done=False, limit=limit)


# Back-compat alias used by tools/agent
TaskRepo = TaskStore


def task_to_dict(task: dict[str, Any]) -> dict[str, Any]:
    return dict(task)
