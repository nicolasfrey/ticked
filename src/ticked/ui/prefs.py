# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Preferences: start at login, notifications, flagged emails, the times behind the presets, custom presets."""

from __future__ import annotations

import shlex
import sys
from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from .. import settings
from ..i18n import _
from ..when import DEFAULT_TIMES, parse_hhmm

APP_ID = "io.github.nicolasfrey.Ticked"
AUTOSTART = Path(GLib.get_user_config_dir()) / "autostart" / f"{APP_ID}.desktop"
SRC = Path(__file__).resolve().parents[2]


def launch_command(*extra: str) -> str:
    """How to start this very copy of Ticked (development venv today, Flatpak later)."""
    return " ".join(["env", f"PYTHONPATH={shlex.quote(str(SRC))}", shlex.quote(sys.executable), "-m", "ticked", *extra])


def desktop_entry(*extra: str) -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=Ticked",
        "Comment=Microsoft To Do for Linux",
        "Comment[fr]=Microsoft To Do pour Linux",
        f"Exec={launch_command(*extra)}",
        f"Icon={APP_ID}",
        "Terminal=false",
        "Categories=Office;ProjectManagement;GTK;",
        "Keywords=todo;tasks;reminder;microsoft;tâches;rappel;",
        "StartupNotify=true",
        "DBusActivatable=false",
        "X-GNOME-UsesNotifications=true",
        "",
    ])


def autostart_enabled() -> bool:
    return AUTOSTART.exists()


def set_autostart(enabled: bool) -> None:
    if enabled:
        AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
        AUTOSTART.write_text(desktop_entry("--background") + "X-GNOME-Autostart-enabled=true\n")
    else:
        AUTOSTART.unlink(missing_ok=True)


