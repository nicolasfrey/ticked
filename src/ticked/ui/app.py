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

from .. import __version__, i18n, settings
from ..accounts import AccountIndex, AccountRegistry, AccountSession, adopt_single_account, default_session_factory
from ..auth import Auth, SignedInAccount, load_authority, load_client_id
from ..i18n import _
from ..models import local_zone
from ..paths import default_paths
from ..secretcache import SecretTokenCache
from ..tasks import TODAY
from .prefs import PreferencesDialog, apply_theme
from .reminders import ReminderWatcher, Ringing, make_target, split_target
from .sync_controller import SyncController
from .tray import ICON_DIR, MenuItem, TrayIcon
from .window import MainWindow

APP_ID = "io.github.nicolasfrey.Ticked"
log = logging.getLogger(__name__)


class TickedApp(Adw.Application):
    """Composition root: one shared sign-in cache, one session (cache + sync) per account, one window."""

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
        self.paths = default_paths()
        self.auth = Auth(load_client_id(), SecretTokenCache(self.paths.legacy_token_file), load_authority())
        index = AccountIndex.load(self.paths.accounts_index)
        adopt_single_account(self.paths, index, self.auth.accounts())
        self.accounts = AccountRegistry(index, default_session_factory(self.paths, self.auth.token_source, self.zone))
        self.syncs: dict[str, SyncController] = {}
        self._signing_in = False
        self.reminders = ReminderWatcher(self, lambda: list(self.accounts), self.zone, self._reminder_state)
        self.tray = TrayIcon(self.show_window, self._tray_menu)
        self._install_actions()

    def _install_actions(self) -> None:
        for name, handler in (
            ("sync", lambda *_a: self._sync_current()),
            ("sign-out", self._action_sign_out),
            ("add-account", lambda *_a: self._sign_in()),
            ("about", self._action_about),
            ("preferences", self._action_preferences),
            ("quit", lambda *_a: self.quit()),
            ("show", lambda *_a: self.show_window()),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
        for name, handler in (
            ("switch-account", self._switch_account),
            ("show-task", self._show_task),
            ("complete-task", self._complete_task),
            ("snooze-task", lambda target: self._snooze(target, timedelta(minutes=10))),
            ("snooze-hour-task", lambda target: self._snooze(target, timedelta(hours=1))),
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
        apply_theme(settings.load().get("theme", "system"))
        css = Gtk.CssProvider()
        css.load_from_string(".open-task { background-color: alpha(@accent_bg_color, 0.25); }")
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.hold()  # stay alive for reminders when the window is closed; Quit ends it
        self.tray.start()

    def do_activate(self) -> None:
        first = self.window is None
        if first:
            self.window = MainWindow(self, self._on_edit, self._sync_current, self._sign_in)
            self.window.set_hide_on_close(True)
            self.window.connect("notify::is-active", self._window_focus)
            self.window.connect("notify::visible", lambda *_a: self._apply_sync_period())
            self.window.set_icon_name(APP_ID)
            for session in self.accounts:
                self._start_session(session)
            self._show_current()
            self.reminders.start()
        if first and self._background:
            self._background = False
            return
        self.window.present()

    def show_window(self) -> None:
        self.activate()
        if self.window:
            self.window.present()

    def do_shutdown(self) -> None:
        for controller in self.syncs.values():
            controller.stop()
        self.reminders.stop()
        self.tray.stop()
        Adw.Application.do_shutdown(self)

    # --- sessions -------------------------------------------------------------------------------------

    def _start_session(self, session: AccountSession) -> None:
        if session.key in self.syncs:
            return
        controller = SyncController(
            session.engine,
            lambda key=session.key: self._sync_started(key),
            lambda report, key=session.key: self._sync_finished(key, report),
            lambda message, key=session.key: self._session_expired(key, message),
        )
        self.syncs[session.key] = controller
        self._apply_sync_period()
        controller.start()

    def _show_current(self) -> None:
        """Bind the window to the account it shows, or the sign-in page when there is none."""
        session = self.accounts.current
        if session is None:
            self.window.show_sign_in()
            return
        self.window.show_account(session.tasks, session.username, self._accounts_menu())

    def _accounts_menu(self) -> Gio.Menu:
        menu = Gio.Menu()
        section = Gio.Menu()
        current = self.accounts.current
        for session in self.accounts:
            item = Gio.MenuItem.new(("✓ " if current and session.key == current.key else "") + session.username, None)
            item.set_action_and_target_value("app.switch-account", GLib.Variant.new_string(session.key))
            section.append_item(item)
        menu.append_section(None, section)
        actions = Gio.Menu()
        actions.append(_("Add an account…"), "app.add-account")
        actions.append(_("Sign out of this account…"), "app.sign-out")
        menu.append_section(None, actions)
        return menu

    def _switch_account(self, key: str) -> None:
        if self.accounts.select(key):
            self._show_current()
            self._sync_current()

    def _current_controller(self) -> SyncController | None:
        session = self.accounts.current
        return self.syncs.get(session.key) if session else None

    def _sync_current(self) -> None:
        controller = self._current_controller()
        if controller:
            controller.sync_now()

    def _on_edit(self) -> None:
        controller = self._current_controller()
        if controller:
            controller.request()

    def _window_focus(self, window, _pspec) -> None:
        """Coming back to the window: reminders count as seen, and pull what the phone changed meanwhile."""
        if window.is_active():
            self.reminders.acknowledge()
            controller = self._current_controller()
            if controller:
                controller.sync_soon()
        self._apply_sync_period()

    def _apply_sync_period(self) -> None:
        prefs = settings.load()
        shown = self.window is not None and self.window.get_visible()
        seconds = prefs["sync_open_seconds"] if shown else prefs["sync_closed_minutes"] * 60
        current = self.accounts.current
        for key, controller in self.syncs.items():
            # only the account on screen syncs at the fast pace; the others at the background pace
            visible = shown and current is not None and key == current.key
            controller.set_period(seconds if visible else prefs["sync_closed_minutes"] * 60)

    # --- sign-in --------------------------------------------------------------------------------------

    def _sign_in(self) -> None:
        if self._signing_in:
            return  # one browser sign-in at a time
        self._signing_in = True
        if self.accounts.current is None:
            self.window.show_sign_in(busy=True)
        threading.Thread(target=self._sign_in_worker, daemon=True).start()

    def _sign_in_worker(self) -> None:
        try:
            account = self.auth.sign_in_browser()
        except Exception as exc:  # AuthError (refused, timed out), or MSAL network errors
            message = str(exc)
            GLib.idle_add(lambda: (self._sign_in_failed(message), False)[1])
            return
        GLib.idle_add(lambda: (self._signed_in(account), False)[1])

    def _signed_in(self, account: SignedInAccount) -> None:
        self._signing_in = False
        session = self.accounts.add(account)
        self._start_session(session)
        self.syncs[session.key].sync_now()
        self._show_current()

    def _sign_in_failed(self, message: str) -> None:
        self._signing_in = False
        self._show_current()
        self.window.toast(_("Sign-in failed: {error}").format(error=message))

    def _session_expired(self, key: str, message: str) -> None:
        """One account's sign-in expired: stop its sync only and tell the user; the others carry on."""
        controller = self.syncs.pop(key, None)
        if controller:
            controller.stop()
        session = self.accounts.get(key)
        name = session.username if session else ""
        self.window.toast(_("{account}: sign in again ({error})").format(account=name, error=message))

    # --- sync, reminders, tray ------------------------------------------------------------------------

    def _sync_started(self, key: str) -> None:
        current = self.accounts.current
        if self.window and current and key == current.key:
            self.window.sync_started()

    def _sync_finished(self, key: str, report) -> None:
        current = self.accounts.current
        if self.window and current and key == current.key:
            self.window.sync_finished(report)
        self.reminders.check()

    def _reminder_state(self, ringing: list[Ringing]) -> None:
        if ringing:
            body = "\n".join(f"⏰ {item.task.title}" for item in ringing[:5])
            self.tray.update(True, _("Ticked — {count} reminder(s)").format(count=len(ringing)), body)
        else:
            today = sum(len(s.tasks.view(TODAY, datetime.now(self.zone))) for s in self.accounts)
            self.tray.update(False, "Ticked", _("{count} task(s) today").format(count=today))

    def _tray_menu(self) -> list[MenuItem]:
        """Right click on the icon next to the clock: reminders that rang and today's tasks of every account
        (short), then the app. What shows and how many entries are preferences."""
        prefs = settings.load()
        limit = max(1, int(prefs.get("tray_max_items", 5)))
        items: list[MenuItem] = []
        ringing = self.reminders.ringing()
        if prefs.get("tray_show_reminders", True) and ringing:
            items.append(MenuItem(_("Reminders")))
            for item in ringing[:limit]:
                target = make_target(item.account_key, item.task.id)
                items.append(MenuItem("⏰ " + item.task.title, lambda t=target: self._show_task(t)))
            if len(ringing) > limit:
                items.append(MenuItem(_("{count} more…").format(count=len(ringing) - limit), self.show_window))
            items.append(MenuItem(None))
        if prefs.get("tray_show_today", True):
            seen = {(item.account_key, item.task.id) for item in ringing}
            now = datetime.now(self.zone)
            today = [
                (session.key, task)
                for session in self.accounts
                for _l, task in session.tasks.view(TODAY, now)
                if (session.key, task.id) not in seen
            ]
            if today:
                items.append(MenuItem(_("Today")))
                for key, task in today[:limit]:
                    target = make_target(key, task.id)
                    items.append(MenuItem(task.title, lambda t=target: self._show_task(t)))
                if len(today) > limit:
                    items.append(MenuItem(_("{count} more…").format(count=len(today) - limit), self.show_window))
                items.append(MenuItem(None))
        items += [
            MenuItem(_("Open Ticked"), self.show_window),
            MenuItem(_("Sync now"), self._sync_current),
            MenuItem(_("Quit Ticked"), self.quit),
        ]
        return items

    def _resolve(self, target: str) -> tuple[AccountSession, str] | None:
        """``account|task`` → the session and the task's current id (it may have been renamed by a sync)."""
        key, task_id = split_target(target)
        session = self.accounts.get(key)
        if session is None:
            return None
        task_id = session.tasks.current_id(task_id)
        return (session, task_id) if session.tasks.task(task_id) else None

    def _after_edit(self, session: AccountSession, task_id: str) -> None:
        self.reminders.withdraw(session.key, task_id)
        self.reminders.acknowledge(session.key, task_id)
        controller = self.syncs.get(session.key)
        if controller:
            controller.request()
        if self.window:
            self.window.refresh()
        self.reminders.check()

    def _show_task(self, target: str) -> None:
        resolved = self._resolve(target)
        if resolved is None:
            self.show_window()
            return
        session, task_id = resolved
        self.reminders.acknowledge(session.key, task_id)
        current = self.accounts.current
        if current is None or current.key != session.key:
            self._switch_account(session.key)
        self.show_window()
        self.window.show_task(task_id)

    def _complete_task(self, target: str) -> None:
        resolved = self._resolve(target)
        if resolved:
            session, task_id = resolved
            session.tasks.set_done(task_id, True)
            self._after_edit(session, task_id)

    def _snooze(self, target: str, delay: timedelta) -> None:
        resolved = self._resolve(target)
        if resolved:
            session, task_id = resolved
            moment = (datetime.now(self.zone) + delay).replace(second=0, microsecond=0)
            session.tasks.set_reminder(task_id, moment)
            self._after_edit(session, task_id)

    # --- actions --------------------------------------------------------------------------------------

    def _action_sign_out(self, *_args) -> None:
        session = self.accounts.current
        if session is None:
            return
        body = _("Your tasks stay in your Microsoft account; the copy on this computer is erased.")
        pending = session.tasks.pending_count()
        if pending:
            body += "\n" + _("{count} change(s) not sent yet will be lost.").format(count=pending)
        dialog = Adw.AlertDialog(heading=_("Sign out of {account}?").format(account=session.username), body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("sign-out", _("Sign out"))
        dialog.set_response_appearance("sign-out", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, response: self._sign_out(session.key) if response == "sign-out" else None)
        dialog.present(self.window)

    def _sign_out(self, key: str) -> None:
        """Forget one account entirely: its token, its local copy, pending changes and cached files."""
        controller = self.syncs.pop(key, None)
        self.reminders.forget_account(key)
        self.auth.sign_out(key)
        session = self.accounts.detach(key)
        if session is not None:

            def erase() -> None:
                session.close()
                session.erase()

            if controller:
                controller.stop(then=erase)  # a sync may still be using its database: erase once it is over
            else:
                erase()
        self._show_current()

    def _action_preferences(self, *_args) -> None:
        self.show_window()

        def changed() -> None:
            self.window.reload_prefs()
            self._apply_sync_period()
            self.tray.menu_changed()

        PreferencesDialog(self.window.prefs, changed).present(self.window)

    def _action_about(self, *_args) -> None:
        about = Adw.AboutDialog(
            application_name="Ticked",
            application_icon=APP_ID,
            version=__version__,
            comments=_("A native Linux client for Microsoft To Do.\nNot affiliated with Microsoft."),
            license_type=Gtk.License.GPL_3_0,
            website="https://github.com/nicolasfrey/ticked",
            issue_url="https://github.com/nicolasfrey/ticked/issues",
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
    # httpx logs every URL at INFO (ids, delta tokens): not in logs people are asked to paste
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    paths = default_paths()
    paths.migrate_from_old_name()
    paths.make_private()
    i18n.setup()
    _guard_criticals()
    return TickedApp().run(sys.argv)
