# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fake_server import FakeTodoServer

from ticked.graph import GraphError
from ticked.models import format_graph_datetime
from ticked.store import Store, is_local
from ticked.sync import SyncEngine

PARIS = ZoneInfo("Europe/Paris")
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=PARIS)


@pytest.fixture
def env():
    server = FakeTodoServer()
    list_id = server.add_list("Tasks")
    store = Store(":memory:")
    engine = SyncEngine(store, server, now=lambda: NOW.astimezone(UTC))
    return server, store, engine, list_id


def test_first_pull_fills_cache(env):
    server, store, engine, list_id = env
    server.seed_task(list_id, title="a", checklistItems=[{"id": "S0", "displayName": "s", "isChecked": True}])
    server.seed_task(list_id, title="b", status="completed")
    report = engine.sync()
    assert report.lists == 1 and report.changed == 2 and not report.offline
    assert [task.title for task in store.tasks(list_id)] == ["a"]
    assert store.tasks(list_id)[0].steps[0].checked
    assert len(store.tasks(list_id, include_done=True)) == 2
    assert store.delta_link(list_id)


def test_offline_create_then_sync_swaps_ids(env):
    server, store, engine, list_id = env
    engine.sync()
    server.offline = True
    local_id = engine.add_task(list_id, {"title": "buy bread", "checklistItems": [{"displayName": "baguette"}]})
    step_id = store.task(local_id).steps[0].id
    engine.check_step(local_id, step_id)
    engine.update_task(local_id, {"importance": "high"})
    report = engine.sync()
    assert report.offline and len(store.pending()) == 3
    assert store.task(local_id).title == "buy bread"  # still usable offline

    server.offline = False
    report = engine.sync()
    assert report.pushed == 3 and not store.pending()
    remote = next(iter(server.tasks_[list_id].values()))
    assert remote["importance"] == "high" and remote["checklistItems"][0]["isChecked"] is True
    cached = store.tasks(list_id)
    assert len(cached) == 1 and not is_local(cached[0].id) and cached[0].id == remote["id"]
    assert cached[0].steps[0].id == remote["checklistItems"][0]["id"] and cached[0].steps[0].checked


def test_step_added_offline_gets_server_id(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="t")
    engine.sync()
    server.offline = True
    step_id = engine.add_step(task_id, "new step")
    engine.rename_step(task_id, step_id, "renamed")
    server.offline = False
    engine.sync()
    remote_steps = server.tasks_[list_id][task_id]["checklistItems"]
    assert [step["displayName"] for step in remote_steps] == ["renamed"]
    assert store.task(task_id).steps[0].id == remote_steps[0]["id"]


def test_deleting_unsynced_task_sends_nothing(env):
    server, store, engine, list_id = env
    engine.sync()
    server.offline = True
    local_id = engine.add_task(list_id, {"title": "oops"})
    engine.complete_task(local_id)
    engine.delete_task(local_id)
    server.offline = False
    server.calls.clear()
    engine.sync()
    assert "create_task" not in server.calls and not server.tasks_[list_id] and not store.pending()


def test_remote_changes_and_deletions_are_pulled(env):
    server, store, engine, list_id = env
    keep = server.seed_task(list_id, title="keep")
    gone = server.seed_task(list_id, title="gone")
    engine.sync()
    server.update_task_raw(list_id, keep, {"title": "kept and renamed"})
    server.remote_delete(list_id, gone)
    report = engine.sync()
    assert report.changed == 1 and report.removed == 1
    assert [task.title for task in store.tasks(list_id)] == ["kept and renamed"]


def test_pending_local_edit_is_not_overwritten(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="v1")
    engine.sync()
    engine.update_task(task_id, {"title": "local"})
    server.update_task_raw(list_id, task_id, {"title": "remote"})
    server.fail_next.append(GraphError(503, "ServiceUnavailable", "busy"))
    report = engine.sync()  # push stops on 503, pull is skipped
    assert store.task(task_id).title == "local" and len(store.pending()) == 1 and report.errors
    engine.sync()
    assert server.tasks_[list_id][task_id]["title"] == "local"  # last writer wins: the local edit
    assert store.task(task_id).title == "local"


def test_stale_delta_link_triggers_full_resync(env):
    server, store, engine, list_id = env
    vanished = server.seed_task(list_id, title="vanished")
    engine.sync()
    store.set_delta_link(list_id, "garbage")
    del server.tasks_[list_id][vanished]  # removal the delta cannot report any more
    server.seed_task(list_id, title="fresh")
    report = engine.sync()
    assert report.full_resyncs == 1
    assert [task.title for task in store.tasks(list_id)] == ["fresh"]


