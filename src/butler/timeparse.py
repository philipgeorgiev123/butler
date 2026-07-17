from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo


_DURATION_RE = re.compile(
    r"^\s*(?:in\s+)?(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)\s*$",
    re.I,
)


def resolve_tz(name: str | None) -> timezone | ZoneInfo:
    raw = (name or "").strip()
    if not raw:
        return datetime.now().astimezone().tzinfo or timezone.utc
    try:
        return ZoneInfo(raw)
    except Exception:
        return datetime.now().astimezone().tzinfo or timezone.utc


def parse_when(
    value: Any,
    *,
    now: datetime | None = None,
    tz_name: str | None = None,
) -> datetime | None:
    """Parse ISO or natural-language time into an aware datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=resolve_tz(tz_name))
        return dt

    text = str(value).strip()
    if not text:
        return None

    tz = resolve_tz(tz_name)
    base = now or datetime.now(tz)
    if base.tzinfo is None:
        base = base.replace(tzinfo=tz)
    else:
        base = base.astimezone(tz)

    m = _DURATION_RE.match(text)
    if m:
        amount = int(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("m"):
            return base + timedelta(minutes=amount)
        if unit.startswith("h"):
            return base + timedelta(hours=amount)
        return base + timedelta(days=amount)

    iso = text
    if iso.endswith("Z"):
        iso = iso[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt
    except ValueError:
        pass

    try:
        import dateparser
    except ImportError:
        return None

    parsed = dateparser.parse(
        text,
        settings={
            "TIMEZONE": str(getattr(tz, "key", None) or "UTC"),
            "RETURN_AS_TIMEZONE_AWARE": True,
            "PREFER_DATES_FROM": "future",
            "RELATIVE_BASE": base.replace(tzinfo=None),
        },
    )
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def to_iso(value: Any, *, now: datetime | None = None, tz_name: str | None = None) -> str | None:
    dt = parse_when(value, now=now, tz_name=tz_name)
    if dt is None:
        return None
    return dt.isoformat()
