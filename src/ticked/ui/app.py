# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The GTK application: auth, cache, sync, window, reminders, tray icon. Keeps running when the window is closed."""

from __future__ import annotations

import logging
import sys
import threading
from datetime import datetime, timedelta

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import __version__, i18n, settings  # noqa: E402
from ..auth import Auth, AuthError, load_authority, load_client_id  # noqa: E402
from ..graph import GraphClient  # noqa: E402
from ..i18n import _  # noqa: E402
from ..models import local_zone  # noqa: E402
from ..paths import default_paths  # noqa: E402
from ..secretcache import SecretTokenCache  # noqa: E402
from ..store import Store  # noqa: E402
from ..sync import SyncEngine  # noqa: E402
from ..tasks import TODAY, TaskService  # noqa: E402
from .prefs import PreferencesDialog  # noqa: E402
from .reminders import ReminderWatcher  # noqa: E402
from .sync_controller import SyncController  # noqa: E402
from .tray import ICON_DIR, MenuItem, TrayIcon  # noqa: E402
from .window import MainWindow  # noqa: E402

APP_ID = "io.github.nicolasfrey.Ticked"
log = logging.getLogger(__name__)


class TickedApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.add_main_option(
            "background",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Start without showing the window (reminders only)",
            None,
        )
        self.window: MainWindow | None = None
        self.zone = local_zone()
        self._background = False
        self._held = False
        self.auth = Auth(load_client_id(), SecretTokenCache(default_paths().legacy_token_file), load_authority())
        self.store = Store(default_paths().database)
        self.client = GraphClient(lambda force: self.auth.token(force))
        self.engine = SyncEngine(self.store, self.client)
        self.tasks = TaskService(self.engine, self.store, self.client, default_paths().files_cache, self.zone)
        self.sync = SyncController(self.engine, self._sync_started, self._sync_finished, self._signed_out)
        self.reminders = ReminderWatcher(
            self, self.store, self.zone, lambda: settings.load().get("notifications", True), self._reminder_state
        )
        self.tray = TrayIcon(self.show_window, self._tray_menu)

        for name, handler in (
            ("sync", self._action_sync),
            ("sign-out", self._action_sign_out),
            ("about", self._action_about),
            ("preferences", self._action_preferences),
            ("quit", lambda *_a: self.quit()),
            ("show", lambda *_a: self.show_window()),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
        for name, handler in (
            ("show-task", self._show_task),
            ("complete-task", self._complete_task),
            ("snooze-task", lambda t: self._snooze(t, timedelta(minutes=10))),
            ("snooze-hour-task", lambda t: self._snooze(t, timedelta(hours=1))),
        ):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", lambda _a, param, h=handler: h(param.get_string()))
            self.add_action(action)
        self.set_accels_for_action("app.sync", ["<Control>r", "F5"])
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("app.preferences", ["<Control>comma"])
        self.set_accels_for_action("window.close", ["<Control>w"])

    def do_handle_local_options(self, options: GLib.VariantDict) -> int:
        self._background = options.contains("background")
        return -1  # carry on with the default handling (activate)

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(ICON_DIR)
        Gtk.Window.set_default_icon_name(APP_ID)
        css = Gtk.CssProvider()
        css.load_from_string(".open-task { background-color: alpha(@accent_bg_color, 0.25); }")
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.hold()  # stay alive for reminders when the window is closed; Quit ends it
        self._held = True
        self.tray.start()

    def do_activate(self) -> None:
        first = self.window is None
        if first:
            self.window = MainWindow(self, self.tasks, self.sync.request, self.sync.sync_now, self._sign_in)
            self.window.set_hide_on_close(True)
            self.window.connect("notify::is-active", self._window_focus)
            self.window.connect("notify::visible", lambda *_a: self._apply_sync_period())
            self.window.set_icon_name(APP_ID)
            self._apply_sync_period()
            if self.auth.account_name():
                self.window.show_main()
                self.sync.start()
                self.reminders.start()
            else:
                self.window.show_sign_in()
        if first and self._background:
            self._background = False
            return
        self.window.present()

    def _window_focus(self, window, _pspec) -> None:
        """Coming back to the window: reminders count as seen, and pull what the phone changed meanwhile."""
        if window.is_active():
            self.reminders.acknowledge()
            if self.auth.account_name():
                self.sync.sync_soon()
        self._apply_sync_period()

    def _apply_sync_period(self) -> None:
        prefs = settings.load()
        shown = self.window is not None and self.window.get_visible()
        seconds = prefs["sync_open_seconds"] if shown else prefs["sync_closed_minutes"] * 60
        self.sync.set_period(seconds)

    def show_window(self) -> None:
        self.activate()
        if self.window:
            self.window.present()

    def do_shutdown(self) -> None:
        self.sync.stop()
        self.reminders.stop()
        self.tray.stop()
        Adw.Application.do_shutdown(self)

    # --- sign-in --------------------------------------------------------------------------------------

    def _sign_in(self) -> None:
        self.window.show_sign_in(busy=True)
        threading.Thread(target=self._sign_in_worker, daemon=True).start()

    def _sign_in_worker(self) -> None:
        try:
            self.auth.sign_in_browser()
            GLib.idle_add(self._signed_in)
        except (AuthError, Exception) as exc:  # MSAL network errors too
            GLib.idle_add(self._sign_in_failed, str(exc))

    def _signed_in(self) -> bool:
        self.window.show_main()
        self.sync.start()
        self.reminders.start()
        return GLib.SOURCE_REMOVE

    def _sign_in_failed(self, message: str) -> bool:
        self.window.show_sign_in()
        self.window.toast(_("Sign-in failed: {error}").format(error=message))
        return GLib.SOURCE_REMOVE

    def _signed_out(self, message: str) -> None:
        self.sync.stop()
        self.reminders.stop()
        self.window.show_sign_in()
        self.window.toast(message)

    # --- sync, reminders, tray ------------------------------------------------------------------------

    def _sync_started(self) -> None:
        if self.window:
            self.window.sync_started()

    def _sync_finished(self, report) -> None:
        if self.window:
            self.window.sync_finished(report)
        self.reminders.check()

    def _reminder_state(self, fired: list) -> None:
        """``fired``: reminders that rang and were not seen yet."""
        today = len(self.tasks.view(TODAY, datetime.now(self.zone)))
        if fired:
            body = "\n".join(f"⏰ {task.title}" for task in fired[:5])
            self.tray.update(True, _("Ticked — {count} reminder(s)").format(count=len(fired)), body)
        else:
            self.tray.update(False, "Ticked", _("{count} task(s) today").format(count=today))

    def _tray_menu(self) -> list[MenuItem]:
        """Right click on the icon next to the clock: reminders that rang, today's tasks (short), then the app.
        What shows and how many entries are preferences."""
        prefs = settings.load()
        limit = max(1, int(prefs.get("tray_max_items", 5)))
        items: list[MenuItem] = []
        ringing = [task for task in (self.tasks.task(tid) for tid in self.reminders.unseen) if task]
        if prefs.get("tray_show_reminders", True) and ringing:
            items.append(MenuItem(_("Reminders")))
            items += [MenuItem("⏰ " + task.title, lambda t=task.id: self._show_task(t)) for task in ringing[:limit]]
            if len(ringing) > limit:
                items.append(MenuItem(_("{count} more…").format(count=len(ringing) - limit), self.show_window))
            items.append(MenuItem(None))
        if prefs.get("tray_show_today", True):
            seen = {task.id for task in ringing}
            today = [task for _l, task in self.tasks.view(TODAY, datetime.now(self.zone)) if task.id not in seen]
            if today:
                items.append(MenuItem(_("Today")))
                items += [MenuItem(task.title, lambda t=task.id: self._show_task(t)) for task in today[:limit]]
                if len(today) > limit:
                    items.append(MenuItem(_("{count} more…").format(count=len(today) - limit), self.show_window))
                items.append(MenuItem(None))
        items += [
            MenuItem(_("Open Ticked"), self.show_window),
            MenuItem(_("Sync now"), self.sync.sync_now),
            MenuItem(_("Quit Ticked"), self.quit),
        ]
        return items

    def _after_edit(self, task_id: str) -> None:
        self.reminders.withdraw(task_id)
        self.reminders.acknowledge(task_id)
        self.sync.request()
        if self.window:
            self.window.refresh()
        self.reminders.check()

    def _show_task(self, task_id: str) -> None:
        self.reminders.acknowledge(task_id)
        self.show_window()
        self.window.show_task(task_id)

    def _complete_task(self, task_id: str) -> None:
        task_id = self.tasks.current_id(task_id)
        if self.tasks.task(task_id):
            self.tasks.set_done(task_id, True)
            self._after_edit(task_id)

    def _snooze(self, task_id: str, delay: timedelta) -> None:
        task_id = self.tasks.current_id(task_id)
        if self.tasks.task(task_id):
            moment = (datetime.now(self.zone) + delay).replace(second=0, microsecond=0)
            self.tasks.set_reminder(task_id, moment)
            self._after_edit(task_id)

    # --- actions --------------------------------------------------------------------------------------

    def _action_sync(self, *_args) -> None:
        self.sync.sync_now()

    def _action_sign_out(self, *_args) -> None:
        pending = self.tasks.pending_count()
        body = _("Your tasks stay in your Microsoft account; the copy on this computer is erased.")
        if pending:
            body += "\n" + _("{count} change(s) not sent yet will be lost.").format(count=pending)
        dialog = Adw.AlertDialog(heading=_("Sign out?"), body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("sign-out", _("Sign out"))
        dialog.set_response_appearance("sign-out", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, response: self._sign_out() if response == "sign-out" else None)
        dialog.present(self.window)

    def _sign_out(self) -> None:
        """Sign-out forgets the account entirely: token, local copy of the tasks, pending changes, cached files."""
        import shutil

        self.sync.stop()
        self.reminders.stop()
        self.auth.sign_out()
        self.tasks.forget_everything()
        shutil.rmtree(default_paths().files_cache, ignore_errors=True)
        self.window.show_sign_in()

    def _action_preferences(self, *_args) -> None:
        self.show_window()

        def changed() -> None:
            self.window.reload_prefs()
            self._apply_sync_period()

        PreferencesDialog(self.window.prefs, changed).present(self.window)

    def _action_about(self, *_args) -> None:
        about = Adw.AboutDialog(
            application_name="Ticked",
            application_icon=APP_ID,
            version=__version__,
            comments=_("A native Linux client for Microsoft To Do.\nNot affiliated with Microsoft."),
            license_type=Gtk.License.GPL_3_0,
        )
        about.present(self.window)


def _guard_criticals(limit: int = 1000, window_s: float = 60.0) -> None:
    """A GTK critical once looped endlessly (6.7 GB of log, not reproduced): log the Python stack of the first one,
    and stop only on a real storm (``limit`` criticals within ``window_s`` seconds) rather than fill the disk.
    Warnings are not counted: the app runs for days next to the clock."""
    import collections
    import os
    import time
    import traceback

    recent: collections.deque[float] = collections.deque(maxlen=limit)
    state = {"first": True}

    def handler(domain, _level, message, _data=None):
        if state["first"]:
            state["first"] = False
            log.error("first GTK critical: %s: %s\n%s", domain, message, "".join(traceback.format_stack()))
        recent.append(time.monotonic())
        if len(recent) == limit and recent[-1] - recent[0] < window_s:
            log.error("%d GTK criticals in under %.0f s: stopping Ticked", limit, window_s)
            os._exit(3)

    for domain in ("Gtk", "Adw", "GLib-GObject", None):
        GLib.log_set_handler(domain, GLib.LogLevelFlags.LEVEL_CRITICAL, handler, None)


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    paths = default_paths()
    paths.migrate_from_old_name()
    paths.make_private()
    i18n.setup()
    _guard_criticals()
    return TickedApp().run(sys.argv)
