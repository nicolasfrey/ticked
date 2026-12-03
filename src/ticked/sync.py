# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Local-first edits and two-way synchronisation with Microsoft To Do.

Every edit is applied to the local cache at once and queued in the outbox; ``sync()`` pushes the outbox in order,
then pulls changes list by list with Graph delta queries. While a task still has queued or refused changes, the
server copy does not overwrite the local one.

A change the server refuses (after ``MAX_ATTEMPTS``) is kept as "failed", never dropped: the later changes of the
same task wait behind it, in order, until the user retries or abandons them. 401 (sign-in) and 429/5xx (server
busy) are not refusals: the whole push waits for the next sync.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .models import TodoList
from .ports import ProviderError, ProviderOffline, TaskRepository, TodoProvider
from .store import OutboxEntry, is_local, new_local_id

MAX_ATTEMPTS = 3
RETRY_LATER = {401, 429, 500, 502, 503, 504}


def _now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass
class SyncReport:
    pushed: int = 0
    failed: int = 0
    lists: int = 0
    changed: int = 0
    removed: int = 0
    full_resyncs: int = 0
    offline: bool = False
    errors: list[str] = field(default_factory=list)
    problem: str | None = None  # why this sync did not finish (server busy, signed out of Graph, a list refused…)


class SyncEngine:
    def __init__(self, store: TaskRepository, client: TodoProvider, now: Callable[[], datetime] = _now_utc) -> None:
        self.store = store
        self.client = client
        self._now = now
        self.renamed: dict[str, str] = {}  # local id -> server id, so open views can follow a task

    # --- local edits ----------------------------------------------------------------------------------

    def add_task(self, list_id: str, payload: dict[str, Any]) -> str:
        """Create a task locally and queue it. Returns its temporary local id."""
        task_id = new_local_id()
        raw: dict[str, Any] = {
            "status": "notStarted",
            "importance": "normal",
            **payload,
            "id": task_id,
            "createdDateTime": self._now().strftime("%Y-%m-%dT%H:%M:%S.0000000Z"),
        }
        raw["checklistItems"] = [
            {"id": new_local_id(), "isChecked": False, **step} for step in payload.get("checklistItems", [])
        ]
        with self.store.transaction():
            self.store.put_task(list_id, raw)
            self.store.enqueue("create_task", list_id, task_id, payload)
        return task_id

    def update_task(self, task_id: str, patch: dict[str, Any]) -> None:
        with self.store.transaction():  # resolve, read and write under one lock: a sync may rename the task
            task_id, list_id = self._locate(task_id)
            raw = self.store.raw_task(task_id) or {"id": task_id}
            raw.update(patch)
            self.store.put_task(list_id, raw)
            self.store.enqueue("update_task", list_id, task_id, patch)

    def complete_task(self, task_id: str, done: bool = True) -> None:
        self.update_task(task_id, {"status": "completed" if done else "notStarted"})

    def delete_task(self, task_id: str) -> None:
        with self.store.transaction():
            task_id, list_id = self._locate(task_id)
            self.store.delete_task(task_id)
            self.store.forget_changes(task_id)  # earlier edits no longer matter, refused ones would block the delete
            if not is_local(task_id):  # a task that never reached the server has nothing to delete there
                self.store.enqueue("delete_task", list_id, task_id)

    def add_step(self, task_id: str, title: str) -> str:
        step_id = new_local_id()
        with self.store.transaction():
            task_id, list_id = self._locate(task_id)
            raw = self.store.raw_task(task_id) or {"id": task_id}
            raw.setdefault("checklistItems", []).append({"id": step_id, "displayName": title, "isChecked": False})
            self.store.put_task(list_id, raw)
            self.store.enqueue("add_step", list_id, task_id, {"displayName": title}, step_id=step_id)
        return step_id

    def check_step(self, task_id: str, step_id: str, checked: bool = True) -> None:
        self._edit_step(task_id, step_id, {"isChecked": checked})

    def rename_step(self, task_id: str, step_id: str, title: str) -> None:
        self._edit_step(task_id, step_id, {"displayName": title})

    def _current(self, item_id: str) -> str:
        """The UI may still hold a temporary id that a sync has since replaced (bug seen 02/12/2026)."""
        return self.renamed.get(item_id, item_id)

    def delete_step(self, task_id: str, step_id: str) -> None:
        with self.store.transaction():
            task_id, list_id = self._locate(task_id)
            step_id = self._current(step_id)
            raw = self.store.raw_task(task_id) or {"id": task_id}
            raw["checklistItems"] = [item for item in raw.get("checklistItems", []) if item["id"] != step_id]
            self.store.put_task(list_id, raw)
            self.store.enqueue("delete_step", list_id, task_id, step_id=step_id)

    def _edit_step(self, task_id: str, step_id: str, patch: dict[str, Any]) -> None:
        with self.store.transaction():
            task_id, list_id = self._locate(task_id)
            step_id = self._current(step_id)
            raw = self.store.raw_task(task_id) or {"id": task_id}
            for item in raw.get("checklistItems", []):
                if item["id"] == step_id:
                    item.update(patch)
            self.store.put_task(list_id, raw)
            self.store.enqueue("update_step", list_id, task_id, patch, step_id=step_id)

    def _locate(self, task_id: str) -> tuple[str, str]:
        """Current id and list of a task. Call inside a transaction so a rename cannot slip in between."""
        task_id = self._current(task_id)
        list_id = self.store.task_list_id(task_id)
        if list_id is None:
            raise KeyError(f"unknown task {task_id}")
        return task_id, list_id

    # --- lists (online only in v1: they are rare and need the server id at once) ---------------------------

    def create_list(self, name: str) -> TodoList:
        todo_list = self.client.create_list(name)
        self.store.upsert_list(todo_list, position=len(self.store.lists()))
        return todo_list

    def rename_list(self, list_id: str, name: str) -> None:
        todo_list = self.client.rename_list(list_id, name)
        positions = [item.id for item in self.store.lists()]
        self.store.upsert_list(todo_list, positions.index(list_id) if list_id in positions else 0)

    def delete_list(self, list_id: str) -> None:
        try:
            self.client.delete_list(list_id)
        except ProviderError as exc:
            if exc.status != 404:
                raise
        self.store.delete_list(list_id)

    # --- synchronisation ------------------------------------------------------------------------------

    def sync(self) -> SyncReport:
        report = SyncReport()
        try:
            if self.push(report):
                self.pull(report)
        except ProviderOffline as exc:
            report.offline = True
            report.errors.append(f"network: {exc}")
        except ProviderError as exc:  # the lists themselves could not be read
            report.problem = str(exc)
            report.errors.append(str(exc))
        return report

    def push(self, report: SyncReport) -> bool:
        """Send the outbox in order. Returns False when the rest must wait (offline, signed out, throttled)."""
        blocked = self.store.failed_task_ids()  # their later changes wait behind the refused one
        for seq in [entry.seq for entry in self.store.pending()]:
            entry = self.store.entry(seq)  # re-read: earlier entries may have renamed ids
            if entry is None or entry.task_id in blocked:
                continue
            try:
                self._apply(entry)
            except ProviderError as exc:
                if exc.status == 404 and entry.op != "create_task":
                    self.store.done(entry.seq)  # the target is gone on the server: nothing left to do
                    continue
                if exc.status in RETRY_LATER:
                    report.errors.append(str(exc))
                    report.problem = str(exc)
                    return False
                give_up = entry.attempts + 1 >= MAX_ATTEMPTS
                self.store.attempt_failed(entry.seq, str(exc), give_up=give_up)
                if entry.task_id:
                    blocked.add(entry.task_id)  # keep this task's changes in order
                report.failed += 1
                report.errors.append(f"{entry.op}: {exc}")
                continue
            self.store.done(entry.seq)
            report.pushed += 1
        return True

    # --- refused changes ------------------------------------------------------------------------------

    def retry_refused(self, task_id: str) -> None:
        self.store.retry(self._current(task_id))

    def abandon_refused(self, task_id: str) -> None:
        """Give up the task's unsent changes: it goes back to the server's version (or away, if never created)."""
        task_id = self._current(task_id)
        list_id = self.store.task_list_id(task_id)
        with self.store.transaction():
            self.store.forget_changes(task_id)
            if is_local(task_id):
                self.store.delete_task(task_id)
            elif list_id is not None:
                self.store.set_delta_link(list_id, None)  # the next pull brings the server copy back

    def _apply(self, entry: OutboxEntry) -> None:
        if entry.op == "create_task":
            server = self.client.create_task_raw(entry.list_id, entry.payload or {})
            self._adopt_created(entry, server)
        elif entry.op == "update_task":
            server = self.client.update_task_raw(entry.list_id, entry.task_id, entry.payload or {})
            if self._last_pending_for(entry.task_id, entry.seq):
                self.store.put_task(entry.list_id, server)
        elif entry.op == "delete_task":
            self.client.delete_task(entry.list_id, entry.task_id)
        elif entry.op == "add_step":
            server = self.client.add_step(entry.list_id, entry.task_id, (entry.payload or {})["displayName"])
            self._adopt_step(entry, server["id"])
        elif entry.op == "update_step":
            self.client.update_step(entry.list_id, entry.task_id, entry.step_id, entry.payload or {})
        elif entry.op == "delete_step":
            self.client.delete_step(entry.list_id, entry.task_id, entry.step_id)
        else:
            raise ProviderError(0, "unknownOp", entry.op)

    def _last_pending_for(self, task_id: str | None, seq: int) -> bool:
        return not any(item.task_id == task_id and item.seq != seq for item in self.store.pending())

    def _adopt_created(self, entry: OutboxEntry, server: dict[str, Any]) -> None:
        """Swap the local ids (task and steps, matched by position) for the server ones."""
        local = self.store.raw_task(entry.task_id)
        if local is None:  # deleted here while its creation was on its way: delete it there too
            self.store.enqueue("delete_task", entry.list_id, server["id"])
            self.renamed[entry.task_id] = server["id"]
            return
        local_steps = local.get("checklistItems", [])
        server_steps = server.get("checklistItems", [])
        with self.store.transaction():
            for old, new in zip(local_steps, server_steps, strict=False):  # the server may drop empty steps
                self.store.rename_step(old["id"], new["id"])
                self.renamed[old["id"]] = new["id"]
                old["id"] = new["id"]
            # later local edits still queued: keep the local view (with the server ids), else the server's
            later_edits = not self._last_pending_for(entry.task_id, entry.seq)
            kept = {**local, "id": server["id"]} if later_edits else server
            self.store.rename_task(entry.task_id, kept, entry.list_id)
            self.renamed[entry.task_id] = server["id"]  # inside the lock: the UI never sees a half-renamed task

    def _adopt_step(self, entry: OutboxEntry, server_step_id: str) -> None:
        raw = self.store.raw_task(entry.task_id) or {}
        for item in raw.get("checklistItems", []):
            if item["id"] == entry.step_id:
                item["id"] = server_step_id
        with self.store.transaction():
            self.store.put_task(entry.list_id, raw)
            self.store.rename_step(entry.step_id, server_step_id)
            self.renamed[entry.step_id] = server_step_id

    def pull(self, report: SyncReport) -> None:
        remote_lists = self.client.lists()
        with self.store.transaction():
            for position, todo_list in enumerate(remote_lists):
                self.store.upsert_list(todo_list, position)
            self.store.remove_lists_except({todo_list.id for todo_list in remote_lists})
        report.lists = len(remote_lists)
        for todo_list in remote_lists:
            try:
                self._pull_list(todo_list.id, report)
            except ProviderError as exc:  # one list refused: the others still come down
                report.problem = f"{todo_list.name}: {exc}"
                report.errors.append(report.problem)

    def _pull_list(self, list_id: str, report: SyncReport) -> None:
        link = self.store.delta_link(list_id)
        full = link is None
        try:
            page = self.client.delta_tasks(list_id, link)
        except ProviderError as exc:
            if link is None or exc.status not in (400, 410):
                raise
            page = self.client.delta_tasks(list_id, None)  # stale delta token: start over
            full = True
            report.full_resyncs += 1
        protected = self.store.protected_task_ids()
        with self.store.transaction():
            if full:
                seen = {item["id"] for item in page.changed}
                for task_id in self.store.task_ids(list_id) - seen - protected:
                    if not is_local(task_id):
                        self.store.delete_task(task_id)
                        report.removed += 1
            for raw in page.changed:
                if raw["id"] not in protected:
                    self.store.put_task(list_id, raw)
                    report.changed += 1
            for task_id in page.removed:
                if task_id not in protected:
                    self.store.delete_task(task_id)
                    report.removed += 1
            self.store.set_delta_link(list_id, page.delta_link)
