from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler

from butler.config import ButlerConfig
from butler.store.tasks import TaskStore
from butler.timeparse import resolve_tz

logger = logging.getLogger(__name__)


@dataclass
class Nudge:
    id: str
    task_id: str
    message: str
    created_at: str
    type: str = "reminder"
    dismissed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "task_id": self.task_id,
            "message": self.message,
            "created_at": self.created_at,
            "type": self.type,
            "dismissed": self.dismissed,
        }


class NudgeQueue:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: list[Nudge] = []

    def push(self, nudge: Nudge) -> None:
        with self._lock:
            for existing in self._items:
                if (
                    not existing.dismissed
                    and existing.task_id == nudge.task_id
                    and existing.type == nudge.type
                ):
                    existing.message = nudge.message
                    existing.created_at = nudge.created_at
                    existing.id = nudge.id
                    return
            self._items.append(nudge)

    def list_pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [n.to_dict() for n in self._items if not n.dismissed]

    def dismiss(self, nudge_id: str | None = None) -> None:
        with self._lock:
            if nudge_id is None:
                for n in self._items:
                    n.dismissed = True
                return
            for n in self._items:
                if n.id == nudge_id:
                    n.dismissed = True

    def dismiss_for_task(self, task_id: str) -> None:
        tid = str(task_id)
        with self._lock:
            for n in self._items:
                if n.task_id == tid and not n.dismissed:
                    n.dismissed = True

    def prune_inactive(self, active_task_ids: set[str]) -> int:
        """Dismiss nudges whose task is gone or no longer active."""
        dropped = 0
        with self._lock:
            for n in self._items:
                if n.dismissed:
                    continue
                if n.task_id not in active_task_ids:
                    n.dismissed = True
                    dropped += 1
        return dropped


def _notify_desktop(title: str, message: str) -> None:
    try:
        from plyer import notification

        notification.notify(title=title, message=message, app_name="Butler", timeout=10)
    except Exception as e:
        logger.debug("desktop notify failed: %s", e)


