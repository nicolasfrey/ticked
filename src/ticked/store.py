# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Local SQLite cache of lists and tasks, plus the outbox of changes waiting to reach Microsoft.

Tasks are kept as the raw Graph JSON (steps included) so nothing is lost between versions; a few columns are
duplicated for queries. Tasks created offline carry a ``local-…`` id until the server assigns the real one.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .models import Task, TodoList, local_due_date, parse_graph_datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS lists(
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    wellknown TEXT NOT NULL DEFAULT 'none',
    position INTEGER NOT NULL DEFAULT 0,
    delta_link TEXT
);
CREATE TABLE IF NOT EXISTS tasks(
    id TEXT PRIMARY KEY,
    list_id TEXT NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
    data TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'notStarted',
    due TEXT,
    reminder TEXT,
    reminder_on INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS tasks_list ON tasks(list_id, status);
CREATE TABLE IF NOT EXISTS notified(
    task_id TEXT NOT NULL,
    reminder TEXT NOT NULL,
    PRIMARY KEY(task_id, reminder)
);
CREATE TABLE IF NOT EXISTS on_screen(
    task_id TEXT PRIMARY KEY,
    reminder TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    op TEXT NOT NULL,
    list_id TEXT NOT NULL,
    task_id TEXT,
    step_id TEXT,
    payload TEXT,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
"""

LOCAL_PREFIX = "local-"


def new_local_id() -> str:
    return f"{LOCAL_PREFIX}{uuid.uuid4().hex}"


def is_local(item_id: str | None) -> bool:
    return bool(item_id) and item_id.startswith(LOCAL_PREFIX)


@dataclass
class OutboxEntry:
    seq: int
    op: str
    list_id: str
    task_id: str | None
    step_id: str | None
    payload: dict[str, Any] | None
    attempts: int
    last_error: str | None = None


def _iso(value: dict[str, Any] | None) -> str | None:
    """Always UTC: stored stamps are compared as text (a reminder sent in another time zone notified every 20 s)."""
    parsed = parse_graph_datetime(value)
    return parsed.astimezone(UTC).isoformat() if parsed else None


class Store:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            Path(path).touch(mode=0o600, exist_ok=True)
            os.chmod(path, 0o600)  # the cache holds every task: owner only
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._depth = 0
        self._db.execute("PRAGMA foreign_keys = ON")
        if str(path) != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(SCHEMA)
        self._stamps_to_utc()

    def _stamps_to_utc(self) -> None:
        """Caches written before stamps were kept in UTC: rewrite the ones in another offset, once."""
        with self.transaction() as db:
            rows = db.execute(
                "SELECT id, data FROM tasks WHERE (reminder IS NOT NULL AND reminder NOT LIKE '%+00:00')"
                " OR (due IS NOT NULL AND due NOT LIKE '%+00:00')"
            ).fetchall()
            for row in rows:
                raw = json.loads(row["data"])
                db.execute(
                    "UPDATE tasks SET due = ?, reminder = ? WHERE id = ?",
                    (_iso(raw.get("dueDateTime")), _iso(raw.get("reminderDateTime")), row["id"]),
                )

    def close(self) -> None:
        with self._lock:  # never under a transaction of another thread
            self._db.close()

    def reset(self) -> None:
        """Forget everything (sign-out): tasks, lists, pending changes, notified reminders."""
        with self.transaction() as db:
            for table in ("outbox", "notified", "on_screen", "tasks", "lists"):
                db.execute(f"DELETE FROM {table}")
        with self._lock:
            self._db.execute("VACUUM")  # really drop the old pages from the file

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Re-entrant: nested calls join the outer transaction."""
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self._db
            except BaseException:
                self._depth -= 1
                if outer:
                    self._db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self._db.execute("COMMIT")

    # --- lists ----------------------------------------------------------------------------------------

    def upsert_list(self, todo_list: TodoList, position: int = 0) -> None:
        with self.transaction() as db:
            db.execute(
                """INSERT INTO lists(id, name, wellknown, position) VALUES(?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET name = excluded.name, wellknown = excluded.wellknown,
                   position = excluded.position""",
                (todo_list.id, todo_list.name, todo_list.wellknown_name, position),
            )

    def remove_lists_except(self, keep: set[str]) -> list[str]:
        with self.transaction() as db:
            gone = [row["id"] for row in db.execute("SELECT id FROM lists") if row["id"] not in keep]
            db.executemany("DELETE FROM lists WHERE id = ?", [(item,) for item in gone])
            return gone

    def delete_list(self, list_id: str) -> None:
        with self.transaction() as db:
            db.execute("DELETE FROM outbox WHERE list_id = ?", (list_id,))
            db.execute("DELETE FROM lists WHERE id = ?", (list_id,))

    def lists(self) -> list[TodoList]:
        with self._lock:
            rows = self._db.execute("SELECT id, name, wellknown FROM lists ORDER BY position, name").fetchall()
        return [TodoList(id=row["id"], name=row["name"], wellknown_name=row["wellknown"]) for row in rows]

    def list_name(self, list_id: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT name FROM lists WHERE id = ?", (list_id,)).fetchone()
        return row["name"] if row else None

    def delta_link(self, list_id: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT delta_link FROM lists WHERE id = ?", (list_id,)).fetchone()
        return row["delta_link"] if row else None

    def set_delta_link(self, list_id: str, link: str | None) -> None:
        with self.transaction() as db:
            db.execute("UPDATE lists SET delta_link = ? WHERE id = ?", (link, list_id))

    # --- tasks ----------------------------------------------------------------------------------------

    def put_task(self, list_id: str, raw: dict[str, Any]) -> None:
        with self.transaction() as db:
            db.execute(
                """INSERT INTO tasks(id, list_id, data, status, due, reminder, reminder_on)
                   VALUES(?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET list_id = excluded.list_id, data = excluded.data,
                   status = excluded.status, due = excluded.due, reminder = excluded.reminder,
                   reminder_on = excluded.reminder_on""",
                (
                    raw["id"],
                    list_id,
                    json.dumps(raw, ensure_ascii=False),
                    raw.get("status", "notStarted"),
                    _iso(raw.get("dueDateTime")),
                    _iso(raw.get("reminderDateTime")),
                    int(bool(raw.get("isReminderOn"))),
                ),
            )

    def raw_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def task_list_id(self, task_id: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT list_id FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return row["list_id"] if row else None

    def task(self, task_id: str) -> Task | None:
        raw = self.raw_task(task_id)
        return Task.from_graph(raw) if raw else None

    def delete_task(self, task_id: str) -> None:
        with self.transaction() as db:
            db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    def task_ids(self, list_id: str) -> set[str]:
        with self._lock:
            return {row["id"] for row in self._db.execute("SELECT id FROM tasks WHERE list_id = ?", (list_id,))}

    def tasks(self, list_id: str, *, include_done: bool = False) -> list[Task]:
        query = "SELECT data FROM tasks WHERE list_id = ?" + ("" if include_done else " AND status != 'completed'")
        with self._lock:
            rows = self._db.execute(query, (list_id,)).fetchall()
        tasks = [Task.from_graph(json.loads(row["data"])) for row in rows]
        return sorted(tasks, key=lambda task: (task.done, task.created.isoformat() if task.created else "~"))

    def today(self, now: datetime, zone: ZoneInfo) -> list[tuple[str, Task]]:
        """Computed "Today" view: not completed, and due today or earlier, or with a reminder today."""
        today: date = now.astimezone(zone).date()
        with self._lock:
            rows = self._db.execute(
                """SELECT t.list_id, t.data FROM tasks t
                   WHERE t.status != 'completed' AND (t.due IS NOT NULL OR t.reminder_on = 1)"""
            ).fetchall()
        picked: list[tuple[str, Task]] = []
        for row in rows:
            task = Task.from_graph(json.loads(row["data"]))
            due_day = local_due_date(task.due, zone)
            reminder_day = task.reminder.astimezone(zone).date() if task.reminder_on and task.reminder else None
            if (due_day and due_day <= today) or reminder_day == today:
                picked.append((row["list_id"], task))

        def order(item: tuple[str, Task]) -> tuple:
            task = item[1]
            due_day = local_due_date(task.due, zone) or today
            reminder = task.reminder.astimezone(zone) if task.reminder_on and task.reminder else None
            return (due_day, reminder is None, reminder or now, task.title.lower())

        return sorted(picked, key=order)

    def due_between(self, first: date, last: date, zone: ZoneInfo) -> list[tuple[str, Task]]:
        """Open tasks due from ``first`` to ``last`` (local days, both included), soonest first."""
        picked = []
        for list_id, task in self._open_tasks():
            due = local_due_date(task.due, zone)
            if due is not None and first <= due <= last:
                picked.append((due, task.title.lower(), list_id, task))
        return [(list_id, task) for _due, _title, list_id, task in sorted(picked, key=lambda item: item[:2])]

    def _open_tasks(self, include_done: bool = False) -> list[tuple[str, Task]]:
        query = "SELECT list_id, data FROM tasks" + ("" if include_done else " WHERE status != 'completed'")
        with self._lock:
            rows = self._db.execute(query).fetchall()
        return [(row["list_id"], Task.from_graph(json.loads(row["data"]))) for row in rows]

    def important(self) -> list[tuple[str, Task]]:
        tasks = [item for item in self._open_tasks() if item[1].importance == "high"]
        return sorted(tasks, key=lambda item: item[1].title.lower())

    def planned(self, zone: ZoneInfo) -> list[tuple[str, Task]]:
        """Open tasks with a due date or a reminder, soonest first."""

        def when(task: Task) -> str:
            due = local_due_date(task.due, zone)
            reminder = task.reminder.astimezone(zone) if task.reminder_on and task.reminder else None
            moments = [
                m for m in (due.isoformat() if due else None, reminder.date().isoformat() if reminder else None) if m
            ]
            return min(moments) if moments else ""

        tasks = [item for item in self._open_tasks() if when(item[1])]
        return sorted(tasks, key=lambda item: (when(item[1]), item[1].title.lower()))

    def all_open(self) -> list[tuple[str, Task]]:
        return sorted(self._open_tasks(), key=lambda item: item[1].created.isoformat() if item[1].created else "~")

    def search(self, query: str) -> list[tuple[str, Task]]:
        """Title, note and steps, accents ignored; open tasks first."""
        from .when import _fold

        words = _fold(query).split()
        if not words:
            return []
        found = []
        for list_id, task in self._open_tasks(include_done=True):
            haystack = _fold(" ".join([task.title, task.note, *(step.title for step in task.steps)]))
            if all(word in haystack for word in words):
                found.append((list_id, task))
        return sorted(found, key=lambda item: (item[1].done, item[1].title.lower()))

    def rename_task(self, old_id: str, new_raw: dict[str, Any], list_id: str) -> None:
        """A locally created task got its server id: swap it everywhere, outbox included."""
        with self.transaction() as db:
            db.execute("DELETE FROM tasks WHERE id = ?", (old_id,))
            self.put_task(list_id, new_raw)
            db.execute("UPDATE outbox SET task_id = ? WHERE task_id = ?", (new_raw["id"], old_id))

    # --- reminders --------------------------------------------------------------------------------------

    def due_reminders(self, now: datetime, window_hours: int = 12) -> list[tuple[str, Task]]:
        """Reminders that have fired (within the last ``window_hours``) and were not notified yet."""
        since = (now - timedelta(hours=window_hours)).astimezone(UTC).isoformat()
        until = now.astimezone(UTC).isoformat()
        with self._lock:
            rows = self._db.execute(
                """SELECT t.list_id, t.data FROM tasks t
                   WHERE t.status != 'completed' AND t.reminder_on = 1 AND t.reminder IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM notified n WHERE n.task_id = t.id AND n.reminder = t.reminder)""",
            ).fetchall()
        fired = []
        for row in rows:
            task = Task.from_graph(json.loads(row["data"]))
            stamp = task.reminder.astimezone(UTC).isoformat() if task.reminder else ""
            if since <= stamp <= until:
                fired.append((row["list_id"], task))
        return fired

    def mark_notified(self, task: Task) -> None:
        stamp = _iso({"dateTime": task.reminder.astimezone(UTC).isoformat()[:19], "timeZone": "UTC"})
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO notified(task_id, reminder) VALUES(?, ?)", (task.id, stamp))
            db.execute("INSERT OR REPLACE INTO on_screen(task_id, reminder) VALUES(?, ?)", (task.id, stamp))

    def take_outdated_notifications(self) -> list[str]:
        """Tasks whose notification no longer makes sense: since it rang, the task was completed or deleted, or its
        reminder moved or removed, here or on another device. Kept on disk: notifications outlive the app.
        Each one is returned once."""
        with self.transaction() as db:
            rows = db.execute(
                """SELECT s.task_id FROM on_screen s
                   WHERE NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id = s.task_id AND t.status != 'completed'
                                     AND t.reminder_on = 1 AND t.reminder = s.reminder)"""
            ).fetchall()
            outdated = [row["task_id"] for row in rows]
            db.executemany("DELETE FROM on_screen WHERE task_id = ?", [(task_id,) for task_id in outdated])
        return outdated

    def notifications_on_screen(self) -> list[str]:
        with self._lock:
            return [row["task_id"] for row in self._db.execute("SELECT task_id FROM on_screen")]

    def fired_today(self, now: datetime, zone: ZoneInfo) -> list[Task]:
        """Not completed, reminder already past today: what the tray icon flags."""
        today = now.astimezone(zone).date()
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM tasks WHERE status != 'completed' AND reminder_on = 1 AND reminder IS NOT NULL"
            ).fetchall()
        result = []
        for row in rows:
            task = Task.from_graph(json.loads(row["data"]))
            if task.reminder and task.reminder <= now and task.reminder.astimezone(zone).date() == today:
                result.append(task)
        return result

    # --- outbox ---------------------------------------------------------------------------------------

    def enqueue(
        self,
        op: str,
        list_id: str,
        task_id: str | None = None,
        payload: dict[str, Any] | None = None,
        step_id: str | None = None,
    ) -> int:
        with self.transaction() as db:
            cursor = db.execute(
                "INSERT INTO outbox(op, list_id, task_id, step_id, payload) VALUES(?, ?, ?, ?, ?)",
                (
                    op,
                    list_id,
                    task_id,
                    step_id,
                    json.dumps(payload, ensure_ascii=False) if payload is not None else None,
                ),
            )
            return int(cursor.lastrowid)

    def _entries(self, state: str) -> list[OutboxEntry]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM outbox WHERE state = ? ORDER BY seq", (state,)).fetchall()
        return [
            OutboxEntry(
                seq=row["seq"],
                op=row["op"],
                list_id=row["list_id"],
                task_id=row["task_id"],
                step_id=row["step_id"],
                payload=json.loads(row["payload"]) if row["payload"] else None,
                attempts=row["attempts"],
                last_error=row["last_error"],
            )
            for row in rows
        ]

    def pending(self) -> list[OutboxEntry]:
        return self._entries("pending")

    def failed(self) -> list[OutboxEntry]:
        return self._entries("failed")

    def entry(self, seq: int) -> OutboxEntry | None:
        return next((item for item in self.pending() if item.seq == seq), None)

    def forget_changes(self, task_id: str) -> None:
        """Drop every change of a task, queued or refused (deleted, or abandoned by the user)."""
        with self.transaction() as db:
            db.execute("DELETE FROM outbox WHERE task_id = ?", (task_id,))

    def retry(self, task_id: str) -> None:
        """Queue the refused changes of a task again, with a fresh count of attempts."""
        with self.transaction() as db:
            db.execute(
                "UPDATE outbox SET state = 'pending', attempts = 0, last_error = NULL"
                " WHERE task_id = ? AND state = 'failed'",
                (task_id,),
            )

    def done(self, seq: int) -> None:
        with self.transaction() as db:
            db.execute("DELETE FROM outbox WHERE seq = ?", (seq,))

    def attempt_failed(self, seq: int, error: str, *, give_up: bool) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE outbox SET attempts = attempts + 1, last_error = ?, state = ? WHERE seq = ?",
                (error, "failed" if give_up else "pending", seq),
            )

    def rename_step(self, old_id: str, new_id: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE outbox SET step_id = ? WHERE step_id = ?", (new_id, old_id))

    def _task_ids(self, states: tuple[str, ...]) -> set[str]:
        marks = ", ".join("?" * len(states))
        with self._lock:
            rows = self._db.execute(
                f"SELECT DISTINCT task_id FROM outbox WHERE state IN ({marks}) AND task_id IS NOT NULL", states
            )
            return {row["task_id"] for row in rows}

    def protected_task_ids(self) -> set[str]:
        """Tasks whose local copy must not be overwritten by the server's: changes queued or refused."""
        return self._task_ids(("pending", "failed"))

    def failed_task_ids(self) -> set[str]:
        return self._task_ids(("failed",))
