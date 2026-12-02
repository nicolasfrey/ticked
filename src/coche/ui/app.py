"""The GTK application: wiring auth, cache, sync engine and window."""

from __future__ import annotations

import logging
import sys
import threading
from ..i18n import _

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib  # noqa: E402

from .. import __version__, i18n  # noqa: E402
from ..auth import Auth, AuthError, data_dir, load_authority, load_client_id  # noqa: E402
from ..graph import GraphClient  # noqa: E402
from ..secretcache import SecretTokenCache  # noqa: E402
from ..store import Store  # noqa: E402
from ..sync import SyncEngine  # noqa: E402
from .sync_controller import SyncController  # noqa: E402
from .window import MainWindow  # noqa: E402

APP_ID = "io.github.nicolasfrey.Coche"
log = logging.getLogger(__name__)


class CocheApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: MainWindow | None = None
        self.auth = Auth(load_client_id(), SecretTokenCache(data_dir() / "token_cache.json"), load_authority())
        self.store = Store(data_dir() / "coche.db")
        self.client = GraphClient(lambda force: self.auth.token(force))
        self.engine = SyncEngine(self.store, self.client)
        self.sync = SyncController(self.engine, self._sync_started, self._sync_finished, self._signed_out)
        for name, handler in (("sync", self._action_sync), ("sign-out", self._action_sign_out),
                              ("about", self._action_about)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
        self.set_accels_for_action("app.sync", ["<Control>r", "F5"])
        self.set_accels_for_action("window.close", ["<Control>w"])

    def do_activate(self) -> None:
        if self.window is None:
            self.window = MainWindow(self, self.engine, self.sync.request, self.sync.sync_now, self._sign_in)
            if self.auth.account_name():
                self.window.show_main()
                self.sync.start()
            else:
                self.window.show_sign_in()
        self.window.present()

    def do_shutdown(self) -> None:
        self.sync.stop()
        Adw.Application.do_shutdown(self)

    # --- sign-in --------------------------------------------------------------------------------------

    def _sign_in(self) -> None:
        self.window.show_sign_in(busy=True)
        threading.Thread(target=self._sign_in_worker, daemon=True).start()

    def _sign_in_worker(self) -> None:
        try:
            self.auth.sign_in_browser()
            GLib.idle_add(self._signed_in)
        except AuthError as exc:
            GLib.idle_add(self._sign_in_failed, str(exc))
        except Exception as exc:  # network errors from MSAL
            GLib.idle_add(self._sign_in_failed, str(exc))

    def _signed_in(self) -> bool:
        self.window.show_main()
        self.sync.start()
        return GLib.SOURCE_REMOVE

    def _sign_in_failed(self, message: str) -> bool:
        self.window.show_sign_in()
        self.window.toast(_("Sign-in failed: {error}").format(error=message))
        return GLib.SOURCE_REMOVE

    def _signed_out(self, message: str) -> None:
        self.sync.stop()
        self.window.show_sign_in()
        self.window.toast(message)

    # --- sync callbacks -------------------------------------------------------------------------------

    def _sync_started(self) -> None:
        if self.window:
            self.window.sync_started()

    def _sync_finished(self, report) -> None:
        if self.window:
            self.window.sync_finished(report)

    # --- actions --------------------------------------------------------------------------------------

    def _action_sync(self, *_args) -> None:
        self.sync.sync_now()

    def _action_sign_out(self, *_args) -> None:
        self.sync.stop()
        self.auth.sign_out()
        self.window.show_sign_in()

    def _action_about(self, *_args) -> None:
        about = Adw.AboutDialog(
            application_name="Coche",
            application_icon="object-select-symbolic",
            version=__version__,
            comments=_("A native Linux client for Microsoft To Do.\nNot affiliated with Microsoft."),
            license_type=gi.repository.Gtk.License.GPL_3_0,
        )
        about.present(self.window)


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    i18n.setup()
    return CocheApp().run(sys.argv)