def test_update_on_missing_task_is_dropped(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="t")
    engine.sync()
    engine.update_task(task_id, {"title": "edited"})
    del server.tasks_[list_id][task_id]
    report = engine.sync()
    assert report.failed == 0 and not store.pending()


def test_rejected_change_fails_after_three_attempts(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="t")
    engine.sync()
    engine.update_task(task_id, {"title": "bad"})
    for _ in range(3):
        server.fail_next.append(GraphError(400, "invalidRequest", "nope"))
        engine.sync()
    assert not store.pending()
    failed = store.failed()
    assert len(failed) == 1 and failed[0].attempts == 3 and "nope" in failed[0].last_error


def test_list_removed_remotely_takes_its_tasks(env):
    server, store, engine, list_id = env
    other = server.add_list("Other")
    server.seed_task(other, title="x")
    engine.sync()
    del server.lists_[other]
    engine.sync()
    assert [item.name for item in store.lists()] == ["Tasks"]
    assert store.tasks(other, include_done=True) == []


def test_today_view(env):
    server, store, engine, list_id = env

    def due(day):
        return format_graph_datetime(datetime(day.year, day.month, day.day, tzinfo=PARIS))

    today = NOW.date()
    server.seed_task(list_id, title="overdue", dueDateTime=due(today - timedelta(days=2)))
    server.seed_task(list_id, title="due today", dueDateTime=due(today))
    server.seed_task(list_id, title="tomorrow", dueDateTime=due(today + timedelta(days=1)))
    server.seed_task(list_id, title="done today", dueDateTime=due(today), status="completed")
    server.seed_task(
        list_id,
        title="reminder today",
        isReminderOn=True,
        reminderDateTime=format_graph_datetime(NOW.replace(hour=17)),
    )
    server.seed_task(
        list_id,
        title="reminder off",
        isReminderOn=False,
        reminderDateTime=format_graph_datetime(NOW.replace(hour=17)),
    )
    engine.sync()
    titles = [task.title for _, task in store.today(NOW, PARIS)]
    assert titles == ["overdue", "reminder today", "due today"]


def test_list_create_rename_delete(env):
    server, store, engine, list_id = env
    engine.sync()
    created = engine.create_list("Courses")
    assert [item.name for item in store.lists()] == ["Tasks", "Courses"]
    engine.rename_list(created.id, "Courses maison")
    assert server.lists_[created.id] == "Courses maison" and store.list_name(created.id) == "Courses maison"
    server.offline = True
    engine.add_task(created.id, {"title": "lait"})
    server.offline = False
    engine.delete_list(created.id)
    assert created.id not in server.lists_ and store.list_name(created.id) is None
    assert not store.pending()  # queued changes for the deleted list are dropped


def test_due_reminders_once_and_renamed_ids(env):
    server, store, engine, list_id = env
    fired = format_graph_datetime(NOW - timedelta(minutes=5))
    future = format_graph_datetime(NOW + timedelta(hours=1))
    old = format_graph_datetime(NOW - timedelta(days=2))
    server.seed_task(list_id, title="ring", isReminderOn=True, reminderDateTime=fired)
    server.seed_task(list_id, title="later", isReminderOn=True, reminderDateTime=future)
    server.seed_task(list_id, title="too old", isReminderOn=True, reminderDateTime=old)
    server.seed_task(list_id, title="done", isReminderOn=True, reminderDateTime=fired, status="completed")
    engine.sync()
    due = store.due_reminders(NOW)
    assert [task.title for _, task in due] == ["ring"]
    store.mark_notified(due[0][1])
    assert store.due_reminders(NOW) == []
    assert [task.title for task in store.fired_today(NOW, PARIS)] == ["ring"]
    local_id = engine.add_task(list_id, {"title": "new"})
    engine.sync()
    assert local_id in engine.renamed and store.task(engine.renamed[local_id]).title == "new"


