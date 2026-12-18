# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from ticked.models import Task, format_graph_datetime, local_due_date, new_task_payload, parse_graph_datetime

PARIS = ZoneInfo("Europe/Paris")


def test_parse_seven_fraction_digits_in_utc():
    parsed = parse_graph_datetime({"dateTime": "2026-12-02T08:30:00.0000000", "timeZone": "UTC"})
    assert parsed == datetime(2026, 12, 2, 8, 30, tzinfo=UTC)


def test_parse_windows_zone_name():
    parsed = parse_graph_datetime({"dateTime": "2026-12-02T00:00:00.0000000", "timeZone": "Romance Standard Time"})
    assert parsed.utcoffset().total_seconds() == 3600


def test_parse_unknown_zone_falls_back_to_utc():
    parsed = parse_graph_datetime({"dateTime": "2026-12-02T00:00:00", "timeZone": "Nowhere/Land"})
    assert parsed.tzinfo == UTC


def test_parse_missing_value():
    assert parse_graph_datetime(None) is None
    assert parse_graph_datetime({}) is None


def test_format_converts_to_utc():
    moment = datetime(2026, 12, 2, 9, 15, tzinfo=PARIS)
    assert format_graph_datetime(moment) == {"dateTime": "2026-12-02T08:15:00.0000000", "timeZone": "UTC"}


def test_format_refuses_naive_datetime():
    with pytest.raises(ValueError):
        format_graph_datetime(datetime(2026, 12, 2, 9, 15))


def test_task_from_graph_full():
    task = Task.from_graph(
        {
            "id": "t1",
            "title": "Call the plumber",
            "status": "notStarted",
            "importance": "high",
            "isReminderOn": True,
            "reminderDateTime": {"dateTime": "2026-12-03T08:00:00.0000000", "timeZone": "UTC"},
            "dueDateTime": {"dateTime": "2026-12-02T23:00:00.0000000", "timeZone": "UTC"},
            "recurrence": {"pattern": {"type": "weekly", "interval": 1, "daysOfWeek": ["monday"]}},
            "body": {"content": "ask for a quote", "contentType": "text"},
            "createdDateTime": "2026-12-01T10:00:00.1234567Z",
            "checklistItems": [
                {"id": "s1", "displayName": "find the number", "isChecked": True},
                {"id": "s2", "displayName": "call"},
            ],
        }
    )
    assert task.importance == "high"
    assert task.reminder_on and task.reminder.hour == 8
    assert task.due.astimezone(PARIS).date().isoformat() == "2026-12-03"
    assert task.recurrence["pattern"]["type"] == "weekly"
    assert task.note == "ask for a quote"
    assert [step.checked for step in task.steps] == [True, False]
    assert task.created.year == 2026
    assert not task.done


def test_new_task_payload():
    payload = new_task_payload(
        "Buy bread",
        reminder=datetime(2026, 12, 2, 18, 0, tzinfo=PARIS),
        steps=["baguette", "croissants"],
    )
    assert payload["isReminderOn"] is True
    assert payload["reminderDateTime"]["dateTime"].startswith("2026-12-02T17:00:00")
    assert payload["checklistItems"] == [{"displayName": "baguette"}, {"displayName": "croissants"}]
    assert "dueDateTime" not in payload


@pytest.mark.parametrize("stored", ["2026-12-02T23:00:00.0000000", "2026-12-03T00:00:00.0000000"])
def test_local_due_date_handles_both_storage_forms(stored):
    due = parse_graph_datetime({"dateTime": stored, "timeZone": "UTC"})
    assert local_due_date(due, PARIS).isoformat() == "2026-12-03"


def test_local_due_date_summer_time():
    due = parse_graph_datetime({"dateTime": "2026-07-14T22:00:00.0000000", "timeZone": "UTC"})
    assert local_due_date(due, PARIS).isoformat() == "2026-07-15"


from datetime import date

from ticked.models import due_payload, make_recurrence, recurrence_kind, reminder_payload


@pytest.mark.parametrize("kind", ["daily", "weekly", "monthly", "yearly"])
def test_recurrence_round_trip(kind):
    rec = make_recurrence(kind, date(2026, 12, 3))  # a Thursday
    assert recurrence_kind(rec) == kind
    assert rec["range"]["startDate"] == "2026-12-03"


def test_weekly_uses_start_weekday():
    assert make_recurrence("weekly", date(2026, 12, 3))["pattern"]["daysOfWeek"] == ["thursday"]