TIME_LABELS = {"morning": "Morning", "noon": "Noon", "afternoon": "Afternoon", "evening": "Evening"}


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, prefs: dict, on_changed: Callable[[], None]) -> None:
        super().__init__(title=_("Preferences"))
        self.prefs = prefs
        self._on_changed = on_changed
        page = Adw.PreferencesPage(title=_("General"), icon_name="preferences-system-symbolic")
        self.add(page)

        general = Adw.PreferencesGroup()
        autostart = Adw.SwitchRow(title=_("Start at login"),
                                  subtitle=_("Runs in the background so reminders arrive with the window closed"),
                                  active=autostart_enabled())
        autostart.connect("notify::active", lambda row, _p: set_autostart(row.get_active()))
        general.add(autostart)
        notify = Adw.SwitchRow(title=_("Reminder notifications"), active=prefs.get("notifications", True))
        notify.connect("notify::active", lambda row, _p: self._set("notifications", row.get_active()))
        general.add(notify)
        sticky = Adw.SwitchRow(title=_("Keep reminders on screen"),
                               subtitle=_("Until you click them, instead of vanishing after a few seconds"),
                               active=prefs.get("sticky_reminders", False))
        sticky.connect("notify::active", lambda row, _p: self._set("sticky_reminders", row.get_active()))
        general.add(sticky)
        sound = Adw.SwitchRow(title=_("Play a sound"), active=prefs.get("reminder_sound", True))
        sound.connect("notify::active", lambda row, _p: self._set("reminder_sound", row.get_active()))
        general.add(sound)
        flagged = Adw.SwitchRow(title=_("Show flagged emails list"),
                                subtitle=_("Outlook's special list of flagged emails"),
                                active=prefs.get("show_flagged_emails", False))
        flagged.connect("notify::active", lambda row, _p: self._set("show_flagged_emails", row.get_active()))
        general.add(flagged)
        page.add(general)

        sync = Adw.PreferencesGroup(title=_("Synchronisation"),
                                    description=_("Also right after each change in Ticked, and each time you come "
                                                  "back to its window"))
        open_row = Adw.SpinRow.new_with_range(10, 600, 10)
        open_row.set_title(_("Window open: every (seconds)"))
        open_row.set_value(prefs.get("sync_open_seconds", 30))
        open_row.connect("notify::value", lambda row, _p: self._set("sync_open_seconds", int(row.get_value())))
        sync.add(open_row)
        closed_row = Adw.SpinRow.new_with_range(1, 60, 1)
        closed_row.set_title(_("Window closed: every (minutes)"))
        closed_row.set_value(prefs.get("sync_closed_minutes", 2))
        closed_row.connect("notify::value", lambda row, _p: self._set("sync_closed_minutes", int(row.get_value())))
        sync.add(closed_row)
        page.add(sync)

        tray = Adw.PreferencesGroup(title=_("Icon next to the clock"),
                                    description=_("Its menu (right click) lists reminders that rang, then today's tasks"))
        show_rem = Adw.SwitchRow(title=_("Show reminders that rang in the menu"),
                                 active=prefs.get("tray_show_reminders", True))
        show_rem.connect("notify::active", lambda row, _p: self._set("tray_show_reminders", row.get_active()))
        tray.add(show_rem)
        show_today = Adw.SwitchRow(title=_("Show today's tasks in the menu"),
                                   active=prefs.get("tray_show_today", True))
        show_today.connect("notify::active", lambda row, _p: self._set("tray_show_today", row.get_active()))
        tray.add(show_today)
        max_items = Adw.SpinRow.new_with_range(1, 20, 1)
        max_items.set_title(_("Tasks shown at most"))
        max_items.set_subtitle(_("Per section; beyond, “N more…” opens Ticked"))
        max_items.set_value(prefs.get("tray_max_items", 5))
        max_items.connect("notify::value", lambda row, _p: self._set("tray_max_items", int(row.get_value())))
        tray.add(max_items)
        page.add(tray)

        times = Adw.PreferencesGroup(title=_("Times of day"),
                                     description=_("Used by the shortcuts and by “tonight”, “tomorrow morning”…"))
        for key, label in TIME_LABELS.items():
            row = Adw.EntryRow(title=_(label), text=prefs["times"].get(key, DEFAULT_TIMES[key]), show_apply_button=True)
            row.connect("apply", self._apply_time, key)
            times.add(row)
        page.add(times)

        self.custom_group = Adw.PreferencesGroup(title=_("My shortcuts"),
                                                 description=_("Extra reminder choices, e.g. “Coffee break” at 10:30"))
        page.add(self.custom_group)
        self._custom_rows: list[Gtk.Widget] = []
        self._name = Adw.EntryRow(title=_("Name"))
        self._time = Adw.EntryRow(title=_("Time (HH:MM)"))
        add = Gtk.Button(label=_("Add shortcut"), halign=Gtk.Align.END, margin_top=6)
        add.add_css_class("suggested-action")
        add.connect("clicked", self._add_custom)
        self._add_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._add_box.append(add)
        self._fill_custom()

    def _set(self, key: str, value) -> None:
        self.prefs[key] = value
        settings.save(self.prefs)
        self._on_changed()
        app = Gio.Application.get_default()
        if app is not None and hasattr(app, "tray"):
            app.tray.menu_changed()

    def _apply_time(self, row: Adw.EntryRow, key: str) -> None:
        parsed = parse_hhmm(row.get_text(), "")
        value = f"{parsed.hour:02d}:{parsed.minute:02d}"
        row.set_text(value)
        self.prefs["times"][key] = value
        self._set("times", self.prefs["times"])

    def _fill_custom(self) -> None:
        for row in self._custom_rows:
            self.custom_group.remove(row)
        self._custom_rows = []
        for index, item in enumerate(self.prefs.get("custom_presets", [])):
            row = Adw.ActionRow(title=item.get("label", ""), subtitle=item.get("time", ""), use_markup=False)
            remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text=_("Delete"))
            remove.add_css_class("flat")
            remove.connect("clicked", self._remove_custom, index)
            row.add_suffix(remove)
            self.custom_group.add(row)
            self._custom_rows.append(row)
        for widget in (self._name, self._time, self._add_box):
            if widget.get_parent() is not None:
                self.custom_group.remove(widget)
            self.custom_group.add(widget)

    def _add_custom(self, _button: Gtk.Button) -> None:
        name, raw = self._name.get_text().strip(), self._time.get_text().strip()
        if not raw:
            return
        at = parse_hhmm(raw, "")
        self.prefs.setdefault("custom_presets", []).append({"label": name or raw, "time": f"{at.hour:02d}:{at.minute:02d}"})
        self._set("custom_presets", self.prefs["custom_presets"])
        self._name.set_text("")
        self._time.set_text("")
        self._fill_custom()

    def _remove_custom(self, _button: Gtk.Button, index: int) -> None:
        del self.prefs["custom_presets"][index]
        self._set("custom_presets", self.prefs["custom_presets"])
        self._fill_custom()
