# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Plain data objects mirroring the Microsoft Graph To Do resources."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Graph mostly returns "UTC"; a few Windows zone names may show up when a task was written by a Windows client.
_WINDOWS_ZONES = {
    "UTC": "UTC",
    "Romance Standard Time": "Europe/Paris",
    "W. Europe Standard Time": "Europe/Berlin",
    "GMT Standard Time": "Europe/London",
    "Pacific Standard Time": "America/Los_Angeles",
    "Eastern Standard Time": "America/New_York",
}


def _zone(name: str | None) -> ZoneInfo | timezone:
    if not name:
        return UTC
    try:
        return ZoneInfo(_WINDOWS_ZONES.get(name, name))
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def parse_graph_datetime(value: dict[str, Any] | None) -> datetime | None:
    """Parse a Graph ``dateTimeTimeZone`` object into an aware datetime."""
    if not value or not value.get("dateTime"):
        return None
    raw: str = value["dateTime"]
    if "." in raw:  # Graph sends 7 fractional digits, Python accepts at most 6
        head, frac = raw.split(".", 1)
        raw = f"{head}.{frac[:6]}"
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_zone(value.get("timeZone")))
    return parsed


def format_graph_datetime(moment: datetime) -> dict[str, str]:
    """Serialise an aware datetime as a Graph ``dateTimeTimeZone`` in UTC."""
    if moment.tzinfo is None:
        raise ValueError("naive datetime: attach a time zone before sending it to Graph")
    utc = moment.astimezone(UTC)
    return {"dateTime": utc.strftime("%Y-%m-%dT%H:%M:%S.0000000"), "timeZone": "UTC"}


def parse_graph_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO 8601 timestamp such as ``createdDateTime`` (always UTC, ``Z`` suffix)."""
    if not value:
        return None
    return parse_graph_datetime({"dateTime": value.rstrip("Z"), "timeZone": "UTC"})


def local_due_date(due: datetime | None, zone: ZoneInfo) -> date | None:
    """The day a due date stands for. To Do stores a *date* but returns it in two shapes:
    local midnight expressed in UTC (official apps: 22:00/23:00 UTC the day before for Paris), or 00:00 UTC of the
    day itself (what Graph echoes for tasks it normalised, and what Ticked writes). 00:00 UTC is read as that UTC
    date; anything else is converted to the user's zone first (verified on a real account, 02/12/2026)."""
    if due is None:
        return None
    utc = due.astimezone(UTC)
    if (utc.hour, utc.minute, utc.second) == (0, 0, 0):
        return utc.date()
    return due.astimezone(zone).date()


@dataclass
class TodoList:
    id: str
    name: str
    is_owner: bool = True
    is_shared: bool = False
    wellknown_name: str = "none"  # "defaultList", "flaggedEmails" or "none"

    @classmethod
    def from_graph(cls, data: dict[str, Any]) -> TodoList:
        return cls(
            id=data["id"],
            name=data.get("displayName", ""),
            is_owner=data.get("isOwner", True),
            is_shared=data.get("isShared", False),
            wellknown_name=data.get("wellknownListName", "none"),
        )


@dataclass
class Step:
    id: str
    title: str
    checked: bool = False

    @classmethod
    def from_graph(cls, data: dict[str, Any]) -> Step:
        return cls(id=data["id"], title=data.get("displayName", ""), checked=data.get("isChecked", False))


@dataclass
class Task:
    id: str
    title: str
    status: str = "notStarted"
    importance: str = "normal"
    note: str = ""
    due: datetime | None = None
    reminder: datetime | None = None
    reminder_on: bool = False
    recurrence: dict[str, Any] | None = None
    categories: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    created: datetime | None = None
    modified: datetime | None = None
    completed: datetime | None = None
    has_attachments: bool = False

    @property
    def done(self) -> bool:
        return self.status == "completed"

    def still_ringing(self, rang: datetime | None) -> bool:
        """The reminder that rang at ``rang`` still stands. A recurring task completed elsewhere keeps its id but
        moves to the next occurrence, open, with a later reminder: that one has not rung (18/12/2026)."""
        return not self.done and self.reminder_on and self.reminder is not None and self.reminder == rang

    @classmethod
    def from_graph(cls, data: dict[str, Any]) -> Task:
        body = data.get("body") or {}
        return cls(
            id=data["id"],
            title=data.get("title", ""),
            status=data.get("status", "notStarted"),
            importance=data.get("importance", "normal"),
            note=body.get("content", ""),  # may be HTML when contentType is "html"; handled by the UI later
            due=parse_graph_datetime(data.get("dueDateTime")),
            reminder=parse_graph_datetime(data.get("reminderDateTime")),
            reminder_on=data.get("isReminderOn", False),
            recurrence=data.get("recurrence"),
            categories=list(data.get("categories") or []),
            steps=[Step.from_graph(item) for item in data.get("checklistItems") or []],
            created=parse_graph_timestamp(data.get("createdDateTime")),
            modified=parse_graph_timestamp(data.get("lastModifiedDateTime")),
            completed=parse_graph_datetime(data.get("completedDateTime")),
            has_attachments=bool(data.get("hasAttachments")),
        )


def new_task_payload(
    title: str,
    *,
    due: datetime | None = None,
    reminder: datetime | None = None,
    note: str | None = None,
    importance: str | None = None,
    steps: list[str] | None = None,
) -> dict[str, Any]:
    """Build the JSON body for ``POST /me/todo/lists/{id}/tasks``."""
    payload: dict[str, Any] = {"title": title}
    if due is not None:
        payload.update(due_payload(due.date()))
    if reminder is not None:
        payload["reminderDateTime"] = format_graph_datetime(reminder)
        payload["isReminderOn"] = True
    if note:
        payload["body"] = {"content": note, "contentType": "text"}
    if importance:
        payload["importance"] = importance
    if steps:
        payload["checklistItems"] = [{"displayName": step} for step in steps]
    return payload


