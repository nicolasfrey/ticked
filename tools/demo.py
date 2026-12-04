# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ticked on made-up data: for screenshots and for trying the interface without a Microsoft account.

Nothing leaves the machine: an in-memory fake of Microsoft To Do stands in for Graph, and every file goes to a
temporary folder. The real Ticked can keep running alongside (the demo has its own application id).

    PYTHONPATH=src .venv/bin/python tools/demo.py              # try it
    PYTHONPATH=src .venv/bin/python tools/demo.py --shots DIR  # write the store screenshots to DIR, then quit
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(tempfile.mkdtemp(prefix="ticked-demo-"))
for variable in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
    os.environ[variable] = str(HOME / variable.lower())
os.environ.setdefault("ADW_DISABLE_PORTAL", "1")  # stock look whatever the desktop: no portal settings…
os.environ.setdefault("GSETTINGS_BACKEND", "memory")  # …and default GNOME settings (blue accent)
os.environ["LC_ALL"] = "C.UTF-8"  # English day names too, like the English interface
os.environ.setdefault("LANGUAGE", "en")  # store screenshots in English
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from fake_server import FakeTodoServer  # noqa: E402
from gi.repository import Adw, GLib, Graphene, Gtk  # noqa: E402

from ticked import settings  # noqa: E402
from ticked.accounts import AccountSession  # noqa: E402
from ticked.auth import SignedInAccount  # noqa: E402
from ticked.models import TodoList, due_payload, make_recurrence, reminder_payload  # noqa: E402
from ticked.store import Store  # noqa: E402
from ticked.sync import SyncEngine  # noqa: E402
from ticked.tasks import TODAY, TaskService  # noqa: E402
from ticked.ui import app as app_module  # noqa: E402
from ticked.ui import tray  # noqa: E402

ACCOUNT = SignedInAccount("demo", "alex@example.com")


class DemoServer(FakeTodoServer):
    """The fake server of the tests, with Microsoft To Do's default list and no attachments."""

    def lists(self) -> list[TodoList]:
        result = super().lists()
        if result:
            first = result[0]
            result[0] = TodoList(id=first.id, name=first.name, wellknown_name="defaultList")
        return result

    def attachments(self, list_id: str, task_id: str) -> list:
        return []


def seed(server: DemoServer, now: datetime) -> dict[str, str]:
    """A plausible week of someone's tasks (all made up). Returns a few ids the screenshots open."""
    today = now.date()

    def at(day: date, hour: int, minute: int = 0) -> datetime:
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=now.tzinfo)

    def task(list_id: str, title: str, **fields) -> str:
        return server.seed_task(list_id, title=title, **fields)

    def steps(*titles: str, done: int = 0) -> list[dict]:
        return [{"id": f"S{i}{t[:3]}", "displayName": t, "isChecked": i < done} for i, t in enumerate(titles)]

    def note(text: str) -> dict:
        return {"body": {"content": text, "contentType": "text"}}

    soon = (now + timedelta(hours=2)).replace(minute=30, second=0, microsecond=0)
    personal = server.add_list("Tasks")
    groceries = server.add_list("Groceries")
    work = server.add_list("Work")
    home = server.add_list("Home renovation")
    ids = {}
    ids["train"] = task(
        personal,
        "Book train tickets to Lyon",
        **due_payload(today),
        **reminder_payload(soon),
        checklistItems=steps("Check the dates with Sam", "Compare morning trains", "Pay with the travel card", done=1),
        **note("Leave Friday after work, back Sunday evening.\nWindow seats if possible."),
    )
    task(personal, "Renew passport", importance="high", **due_payload(today + timedelta(days=3)))
    task(personal, "Pay the electricity bill", **due_payload(today - timedelta(days=1)))
    task(personal, "Call the dentist", **reminder_payload(at(today + timedelta(days=1), 9)))
    task(
        personal,
        "Plan Sarah's birthday",
        importance="high",
        **due_payload(today + timedelta(days=9)),
        checklistItems=steps("Book the restaurant", "Order the cake", "Invite the climbing club"),
    )
    task(personal, "Water the plants", **due_payload(today), recurrence=make_recurrence("weekly", today))
    for item in ("Oat milk", "Coffee beans", "Fresh basil", "Lemons", "Sourdough bread"):
        task(groceries, item)
    task(groceries, "Olive oil", status="completed")
    ids["review"] = task(
        work,
        "Prepare the quarterly review slides",
        importance="high",
        **due_payload(today + timedelta(days=2)),
        **reminder_payload(at(today + timedelta(days=2), 9)),
        checklistItems=steps("Collect the figures", "Draft the story", "Rehearse with Priya", done=1),
    )
    task(work, "Reply to Marc about the API contract", **due_payload(today))
    task(work, "Weekly report", **due_payload(today + timedelta(days=1)), recurrence=make_recurrence("weekly", today))
    task(work, "Update the onboarding guide", **due_payload(today + timedelta(days=12)))
    task(home, "Choose the paint for the bedroom", **due_payload(today + timedelta(days=20)))
    task(home, "Get three quotes for the floor", checklistItems=steps("Flooring Co.", "Parquet & Sons", "DIY store"))
    ids.update(personal=personal, work=work)
    return ids


