# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Application service: what the user can do with tasks, as intentions.

The interface calls these methods and never builds Microsoft Graph payloads, never touches the cache or the HTTP
client directly. Business rules live here, where they are tested without GTK:

- a repeat needs a due date (setting one adds today; removing the due date removes the repeat);
- a task typed in a computed view lands where it will be seen (Today/Planned: due today; Important: starred);
- a whitespace-only note is an empty note (the Android app stores "\\r\\n").
"""

from __future__ import annotations

import json
import mimetypes
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .files import attachment_path, write_private
from .models import (
    Task,
    TodoList,
    due_payload,
    local_due_date,
    make_custom_recurrence,
    make_recurrence,
    reminder_payload,
)
from .ports import AttachmentProvider
from .store import Store, is_local
from .sync import SyncEngine
from .when import QuickAdd

TODAY, IMPORTANT, PLANNED, ALL, SEARCH = "__today__", "__important__", "__planned__", "__all__", "__search__"
NEXT_7, NEXT_30 = "__next7__", "__next30__"
SMART_VIEWS = (TODAY, IMPORTANT, NEXT_7, NEXT_30, PLANNED, ALL)
# rolling windows of due dates, one view per task: Today keeps today and what is late
DUE_WINDOWS = {NEXT_7: (1, 7), NEXT_30: (8, 30)}
FLAGGED_EMAILS = "flaggedEmails"


MAX_FILE_BYTES = 3 * 1024 * 1024  # Graph takes larger files only through upload sessions, refused to personal accounts


class FileTooLarge(Exception):
    """Above the 3 MB Microsoft To Do accepts here."""


class NotSyncedYet(Exception):
    """The task only exists locally: server-side operations (files) must wait for the next sync."""


@dataclass
class Placed:
    task_id: str
    list_id: str


@dataclass
class Refused:
    """A task whose changes the server refused: they wait for the user to retry or abandon them."""

    task_id: str
    title: str
    error: str
    changes: int


class TaskService:
    def __init__(
        self, engine: SyncEngine, store: Store, attachments: AttachmentProvider, files_cache: Path, zone: ZoneInfo
    ) -> None:
        self._engine = engine
        self._store = store
        self._attachments = attachments
        self._files_cache = files_cache
        self.zone = zone

    # --- reading --------------------------------------------------------------------------------------

    def current_id(self, task_id: str) -> str:
        """A temporary id may have been replaced by the server's during a sync."""
        return self._engine.renamed.get(task_id, task_id)

    def task(self, task_id: str) -> Task | None:
        return self._store.task(self.current_id(task_id))

    def snapshot(self, task_id: str) -> str | None:
        """A comparable fingerprint of the task, to know whether a view must be refreshed."""
        raw = self._store.raw_task(self.current_id(task_id))
        return json.dumps(raw, sort_keys=True) if raw is not None else None

    def list_of(self, task_id: str) -> str | None:
        return self._store.task_list_id(self.current_id(task_id))

    def lists(self, *, include_flagged: bool = True) -> list[TodoList]:
        return [item for item in self._store.lists() if include_flagged or item.wellknown_name != FLAGGED_EMAILS]

    def list_name(self, list_id: str) -> str | None:
        return self._store.list_name(list_id)

    def is_special(self, list_id: str) -> bool:
        """Default and flagged-emails lists cannot be renamed or deleted."""
        return any(item.id == list_id and item.wellknown_name != "none" for item in self._store.lists())

    def default_list_id(self) -> str | None:
        lists = self._store.lists()
        default = next((item for item in lists if item.wellknown_name == "defaultList"), None)
        return (default or lists[0]).id if lists else None

    def tasks(self, list_id: str, *, include_done: bool = False) -> list[Task]:
        return self._store.tasks(list_id, include_done=include_done)

    def view(self, view_id: str, now: datetime, query: str = "") -> list[tuple[str, Task]]:
        """(list id, task) of a computed view."""
        if view_id == TODAY:
            return self._store.today(now, self.zone)
        if view_id in DUE_WINDOWS:
            first, last = DUE_WINDOWS[view_id]
            today = now.astimezone(self.zone).date()
            return self._store.due_between(today + timedelta(days=first), today + timedelta(days=last), self.zone)
        if view_id == IMPORTANT:
            return self._store.important()
        if view_id == PLANNED:
            return self._store.planned(self.zone)
        if view_id == ALL:
            return self._store.all_open()
        if view_id == SEARCH:
            return self._store.search(query)
        raise ValueError(view_id)

    def pending_count(self) -> int:
        return len(self._store.pending())

    def refused(self) -> list[Refused]:
        by_task: dict[str, Refused] = {}
        for entry in self._store.failed():
            if not entry.task_id:
                continue
            item = by_task.get(entry.task_id)
            if item is None:
                task = self._store.task(entry.task_id)
                title = task.title if task else (entry.payload or {}).get("title", "")
                item = by_task[entry.task_id] = Refused(entry.task_id, title, entry.last_error or "", 0)
            item.changes += 1
        return list(by_task.values())

    def retry_refused(self, task_id: str) -> None:
        self._engine.retry_refused(task_id)

    def abandon_refused(self, task_id: str) -> None:
        self._engine.abandon_refused(task_id)

    # --- tasks ----------------------------------------------------------------------------------------

    def placement(self, parsed: QuickAdd, current: str, today: date) -> tuple[str | None, date | None, bool]:
        """Where a typed task goes, its due date and importance, given the view it was typed in."""
        smart = current in SMART_VIEWS or current == SEARCH
        list_id = parsed.list_id or (self.default_list_id() if smart else current)
        due = parsed.due
        if current in (TODAY, PLANNED) and due is None and parsed.reminder is None:
            due = today  # so the new task shows up where it was typed
        elif current in DUE_WINDOWS and due is None:
            due = today + timedelta(days=DUE_WINDOWS[current][0])
        return list_id, due, parsed.important or current == IMPORTANT

    def quick_add(self, parsed: QuickAdd, current: str, today: date) -> Placed | None:
        list_id, due, important = self.placement(parsed, current, today)
        if not list_id:
            return None
        payload: dict[str, Any] = {"title": parsed.title}
        if due:
            payload.update(due_payload(due))
        if parsed.reminder:
            payload.update(reminder_payload(parsed.reminder))
        if important:
            payload["importance"] = "high"
        return Placed(self._engine.add_task(list_id, payload), list_id)

    def set_title(self, task_id: str, title: str) -> bool:
        title = title.strip()
        if not title:
            return False
        self._engine.update_task(task_id, {"title": title})
        return True

    def set_important(self, task_id: str, important: bool) -> None:
        self._engine.update_task(task_id, {"importance": "high" if important else "normal"})

    def set_done(self, task_id: str, done: bool) -> None:
        self._engine.complete_task(task_id, done)

    def set_note(self, task_id: str, text: str) -> bool:
        """Save the note if it really changed; whitespace-only counts as empty."""
        task = self.task(task_id)
        if task is None:
            return False
        stored = task.note
        if text.strip() == stored.strip() and (not text.strip() or text == stored):
            return False
        self._engine.update_task(task_id, {"body": {"content": text, "contentType": "text"}})
        return True

    def set_due(self, task_id: str, day: date | None) -> None:
        patch = due_payload(day)
        task = self.task(task_id)
        if day is None and task is not None and task.recurrence:
            patch["recurrence"] = None  # a repeat needs a due date
        self._engine.update_task(task_id, patch)

    def set_reminder(self, task_id: str, moment: datetime | None) -> None:
        self._engine.update_task(task_id, reminder_payload(moment))

    def _anchor(self, task_id: str, today: date) -> tuple[date, dict[str, Any]]:
        """The day a repeat starts from: the due date, or today (then set as due date too)."""
        task = self.task(task_id)
        due = local_due_date(task.due, self.zone) if task else None
        if due is not None:
            return due, {}
        return today, due_payload(today)

    def set_repeat(self, task_id: str, kind: str, today: date) -> None:
        if kind == "none":
            self._engine.update_task(task_id, {"recurrence": None})
            return
        start, patch = self._anchor(task_id, today)
        patch["recurrence"] = make_recurrence(kind, start)
        self._engine.update_task(task_id, patch)

    def set_custom_repeat(self, task_id: str, interval: int, unit: str, weekdays: list[int], today: date) -> None:
        start, patch = self._anchor(task_id, today)
        patch["recurrence"] = make_custom_recurrence(interval, unit, start, weekdays)
        self._engine.update_task(task_id, patch)

    def delete(self, task_id: str) -> None:
        self._engine.delete_task(task_id)

    # --- steps ----------------------------------------------------------------------------------------

    def add_step(self, task_id: str, title: str) -> str | None:
        title = title.strip()
        return self._engine.add_step(task_id, title) if title else None

    def check_step(self, task_id: str, step_id: str, checked: bool) -> None:
        self._engine.check_step(task_id, step_id, checked)

    def rename_step(self, task_id: str, step_id: str, title: str) -> bool:
        title = title.strip()
        task = self.task(task_id)
        current_step = self.current_id(step_id)
        old = next((step.title for step in (task.steps if task else []) if step.id == current_step), None)
        if not title or title == old:
            return False
        self._engine.rename_step(task_id, step_id, title)
        return True

    def delete_step(self, task_id: str, step_id: str) -> None:
        self._engine.delete_step(task_id, step_id)

    def promote_step(self, task_id: str, step_id: str, title: str) -> str | None:
        """Turn a step into a task of the same list; the step goes away."""
        list_id = self.list_of(task_id)
        if list_id is None:
            return None
        new_id = self._engine.add_task(list_id, {"title": title})
        self._engine.delete_step(task_id, step_id)
        return new_id

    # --- lists (need the server at once: call from a worker thread) ------------------------------------

    def create_list(self, name: str) -> TodoList:
        return self._engine.create_list(name.strip())

    def rename_list(self, list_id: str, name: str) -> None:
        self._engine.rename_list(list_id, name.strip())

    def delete_list(self, list_id: str) -> None:
        self._engine.delete_list(list_id)

    def task_count(self, list_id: str, *, include_done: bool = True) -> int:
        return len(self._store.tasks(list_id, include_done=include_done))

    # --- files (online only: call from a worker thread) ---------------------------------------------

    def _server_ids(self, task_id: str) -> tuple[str, str]:
        task_id = self.current_id(task_id)
        list_id = self._store.task_list_id(task_id)
        if list_id is None or is_local(task_id):
            raise NotSyncedYet(task_id)
        return list_id, task_id

    def has_files(self, task_id: str) -> bool:
        task = self.task(task_id)
        return bool(task and task.has_attachments)

    def files(self, task_id: str) -> list[dict[str, Any]]:
        return self._attachments.attachments(*self._server_ids(task_id))

    def download_file(self, task_id: str, attachment: dict[str, Any]) -> Path:
        """A private local copy, at a path the server's file name cannot choose."""
        target = attachment_path(self._files_cache, attachment["id"], attachment.get("name", ""))
        write_private(target, self._attachments.download_attachment(*self._server_ids(task_id), attachment["id"]))
        return target

    def add_file(self, task_id: str, path: Path) -> dict[str, Any]:
        if path.stat().st_size > MAX_FILE_BYTES:  # checked before reading it all into memory
            raise FileTooLarge(path.name)
        list_id, server_id = self._server_ids(task_id)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        added = self._attachments.add_attachment(list_id, server_id, path.name, path.read_bytes(), mime)
        self._mark_attachments(server_id, list_id, True)
        return added

    def delete_file(self, task_id: str, attachment_id: str, *, remaining: int) -> None:
        list_id, server_id = self._server_ids(task_id)
        self._attachments.delete_attachment(list_id, server_id, attachment_id)
        self._mark_attachments(server_id, list_id, remaining > 0)

    def _mark_attachments(self, task_id: str, list_id: str, present: bool) -> None:
        raw = self._store.raw_task(task_id) or {"id": task_id}
        raw["hasAttachments"] = present
        self._store.put_task(list_id, raw)

    # --- account ------------------------------------------------------------------------------------

    def forget_everything(self) -> None:
        """Sign-out: the local copy, pending changes and id renames go away."""
        self._store.reset()
        self._engine.renamed.clear()