def _parse_hhmm(value: str) -> time | None:
    raw = (value or "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    try:
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        return time(hour=h % 24, minute=m % 60)
    except (ValueError, IndexError):
        return None


def in_quiet_hours(now_local: datetime, start_s: str, end_s: str) -> bool:
    start = _parse_hhmm(start_s)
    end = _parse_hhmm(end_s)
    if start is None or end is None:
        return False
    clock = time(now_local.hour, now_local.minute)
    if start == end:
        return False
    if start < end:
        return start <= clock < end
    # Wraps midnight
    return clock >= start or clock < end


class ProactiveService:
    def __init__(self, cfg: ButlerConfig, tasks: TaskStore, nudges: NudgeQueue):
        self.cfg = cfg
        self.tasks = tasks
        self.nudges = nudges
        self._scheduler: BackgroundScheduler | None = None
        self._brief_stamp_path = Path(cfg.data_dir) / "last_brief_date.txt"

    def start(self) -> None:
        if not self.cfg.proactive.enabled:
            return
        self._scheduler = BackgroundScheduler()
        self._scheduler.add_job(
            self.scan_once,
            "interval",
            seconds=max(15, int(self.cfg.proactive.interval_seconds)),
            id="butler_due_scan",
            replace_existing=True,
        )
        self._scheduler.add_job(
            self.maybe_daily_brief,
            "interval",
            seconds=max(60, int(self.cfg.proactive.interval_seconds)),
            id="butler_daily_brief",
            replace_existing=True,
        )
        self._scheduler.start()
        try:
            self.scan_once()
            self.maybe_daily_brief()
        except Exception:
            logger.exception("initial proactive scan failed")

    def stop(self) -> None:
        if self._scheduler:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None

    def _local_now(self) -> datetime:
        tz = resolve_tz(self.cfg.proactive.timezone)
        return datetime.now(tz)

    def _desktop_allowed(self, now_local: datetime) -> bool:
        if not self.cfg.proactive.desktop_notifications:
            return False
        return not in_quiet_hours(
            now_local,
            self.cfg.proactive.quiet_hours_start,
            self.cfg.proactive.quiet_hours_end,
        )

    def scan_once(self) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        now_local = self._local_now()
        fired: list[dict[str, Any]] = []
        due = self.tasks.due_for_notification(
            now=now,
            overdue_repeat_hours=self.cfg.proactive.overdue_repeat_hours,
        )
        for task in due:
            kind = task.get("_nudge_kind") or "remind"
            title = task.get("title") or "a task"
            if kind == "overdue":
                msg = f"Still waiting on: {title}"
                ntype = "overdue"
            elif kind == "due":
                msg = f"Due: {title}"
                ntype = "reminder"
            else:
                msg = f"Reminder: {title}"
                ntype = "reminder"
            nudge = Nudge(
                id=f"task-{task['id']}-{int(now.timestamp())}",
                task_id=str(task["id"]),
                message=msg,
                created_at=now.isoformat(),
                type=ntype,
            )
            self.nudges.push(nudge)
            if self._desktop_allowed(now_local):
                _notify_desktop("Butler", msg)
            # Snoozed → open after a reminder fires so it shows in the Open list again
            patch: dict[str, Any] = {"last_notified_at": now}
            if task.get("status") == "snoozed":
                patch["status"] = "open"
            self.tasks.update(task["id"], **patch)
            fired.append(task)
        return fired

    def _brief_already_sent_today(self, day_key: str) -> bool:
        try:
            if not self._brief_stamp_path.is_file():
                return False
            return self._brief_stamp_path.read_text(encoding="utf-8").strip() == day_key
        except OSError:
            return False

    def _mark_brief_sent(self, day_key: str) -> None:
        try:
            self._brief_stamp_path.write_text(day_key, encoding="utf-8")
        except OSError:
            logger.debug("could not write brief stamp", exc_info=True)

    def build_brief_message(self) -> str:
        open_tasks = self.tasks.list(include_done=False, limit=30)
        if not open_tasks:
            return "Good morning - your list is clear. Nothing urgent on the plate."
        now = datetime.now(timezone.utc)
        overdue: list[str] = []
        soon: list[str] = []
        other: list[str] = []
        for t in open_tasks:
            title = t.get("title") or "(untitled)"
            due = t.get("due_at")
            remind = t.get("remind_at")
            stamp = due or remind
            past = False
            if stamp:
                try:
                    text = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
                    dt = datetime.fromisoformat(text)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    past = dt <= now
                except ValueError:
                    past = False
            if past:
                overdue.append(title)
            elif stamp:
                soon.append(title)
            else:
                other.append(title)
        lines = ["Good morning - here is what is on your plate:"]
        if overdue:
            lines.append("Overdue: " + "; ".join(overdue[:5]))
        if soon:
            lines.append("Coming up: " + "; ".join(soon[:5]))
        if other:
            lines.append("Also open: " + "; ".join(other[:5]))
        return "\n".join(lines)

    def maybe_daily_brief(self) -> dict[str, Any] | None:
        now_local = self._local_now()
        hour = int(self.cfg.proactive.brief_hour)
        minute = int(self.cfg.proactive.brief_minute)
        if (now_local.hour, now_local.minute) < (hour, minute):
            return None
        day_key = now_local.date().isoformat()
        if self._brief_already_sent_today(day_key):
            return None
        msg = self.build_brief_message()
        now = datetime.now(timezone.utc)
        nudge = Nudge(
            id=f"brief-{day_key}",
            task_id="__brief__",
            message=msg,
            created_at=now.isoformat(),
            type="brief",
        )
        self.nudges.push(nudge)
        if self._desktop_allowed(now_local):
            _notify_desktop("Butler", "Morning brief ready")
        self._mark_brief_sent(day_key)
        return nudge.to_dict()