def build_demo() -> dict[str, str]:
    """Wire the app on the fake server instead of Microsoft's."""
    ids: dict[str, str] = {}

    class DemoAuth:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def accounts(self) -> list[SignedInAccount]:
            return [ACCOUNT]

        def token_source(self, _key: str):
            return lambda _refresh=False: "demo"

        def sign_out(self, _key: str | None = None) -> None:
            pass

        def sign_in_browser(self) -> SignedInAccount:
            return ACCOUNT

    def session_factory(paths, _token_source, zone):
        def build(account: SignedInAccount) -> AccountSession:
            server = DemoServer()
            ids.update(seed(server, datetime.now(zone)))
            account_paths = paths.account(account.key)
            store = Store(account_paths.database)
            engine = SyncEngine(store, server)
            engine.sync()
            tasks = TaskService(engine, store, server, account_paths.files_cache, zone)
            return AccountSession(
                account.key, account.username, store, engine, tasks, account_paths.database, account_paths.files_cache
            )

        return build

    app_module.APP_ID = "io.github.nicolasfrey.Ticked.Demo"  # runs beside the real Ticked
    app_module.Auth = DemoAuth
    app_module.default_session_factory = session_factory
    tray.TrayIcon.start = lambda self: None  # no second icon next to the clock
    prefs = settings.load()
    prefs.update(notifications=False, reminder_sound=False)
    settings.save(prefs)
    return ids


def capture(window: Gtk.Window, path: Path) -> None:
    """The window as it is drawn, without the desktop's shadow."""
    width, height = window.get_width(), window.get_height()
    snapshot = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(window).snapshot(snapshot, width, height)
    node = snapshot.to_node()
    bounds = Graphene.Rect().init(0, 0, width, height)
    window.get_renderer().render_texture(node, bounds).save_to_png(str(path))
    print(f"wrote {path}")


STOCK_BLUE = "#3584e4"  # GNOME's default accent: some distributions (Ubuntu) ship another one
STOCK_BLUE_TEXT = "#1c71d8"  # its standalone variant (focus rings, links) on a light background


def stock_accent(window: Gtk.Window) -> None:
    """Store screenshots in GNOME's stock blue, whatever accent this desktop's libadwaita defaults to."""
    css = Gtk.CssProvider()
    css.load_from_string(
        f"@define-color accent_bg_color {STOCK_BLUE};\n"
        f".open-task {{ background-color: alpha({STOCK_BLUE}, 0.25); }}\n"
        f"@define-color accent_color {STOCK_BLUE_TEXT};\n"
        f":root {{ --accent-bg-color: {STOCK_BLUE}; --accent-color: {STOCK_BLUE_TEXT}; }}"
    )
    Gtk.StyleContext.add_provider_for_display(window.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
    Adw.StyleManager.get_accent_color = lambda _self: Adw.AccentColor.BLUE  # the coloured badges read it here


def take_shots(application, ids: dict[str, str], folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    window = application.window
    style = Adw.StyleManager.get_default()
    # a window behind others gets no frames: animations (the detail sliding in) would stay at their start
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    stock_accent(window)
    style.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)

    def show(view: str, task_id: str | None) -> None:
        window.current = view
        window.refresh()
        if task_id:
            window.detail.show_task(task_id)
            window.detail_split.set_show_sidebar(True)
        else:
            window._close_detail()
        window._mark_open_task()

    steps = [
        (lambda: show(TODAY, ids["train"]), "main.png"),
        (lambda: show(ids["work"], None), "list.png"),
        (lambda: (style.set_color_scheme(Adw.ColorScheme.FORCE_DARK), show(ids["work"], ids["review"])), "dark.png"),
    ]

    def run(index: int = 0) -> bool:
        if index == len(steps):
            application.quit()
            return GLib.SOURCE_REMOVE
        prepare, name = steps[index]
        prepare()
        # let GTK lay out and draw before reading the pixels
        GLib.timeout_add(700, lambda: (capture(window, folder / name), run(index + 1), GLib.SOURCE_REMOVE)[-1])
        return GLib.SOURCE_REMOVE

    run()


def main() -> int:
    shots = Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None
    ids = build_demo()
    application = app_module.TickedApp()

    def ready() -> bool:
        if application.window is None or not application.window.get_mapped():
            return GLib.SOURCE_CONTINUE
        if shots:
            take_shots(application, ids, shots)
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(1500, ready)
    return application.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
