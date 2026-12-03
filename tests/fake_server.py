# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""In-memory stand-in for the To Do part of Graph, behaving as observed on a real account (02/12/2026):
delta items carry their steps, a step change bumps its task, a stale delta token answers 400."""

from __future__ import annotations

import itertools
from typing import Any


from ticked.graph import GraphError
from ticked.ports import DeltaPage, ProviderOffline
from ticked.models import TodoList


class FakeTodoServer:
    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self.version = 0
        self.lists_: dict[str, str] = {}
        self.tasks_: dict[str, dict[str, dict[str, Any]]] = {}
        self.changed_at: dict[str, int] = {}
        self.removed_at: dict[str, tuple[str, int]] = {}
        self.offline = False
        self.fail_next: list[GraphError] = []
        self.calls: list[str] = []

    # helpers for tests
    def _id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    def _touch(self, list_id: str, task_id: str) -> None:
        self.version += 1
        self.changed_at[task_id] = self.version

    def add_list(self, name: str) -> str:
        list_id = self._id("L")
        self.lists_[list_id] = name
        self.tasks_[list_id] = {}
        return list_id

    def seed_task(self, list_id: str, **fields: Any) -> str:
        task_id = self._id("T")
        task = {"id": task_id, "status": "notStarted", "importance": "normal", "checklistItems": [], **fields}
        self.tasks_[list_id][task_id] = task
        self._touch(list_id, task_id)
        return task_id

    def remote_delete(self, list_id: str, task_id: str) -> None:
        del self.tasks_[list_id][task_id]
        self.version += 1
        self.removed_at[task_id] = (list_id, self.version)

    def _guard(self, name: str) -> None:
        self.calls.append(name)
        if self.offline:
            raise ProviderOffline("offline")
        if self.fail_next:
            raise self.fail_next.pop(0)

    def _task(self, list_id: str, task_id: str) -> dict[str, Any]:
        try:
            return self.tasks_[list_id][task_id]
        except KeyError:
            raise GraphError(404, "ResourceNotFound", task_id) from None

    # GraphClient surface used by SyncEngine
    def lists(self) -> list[TodoList]:
        self._guard("lists")
        return [TodoList(id=key, name=name) for key, name in self.lists_.items()]

    def create_list(self, name: str) -> TodoList:
        self._guard("create_list")
        return TodoList(id=self.add_list(name), name=name)

    def rename_list(self, list_id: str, name: str) -> TodoList:
        self._guard("rename_list")
        if list_id not in self.lists_:
            raise GraphError(404, "ResourceNotFound", list_id)
        self.lists_[list_id] = name
        return TodoList(id=list_id, name=name)

    def delete_list(self, list_id: str) -> None:
        self._guard("delete_list")
        if list_id not in self.lists_:
            raise GraphError(404, "ResourceNotFound", list_id)
        del self.lists_[list_id]
        self.tasks_.pop(list_id, None)

    def create_task_raw(self, list_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._guard("create_task")
        steps = [{"id": self._id("S"), "isChecked": False, **step} for step in payload.get("checklistItems", [])]
        task_id = self.seed_task(list_id, **{**payload, "checklistItems": steps})
        return dict(self.tasks_[list_id][task_id])

    def update_task_raw(self, list_id: str, task_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        self._guard("update_task")
        task = self._task(list_id, task_id)
        task.update(patch)
        self._touch(list_id, task_id)
        return dict(task)

    def delete_task(self, list_id: str, task_id: str) -> None:
        self._guard("delete_task")
        self._task(list_id, task_id)
        self.remote_delete(list_id, task_id)

    def add_step(self, list_id: str, task_id: str, title: str) -> dict[str, Any]:
        self._guard("add_step")
        step = {"id": self._id("S"), "displayName": title, "isChecked": False}
        self._task(list_id, task_id)["checklistItems"].append(step)
        self._touch(list_id, task_id)
        return step

    def update_step(self, list_id: str, task_id: str, step_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        self._guard("update_step")
        for step in self._task(list_id, task_id)["checklistItems"]:
            if step["id"] == step_id:
                step.update(patch)
                self._touch(list_id, task_id)
                return step
        raise GraphError(404, "ResourceNotFound", step_id)

    def delete_step(self, list_id: str, task_id: str, step_id: str) -> None:
        self._guard("delete_step")
        task = self._task(list_id, task_id)
        task["checklistItems"] = [step for step in task["checklistItems"] if step["id"] != step_id]
        self._touch(list_id, task_id)

    def delta_tasks(self, list_id: str, delta_link: str | None = None) -> DeltaPage:
        self._guard("delta")
        if delta_link is not None and not delta_link.startswith(f"{list_id}@"):
            raise GraphError(400, "BadRequest", "invalid delta token")
        since = int(delta_link.split("@")[1]) if delta_link else -1
        page = DeltaPage(delta_link=f"{list_id}@{self.version}")
        for task_id, task in self.tasks_.get(list_id, {}).items():
            if self.changed_at.get(task_id, 0) > since:
                page.changed.append(dict(task, checklistItems=[dict(s) for s in task["checklistItems"]]))
        if since >= 0:
            page.removed = [tid for tid, (lid, ver) in self.removed_at.items() if lid == list_id and ver > since]
        return page
