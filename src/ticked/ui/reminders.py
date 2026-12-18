# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fires desktop notifications for the reminders of every signed-in account, and keeps the tray icon in step."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from gi.repository import Gio, GLib

from .. import settings
from ..accounts import AccountSession
from ..i18n import _
from ..models import Task
from . import sounds

CHECK_SECONDS = 20
TARGET_SEPARATOR = "|"  # notification/menu targets are "account key|task id"


def make_target(account_key: str, task_id: str) -> str:
    return f"{account_key}{TARGET_SEPARATOR}{task_id}"


def split_target(target: str) -> tuple[str, str]:
    account_key, _sep, task_id = target.partition(TARGET_SEPARATOR)
    return account_key, task_id


@dataclass
class Ringing:
    """A reminder that rang and was not looked at yet (it lights the tray dot)."""

    account_key: str
    task: Task


class ReminderWatcher:
    def __init__(
        self,
        app: Gio.Application,
        sessions: Callable[[], Iterable[AccountSession]],
        zone: ZoneInfo,
        on_state: Callable[[list[Ringing]], None],
    ) -> None:
        self.app = app
        self._sessions = sessions
        self.zone = zone
        self._on_state = on_state
        self._source = 0
        self._unseen: list[tuple[str, str, datetime | None]] = []  # (account key, task id, reminder that rang)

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
        prefs = settings.load()
        rang = False
        for session in list(self._sessions()):
            for task_id in session.store.take_outdated_notifications():  # done on the phone, for instance
                self.withdraw(session.key, task_id)
            for list_id, task in session.store.due_reminders(now):
                if prefs.get("notifications", True):
                    self._notify(session, list_id, task, prefs)
                    rang = True
                    if (session.key, task.id, task.reminder) not in self._unseen:
                        self._unseen.append((session.key, task.id, task.reminder))
                session.store.mark_notified(task)
        if rang and prefs.get("reminder_sound", True):
            sounds.play(prefs.get("reminder_sound_name", sounds.DEFAULT_SOUND), prefs.get("reminder_sound_file", ""))
        self._publish()
        return GLib.SOURCE_CONTINUE

    def ringing(self) -> list[Ringing]:
        sessions = {session.key: session for session in self._sessions()}
        result = []
        for key, task_id, rang in self._unseen:
            session = sessions.get(key)
            task = session.tasks.task(task_id) if session else None
            if task is not None and task.still_ringing(rang):  # done, moved or next occurrence: no longer ringing
                result.append(Ringing(key, task))
        return result

    def _publish(self) -> None:
        ringing = self.ringing()
        self._unseen = [(item.account_key, item.task.id, item.task.reminder) for item in ringing]
        self._on_state(ringing)

    def acknowledge(self, account_key: str | None = None, task_id: str | None = None) -> None:
        """The user saw it (clicked the notification, opened the window): the dot goes away."""
        if account_key is None:
            self._unseen = []
        else:
            self._unseen = [item for item in self._unseen if item[:2] != (account_key, task_id)]
        self._publish()

    def forget_account(self, account_key: str) -> None:
        """Signing out: its notifications go too. Call while the account's session is still there."""
        for session in self._sessions():
            if session.key == account_key:
                for task_id in session.store.notifications_on_screen():
                    self.withdraw(account_key, task_id)
        self._unseen = [item for item in self._unseen if item[0] != account_key]
        self._publish()

    @staticmethod
    def _notification_id(account_key: str, task_id: str) -> str:
        return "reminder-" + hashlib.sha256(make_target(account_key, task_id).encode()).hexdigest()[:24]

    def _notify(self, session: AccountSession, list_id: str, task: Task, prefs: dict) -> None:
        notification = Gio.Notification.new(task.title or _("Reminder"))
        list_name = session.tasks.list_name(list_id) or ""
        when = task.reminder.astimezone(self.zone).strftime("%H:%M") if task.reminder else ""
        several = sum(1 for _session in self._sessions()) > 1
        notification.set_body(f"⏰ {when} · {list_name}" + (f" · {session.username}" if several else ""))
        # URGENT keeps the banner on screen until clicked; HIGH lets GNOME file it in its notification list
        sticky = prefs.get("sticky_reminders", False)
        notification.set_priority(Gio.NotificationPriority.URGENT if sticky else Gio.NotificationPriority.HIGH)
        target = GLib.Variant.new_string(make_target(session.key, task.id))

        def action(name: str) -> str:  # "app.x('target')": works on every PyGObject version
            return Gio.Action.print_detailed_name(name, target)

        notification.set_default_action(action("app.show-task"))
        notification.add_button(_("Done"), action("app.complete-task"))
        notification.add_button(_("In 10 minutes"), action("app.snooze-task"))
        notification.add_button(_("In 1 hour"), action("app.snooze-hour-task"))
        self.app.send_notification(self._notification_id(session.key, task.id), notification)

    def withdraw(self, account_key: str, task_id: str) -> None:
        self.app.withdraw_notification(self._notification_id(account_key, task_id))