def test_snoozed_reminder_rings_again(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(
        list_id, title="ring", isReminderOn=True, reminderDateTime=format_graph_datetime(NOW - timedelta(minutes=1))
    )
    engine.sync()
    store.mark_notified(store.due_reminders(NOW)[0][1])
    engine.update_task(task_id, {"reminderDateTime": format_graph_datetime(NOW + timedelta(minutes=10))})
    assert store.due_reminders(NOW + timedelta(minutes=11))[0][1].title == "ring"


def test_notification_is_outdated_once_handled_on_another_device(env):
    server, store, engine, list_id = env
    fired = format_graph_datetime(NOW - timedelta(minutes=5))
    ids = {
        name: server.seed_task(list_id, title=name, isReminderOn=True, reminderDateTime=fired)
        for name in ("untouched", "renamed", "done", "deleted", "moved", "removed")
    }
    engine.sync()
    for _list_id, task in store.due_reminders(NOW):
        store.mark_notified(task)
    assert store.take_outdated_notifications() == []

    # what the phone does, seen at the next sync
    server.update_task_raw(list_id, ids["renamed"], {"title": "other title"})
    server.update_task_raw(list_id, ids["done"], {"status": "completed"})
    server.remote_delete(list_id, ids["deleted"])
    later = format_graph_datetime(NOW + timedelta(hours=1))
    server.update_task_raw(list_id, ids["moved"], {"reminderDateTime": later})
    server.update_task_raw(list_id, ids["removed"], {"isReminderOn": False, "reminderDateTime": None})
    assert store.take_outdated_notifications() == []
    engine.sync()
    assert set(store.take_outdated_notifications()) == {ids[name] for name in ("done", "deleted", "moved", "removed")}
    assert store.take_outdated_notifications() == []  # once each
    assert set(store.notifications_on_screen()) == {ids["untouched"], ids["renamed"]}

    # the moved reminder still rings at its new time, and can be withdrawn again
    _list_id, again = store.due_reminders(NOW + timedelta(minutes=61))[0]
    assert again.id == ids["moved"]
    store.mark_notified(again)
    assert store.take_outdated_notifications() == []
    engine.update_task(ids["moved"], {"status": "completed"})
    assert store.take_outdated_notifications() == [ids["moved"]]


def test_outdated_notification_is_found_after_a_restart(tmp_path):
    server = FakeTodoServer()
    list_id = server.add_list("Tasks")
    fired = format_graph_datetime(NOW - timedelta(minutes=5))
    task_id = server.seed_task(list_id, title="ring", isReminderOn=True, reminderDateTime=fired)
    store = Store(tmp_path / "ticked.db")
    SyncEngine(store, server).sync()
    store.mark_notified(store.due_reminders(NOW)[0][1])
    store.close()
    server.update_task_raw(list_id, task_id, {"status": "completed"})
    reopened = Store(tmp_path / "ticked.db")
    SyncEngine(reopened, server).sync()
    assert reopened.take_outdated_notifications() == [task_id]


def test_smart_views_and_search(env):
    server, store, engine, list_id = env
    server.seed_task(list_id, title="Acheter du café", importance="high")
    server.seed_task(
        list_id,
        title="Réunion",
        dueDateTime={"dateTime": "2026-12-10T00:00:00.0000000", "timeZone": "UTC"},
        body={"content": "salle Écureuil", "contentType": "text"},
    )
    server.seed_task(
        list_id,
        title="Rappel",
        isReminderOn=True,
        reminderDateTime={"dateTime": "2026-12-05T08:00:00.0000000", "timeZone": "UTC"},
    )
    server.seed_task(list_id, title="Vieux café", status="completed")
    engine.sync()
    assert [t.title for _, t in store.important()] == ["Acheter du café"]
    assert [t.title for _, t in store.planned(PARIS)] == ["Rappel", "Réunion"]
    assert len(store.all_open()) == 3
    assert [t.title for _, t in store.search("CAFE")] == ["Acheter du café", "Vieux café"]
    assert [t.title for _, t in store.search("ecureuil")] == ["Réunion"]


def test_step_edits_with_a_stale_local_id_follow_the_server_id(env):
    """The UI may still hold the temporary id of a step after a sync renamed it (bug seen 02/12/2026)."""
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="t")
    engine.sync()
    local_step = engine.add_step(task_id, "test")
    engine.sync()  # the step now has its server id
    assert local_step in engine.renamed
    engine.check_step(task_id, local_step)
    engine.sync()
    assert server.tasks_[list_id][task_id]["checklistItems"][0]["isChecked"] is True
    engine.delete_step(task_id, local_step)
    engine.sync()
    assert server.tasks_[list_id][task_id]["checklistItems"] == []
    assert store.task(task_id).steps == []


def test_store_reset_forgets_everything(env):
    server, store, engine, list_id = env
    server.seed_task(list_id, title="t")
    engine.sync()
    engine.add_task(list_id, {"title": "pending"})
    store.reset()
    assert store.lists() == [] and store.pending() == [] and store.tasks(list_id, include_done=True) == []


def test_sign_out_sticks_and_legacy_token_file_is_removed(tmp_path):
    from ticked.secretcache import SecretTokenCache

    class Fake:
        value = None

        def lookup(self):
            return self.value

        def store(self, data):
            self.value = data

        def clear(self):
            self.value = None

    legacy = tmp_path / "token_cache.json"
    legacy.write_text("TOKENS")
    backend = Fake()
    cache = SecretTokenCache(legacy, backend)
    assert cache.load() == "TOKENS" and backend.value == "TOKENS"
    assert not legacy.exists()  # imported once, no refresh token left in clear on disk
    cache.clear()
    assert SecretTokenCache(legacy, backend).load() is None  # signing out sticks