def test_recurrence_custom_and_none():
    assert make_recurrence("none", date(2026, 12, 3)) is None
    assert recurrence_kind(None) == "none"
    assert recurrence_kind({"pattern": {"type": "weekly", "interval": 2, "daysOfWeek": ["monday"]}}) == "custom"
    assert (
        recurrence_kind({"pattern": {"type": "weekly", "interval": 1, "daysOfWeek": ["monday", "friday"]}}) == "custom"
    )
    assert recurrence_kind({"pattern": {"type": "relativeMonthly", "interval": 1}}) == "custom"


def test_due_payload_is_the_day_at_midnight_utc():
    assert due_payload(date(2026, 12, 3))["dueDateTime"] == {
        "dateTime": "2026-12-03T00:00:00.0000000",
        "timeZone": "UTC",
    }


@pytest.mark.parametrize("zone", ["Europe/Paris", "America/New_York", "Asia/Tokyo", "Pacific/Auckland"])
def test_written_due_date_reads_back_as_same_day_everywhere(zone):
    payload = due_payload(date(2026, 12, 3))["dueDateTime"]
    assert local_due_date(parse_graph_datetime(payload), ZoneInfo(zone)) == date(2026, 12, 3)


def test_official_app_due_date_new_york_midnight():
    due = parse_graph_datetime({"dateTime": "2026-12-03T05:00:00.0000000", "timeZone": "UTC"})
    assert local_due_date(due, ZoneInfo("America/New_York")) == date(2026, 12, 3)
    assert due_payload(None, PARIS) == {"dueDateTime": None}


def test_reminder_payload():
    on = reminder_payload(datetime(2026, 12, 3, 9, 0, tzinfo=PARIS))
    assert on["isReminderOn"] is True and on["reminderDateTime"]["dateTime"].startswith("2026-12-03T08:00")
    assert reminder_payload(None) == {"isReminderOn": False, "reminderDateTime": None}


from ticked.models import describe_recurrence, make_custom_recurrence


def test_weekdays_round_trip():
    rec = make_recurrence("weekdays", date(2026, 12, 3))
    assert rec["pattern"]["daysOfWeek"] == ["monday", "tuesday", "wednesday", "thursday", "friday"]
    assert recurrence_kind(rec) == "weekdays"


def test_custom_recurrence():
    rec = make_custom_recurrence(2, "week", date(2026, 12, 3), [4, 0])
    assert rec["pattern"] == {
        "type": "weekly",
        "interval": 2,
        "daysOfWeek": ["monday", "friday"],
        "firstDayOfWeek": "monday",
    }
    assert recurrence_kind(rec) == "custom"
    assert describe_recurrence(rec) == (2, "week", [0, 4])
    assert describe_recurrence(make_custom_recurrence(3, "day", date(2026, 12, 3))) == (3, "day", [])
    assert make_custom_recurrence(1, "month", date(2026, 12, 3))["pattern"]["dayOfMonth"] == 3
    assert describe_recurrence({"pattern": {"type": "relativeMonthly"}}) is None


def test_old_coche_dirs_are_taken_over_once(tmp_path, monkeypatch):
    from ticked.paths import AppPaths

    (tmp_path / "share" / "coche").mkdir(parents=True)
    (tmp_path / "share" / "coche" / "coche.db").write_text("db")
    (tmp_path / "share" / "coche" / "token_cache.json").write_text("{}")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    paths = AppPaths.from_environment()
    assert not paths.data.exists()  # building the paths has no side effect
    paths.migrate_from_old_name()
    assert paths.database.read_text() == "db" and paths.legacy_token_file.exists()
    assert not (tmp_path / "share" / "coche").exists()
    paths.migrate_from_old_name()  # idempotent
    paths.make_private()
    import os
    import stat

    assert stat.S_IMODE(os.stat(paths.data).st_mode) == 0o700


def test_a_rung_reminder_stops_ringing_once_completed_moved_or_removed():
    rang = datetime(2026, 12, 18, 8, 0, tzinfo=UTC)
    task = Task(id="t", title="Robot", reminder=rang, reminder_on=True)
    assert task.still_ringing(rang)
    # a recurring task completed on the phone: same id, open, reminder on the next occurrence
    next_one = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    assert not Task(id="t", title="Robot", reminder=next_one, reminder_on=True).still_ringing(rang)
    assert not Task(id="t", title="Robot", status="completed", reminder=rang, reminder_on=True).still_ringing(rang)
    assert not Task(id="t", title="Robot", reminder=rang, reminder_on=False).still_ringing(rang)