# --- local time zone ----------------------------------------------------------------------------------


def local_zone() -> ZoneInfo:
    """The user's IANA zone (needed for DST-correct due dates), from $TZ or /etc/localtime."""
    import os
    from pathlib import Path

    candidates = [os.environ.get("TZ", "").lstrip(":")]
    try:
        target = str(Path("/etc/localtime").resolve())
        if "zoneinfo/" in target:
            candidates.append(target.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    for name in candidates:
        if name:
            try:
                return ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError):
                continue
    return ZoneInfo("UTC")


# --- simple recurrences -------------------------------------------------------------------------------

REPEAT_KINDS = ("none", "daily", "weekdays", "weekly", "monthly", "yearly")
REPEAT_UNITS = ("day", "week", "month", "year")
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTH_NAMES = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)


def make_recurrence(kind: str, start: date) -> dict[str, Any] | None:
    """Graph ``patternedRecurrence`` for the simple choices the UI offers, anchored on ``start``."""
    if kind == "none":
        return None
    patterns: dict[str, dict[str, Any]] = {
        "daily": {"type": "daily", "interval": 1},
        "weekdays": {"type": "weekly", "interval": 1, "daysOfWeek": list(_DAYS[:5]), "firstDayOfWeek": "monday"},
        "weekly": {"type": "weekly", "interval": 1, "daysOfWeek": [_DAYS[start.weekday()]], "firstDayOfWeek": "monday"},
        "monthly": {"type": "absoluteMonthly", "interval": 1, "dayOfMonth": start.day},
        "yearly": {"type": "absoluteYearly", "interval": 1, "dayOfMonth": start.day, "month": start.month},
    }
    if kind not in patterns:
        raise ValueError(f"unknown repeat kind {kind!r}")
    return {"pattern": patterns[kind], "range": {"type": "noEnd", "startDate": start.isoformat()}}


def recurrence_kind(recurrence: dict[str, Any] | None) -> str:
    """Map a Graph recurrence back to a simple choice, or ``"custom"`` when the UI cannot edit it."""
    if not recurrence:
        return "none"
    pattern = recurrence.get("pattern") or {}
    if pattern.get("interval", 1) != 1:
        return "custom"
    kind = pattern.get("type")
    if kind == "daily":
        return "daily"
    days = pattern.get("daysOfWeek") or []
    if kind == "weekly" and len(days) == 1:
        return "weekly"
    if kind == "weekly" and sorted(days, key=_DAYS.index) == list(_DAYS[:5]):
        return "weekdays"
    if kind == "absoluteMonthly":
        return "monthly"
    if kind == "absoluteYearly":
        return "yearly"
    return "custom"


def due_payload(day: date | None, zone: ZoneInfo | None = None) -> dict[str, Any]:
    """PATCH/POST body setting (or clearing) the due date.

    Sent as the day itself at 00:00 UTC: sending local midnight in UTC (23:00 the day before) was sometimes stored as
    the previous day by Graph (bug seen 02/12/2026). ``zone`` is kept for callers but no longer needed."""
    if day is None:
        return {"dueDateTime": None}
    return {"dueDateTime": {"dateTime": f"{day.isoformat()}T00:00:00.0000000", "timeZone": "UTC"}}


def reminder_payload(moment: datetime | None) -> dict[str, Any]:
    if moment is None:
        return {"isReminderOn": False, "reminderDateTime": None}
    return {"isReminderOn": True, "reminderDateTime": format_graph_datetime(moment)}


def make_custom_recurrence(interval: int, unit: str, start: date, weekdays: list[int] | None = None) -> dict[str, Any]:
    """Every ``interval`` days / weeks (on ``weekdays``, 0 = Monday) / months / years, anchored on ``start``."""
    interval = max(1, int(interval))
    if unit == "day":
        pattern: dict[str, Any] = {"type": "daily", "interval": interval}
    elif unit == "week":
        days = sorted(set(weekdays or [start.weekday()]))
        pattern = {
            "type": "weekly",
            "interval": interval,
            "daysOfWeek": [_DAYS[d] for d in days],
            "firstDayOfWeek": "monday",
        }
    elif unit == "month":
        pattern = {"type": "absoluteMonthly", "interval": interval, "dayOfMonth": start.day}
    elif unit == "year":
        pattern = {"type": "absoluteYearly", "interval": interval, "dayOfMonth": start.day, "month": start.month}
    else:
        raise ValueError(f"unknown unit {unit!r}")
    return {"pattern": pattern, "range": {"type": "noEnd", "startDate": start.isoformat()}}


def describe_recurrence(recurrence: dict[str, Any] | None) -> tuple[int, str, list[int]] | None:
    """(interval, unit, weekdays) for the custom-repeat editor, or None when the pattern is not one of ours."""
    if not recurrence:
        return None
    pattern = recurrence.get("pattern") or {}
    units = {"daily": "day", "weekly": "week", "absoluteMonthly": "month", "absoluteYearly": "year"}
    unit = units.get(pattern.get("type", ""))
    if unit is None:
        return None
    days = [_DAYS.index(day) for day in pattern.get("daysOfWeek") or [] if day in _DAYS]
    return int(pattern.get("interval", 1)), unit, days
