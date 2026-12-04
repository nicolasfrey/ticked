# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from fake_server import FakeTodoServer

from ticked.store import Store
from ticked.sync import SyncEngine
from ticked.tasks import IMPORTANT, PLANNED, TODAY, NotSyncedYet, TaskService
from ticked.when import QuickAdd

PARIS = ZoneInfo("Europe/Paris")
TODAY_DATE = date(2026, 12, 3)


class FakeFiles:
    def __init__(self):
        self.files = {}

    def attachments(self, list_id, task_id):
        return list(self.files.get(task_id, {}).values())

    def download_attachment(self, list_id, task_id, attachment_id):
        return b"content"

    def add_attachment(self, list_id, task_id, name, content, content_type="application/octet-stream"):
        item = {"id": f"A{len(self.files.get(task_id, {})) + 1}", "name": name, "size": len(content)}
        self.files.setdefault(task_id, {})[item["id"]] = item
        return item

    def delete_attachment(self, list_id, task_id, attachment_id):
        self.files[task_id].pop(attachment_id)


@pytest.fixture
def svc(tmp_path):
    server = FakeTodoServer()
    list_id = server.add_list("Tasks")
    server.lists_[list_id] = "Tasks"
    store = Store(":memory:")
    engine = SyncEngine(store, server, now=lambda: datetime(2026, 12, 3, 9, tzinfo=UTC))
    engine.sync()
    service = TaskService(engine, store, FakeFiles(), tmp_path / "files", PARIS)
    return service, server, engine, list_id


def test_quick_add_from_views(svc):
    service, server, engine, list_id = svc
    placed = service.quick_add(QuickAdd(title="a"), TODAY, TODAY_DATE)
    assert placed.list_id == list_id
    assert service.task(placed.task_id).due is not None  # typed in Today: due today
    starred = service.quick_add(QuickAdd(title="b"), IMPORTANT, TODAY_DATE)
    assert service.task(starred.task_id).importance == "high"
    in_list = service.quick_add(QuickAdd(title="c"), list_id, TODAY_DATE)
    assert service.task(in_list.task_id).due is None
    planned_with_reminder = service.quick_add(
        QuickAdd(title="d", reminder=datetime(2026, 12, 4, 9, tzinfo=PARIS)), PLANNED, TODAY_DATE
    )
    assert service.task(planned_with_reminder.task_id).due is None


def test_repeat_needs_a_due_date(svc):
    service, server, engine, list_id = svc
    task_id = service.quick_add(QuickAdd(title="x"), list_id, TODAY_DATE).task_id
    service.set_repeat(task_id, "weekly", TODAY_DATE)
    task = service.task(task_id)
    assert task.recurrence and task.due is not None  # today became the due date
    service.set_due(task_id, None)
    assert service.task(task_id).recurrence is None  # no due date, no repeat


def test_custom_repeat_and_none(svc):
    service, server, engine, list_id = svc
    task_id = service.quick_add(QuickAdd(title="x"), list_id, TODAY_DATE).task_id
    service.set_custom_repeat(task_id, 2, "week", [0, 4], TODAY_DATE)
    assert service.task(task_id).recurrence["pattern"]["interval"] == 2
    service.set_repeat(task_id, "none", TODAY_DATE)
    assert service.task(task_id).recurrence is None


def test_note_whitespace_is_empty(svc):
    service, server, engine, list_id = svc
    task_id = service.quick_add(QuickAdd(title="x"), list_id, TODAY_DATE).task_id
    assert service.set_note(task_id, "\r\n") is False  # nothing to save
    assert service.set_note(task_id, "hello") is True
    assert service.set_note(task_id, "hello") is False


def test_steps_rename_promote(svc):
    service, server, engine, list_id = svc
    task_id = service.quick_add(QuickAdd(title="x"), list_id, TODAY_DATE).task_id
    step_id = service.add_step(task_id, " step ")
    assert service.rename_step(task_id, step_id, "step") is False  # unchanged after trim
    assert service.rename_step(task_id, step_id, "renamed") is True
    new_id = service.promote_step(task_id, step_id, "renamed")
    assert service.task(task_id).steps == [] and service.task(new_id).title == "renamed"


def test_files_need_a_synced_task_and_land_safely(svc, tmp_path):
    service, server, engine, list_id = svc
    task_id = service.quick_add(QuickAdd(title="x"), list_id, TODAY_DATE).task_id
    source = tmp_path / "doc.txt"
    source.write_text("hi")
    with pytest.raises(NotSyncedYet):
        service.add_file(task_id, source)
    engine.sync()
    added = service.add_file(task_id, source)
    assert service.has_files(task_id)
    local = service.download_file(task_id, {"id": added["id"], "name": "../../evil.desktop"})
    assert local.is_relative_to(tmp_path / "files") and local.name == "evil.desktop"
    service.delete_file(task_id, added["id"], remaining=0)
    assert not service.has_files(task_id)


def test_forget_everything(svc):
    service, server, engine, list_id = svc
    service.quick_add(QuickAdd(title="x"), list_id, TODAY_DATE)
    service.forget_everything()
    assert service.lists() == [] and service.pending_count() == 0


def test_refused_changes_grouped_by_task(svc):
    from ticked.graph import GraphError

    service, server, engine, list_id = svc
    task_id = service.quick_add(QuickAdd(title="x"), list_id, TODAY_DATE).task_id
    for _ in range(3):
        server.fail_next.append(GraphError(400, "invalidRequest", "nope"))
        engine.sync()
    service.add_step(task_id, "step")
    refused = service.refused()
    assert [(item.title, item.changes) for item in refused] == [("x", 1)] and "nope" in refused[0].error
    service.retry_refused(task_id)
    engine.sync()
    assert service.refused() == [] and service.pending_count() == 0


def test_rolling_due_windows_never_overlap(svc):
    from datetime import timedelta

    from ticked.tasks import NEXT_7, NEXT_30

    service, server, engine, list_id = svc
    now = datetime(2026, 12, 3, 10, tzinfo=PARIS)
    for title, offset in (("today", 0), ("tomorrow", 1), ("in 7", 7), ("in 8", 8), ("in 30", 30), ("in 31", 31)):
        service.quick_add(QuickAdd(title=title, due=TODAY_DATE + timedelta(days=offset)), list_id, TODAY_DATE)
    assert [task.title for _l, task in service.view(NEXT_7, now)] == ["tomorrow", "in 7"]
    assert [task.title for _l, task in service.view(NEXT_30, now)] == ["in 8", "in 30"]
    typed = service.quick_add(QuickAdd(title="typed here"), NEXT_7, TODAY_DATE)
    assert typed.task_id in [task.id for _l, task in service.view(NEXT_7, now)]


def test_large_file_refused_before_reading(svc, tmp_path):
    from ticked.tasks import MAX_FILE_BYTES, FileTooLarge

    service, server, engine, list_id = svc
    task_id = service.quick_add(QuickAdd(title="x"), list_id, TODAY_DATE).task_id
    engine.sync()
    big = tmp_path / "big.bin"
    with big.open("wb") as handle:
        handle.truncate(MAX_FILE_BYTES + 1)
    with pytest.raises(FileTooLarge):
        service.add_file(task_id, big)