def test_rename_is_visible_atomically(env):
    server, store, engine, list_id = env
    engine.sync()
    local_id = engine.add_task(list_id, {"title": "x"})
    engine.sync()
    # the UI may still hold the local id: every entry point follows the rename
    engine.update_task(local_id, {"title": "y"})
    engine.complete_task(local_id)
    engine.sync()
    assert next(iter(server.tasks_[list_id].values()))["status"] == "completed"


def _refused_three_times(server, engine, entries=1):
    """Three syncs where the server refuses each of the first ``entries`` queued changes."""
    for _ in range(3):
        server.fail_next.extend(GraphError(400, "invalidRequest", "nope") for _ in range(entries))
        engine.sync()


def test_refused_change_keeps_local_copy_and_blocks_later_ones(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="t")
    engine.sync()
    engine.update_task(task_id, {"title": "bad"})
    _refused_three_times(server, engine)
    engine.update_task(task_id, {"importance": "high"})
    server.tasks_[list_id][task_id]["title"] = "server"
    server._touch(list_id, task_id)
    engine.sync()
    assert store.task(task_id).title == "bad"  # not overwritten by the server's copy
    assert len(store.pending()) == 1  # the later change waits behind the refused one
    assert server.tasks_[list_id][task_id]["importance"] == "normal"


def test_retry_sends_refused_then_waiting_changes_in_order(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="t")
    engine.sync()
    engine.update_task(task_id, {"title": "first"})
    _refused_three_times(server, engine)
    engine.update_task(task_id, {"title": "second"})
    engine.retry_refused(task_id)
    report = engine.sync()
    assert report.pushed == 2 and not store.failed() and not store.pending()
    assert server.tasks_[list_id][task_id]["title"] == "second"


def test_refused_creation_keeps_its_steps_waiting(env):
    server, store, engine, list_id = env
    engine.sync()
    task_id = engine.add_task(list_id, {"title": "new"})
    _refused_three_times(server, engine)
    engine.add_step(task_id, "step")
    engine.sync()
    assert store.task(task_id).steps[0].title == "step"  # the step was not thrown away
    assert [entry.op for entry in store.failed()] == ["create_task"]
    assert [entry.op for entry in store.pending()] == ["add_step"]
    engine.retry_refused(task_id)
    engine.sync()
    server_id = engine.renamed[task_id]
    assert [item["displayName"] for item in server.tasks_[list_id][server_id]["checklistItems"]] == ["step"]


def test_abandon_restores_server_copy_or_drops_unsent_task(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="server")
    engine.sync()
    local_id = engine.add_task(list_id, {"title": "never sent"})
    engine.update_task(task_id, {"title": "mine"})
    _refused_three_times(server, engine, entries=2)
    assert len(store.failed()) == 2
    engine.abandon_refused(task_id)
    engine.abandon_refused(local_id)
    engine.sync()
    assert store.task(task_id).title == "server"
    assert store.task(local_id) is None and not store.failed() and not store.pending()


def test_unauthorized_waits_without_counting(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="t")
    engine.sync()
    engine.update_task(task_id, {"title": "edited"})
    for _ in range(5):
        server.fail_next.append(GraphError(401, "unauthenticated", "sign in"))
        engine.sync()
    assert not store.failed() and store.pending()[0].attempts == 0


def test_deleting_a_task_drops_its_refused_changes(env):
    server, store, engine, list_id = env
    task_id = server.seed_task(list_id, title="t")
    engine.sync()
    engine.update_task(task_id, {"title": "bad"})
    _refused_three_times(server, engine)
    engine.delete_task(task_id)
    engine.sync()
    assert task_id not in server.tasks_[list_id] and not store.failed()


def test_task_deleted_while_its_creation_is_in_flight_is_deleted_there_too(env):
    server, store, engine, list_id = env
    engine.sync()
    local_id = engine.add_task(list_id, {"title": "oops"})
    original = server.create_task_raw

    def create_then_delete_locally(list_id_, payload):
        created = original(list_id_, payload)
        engine.delete_task(local_id)  # the user deletes it while the request is on its way
        return created

    server.create_task_raw = create_then_delete_locally
    engine.sync()
    server.create_task_raw = original
    engine.sync()
    assert server.tasks_[list_id] == {} and store.task(engine.renamed[local_id]) is None


def test_a_refused_list_does_not_stop_the_others(env):
    server, store, engine, list_id = env
    other = server.add_list("Other")
    server.seed_task(other, title="x")
    original = server.delta_tasks

    def refuse_first(list_id_, link=None):
        if list_id_ == list_id:
            raise GraphError(403, "accessDenied", "no")
        return original(list_id_, link)

    server.delta_tasks = refuse_first
    report = engine.sync()
    assert report.problem and [task.title for task in store.tasks(other)] == ["x"]
