# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fires desktop notifications for reminders and keeps the tray icon in step."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from gi.repository import Gio, GLib, Gtk

from .. import settings
from ..i18n import _
from ..store import Store

CHECK_SECONDS = 20


class ReminderWatcher:
    def __init__(self, app: Gio.Application, store: Store, zone: ZoneInfo, enabled: Callable[[], bool],
                 on_state: Callable[[list], None]) -> None:
        self.app = app
        self.store = store
        self.zone = zone
        self._enabled = enabled
        self._on_state = on_state
        self._source = 0
        self.unseen: list[str] = []  # reminders that rang and were not looked at yet: they light the tray dot

    def start(self) -> None:
        if not self._source:
            self._source = GLib.timeout_add_seconds(CHECK_SECONDS, self.check)
        self.check()

    def stop(self) -> None:
        if self._source:
            GLib.source_remove(self._source)
            self._source = 0

    def check(self) -> bool:
        now = datetime.now(self.zone)
        for list_id, task in self.store.due_reminders(now):
            if self._enabled():
                self._notify(list_id, task)
                if task.id not in self.unseen:
                    self.unseen.append(task.id)
            self.store.mark_notified(task)
        self._publish()
        return GLib.SOURCE_CONTINUE

    def _publish(self) -> None:
        open_tasks = [task for task in (self.store.task(tid) for tid in self.unseen) if task and not task.done]
        self.unseen = [task.id for task in open_tasks]
        self._on_state(open_tasks)

    def acknowledge(self, task_id: str | None = None) -> None:
        """The user saw it (clicked the notification, opened the window): the dot goes away."""
        self.unseen = [] if task_id is None else [tid for tid in self.unseen if tid != task_id]
        self._publish()

    def _notify(self, list_id: str, task) -> None:
        notification = Gio.Notification.new(task.title or _("Reminder"))
        list_name = self.store.list_name(list_id) or ""
        when = task.reminder.astimezone(self.zone).strftime("%H:%M") if task.reminder else ""
        notification.set_body(f"⏰ {when} · {list_name}")
        prefs = settings.load()
        # URGENT: GNOME keeps the banner on screen until it is clicked (HIGH vanished after a few seconds, 02/12/2026)
        notification.set_priority(Gio.NotificationPriority.URGENT if prefs.get("sticky_reminders", False)
                                  else Gio.NotificationPriority.HIGH)
        if prefs.get("reminder_sound", True):
            self._ring()
        target = GLib.Variant.new_string(task.id)

        def action(name: str) -> str:  # "app.x('id')": works on every PyGObject version
            return Gio.Action.print_detailed_name(name, target)

        notification.set_default_action(action("app.show-task"))
        notification.add_button(_("Done"), action("app.complete-task"))
        notification.add_button(_("In 10 minutes"), action("app.snooze-task"))
        notification.add_button(_("In 1 hour"), action("app.snooze-hour-task"))
        self.app.send_notification(f"reminder-{task.id}", notification)

    _player = None

    def _ring(self) -> None:
        """Freedesktop alarm sound through GTK's own media backend (no extra library)."""
        sound = Gio.File.new_for_path("/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga")
        if not sound.query_exists(None):
            return
        try:
            ReminderWatcher._player = Gtk.MediaFile.new_for_file(sound)  # keep a reference while it plays
            ReminderWatcher._player.play()
        except GLib.Error:
            pass

    def withdraw(self, task_id: str) -> None:
        self.app.withdraw_notification(f"reminder-{task_id}")
