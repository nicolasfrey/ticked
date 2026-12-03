# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Task detail pane: title, importance, steps, due date, reminder, repeat, note, delete."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime
from ..i18n import _
from zoneinfo import ZoneInfo

from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

import threading

from ..paths import default_paths
from ..files import attachment_path, write_private
from ..ports import ProviderError as GraphError
from ..models import (
    REPEAT_KINDS,
    describe_recurrence,
    make_custom_recurrence,
    Task,
    due_payload,
    local_due_date,
    make_recurrence,
    recurrence_kind,
    reminder_payload,
)
from ..sync import SyncEngine
from ..when import due_presets, reminder_presets
from .rows import describe_day


def repeat_labels() -> dict[str, str]:
    return {
        "none": _("Never"),
        "daily": _("Every day"),
        "weekdays": _("Weekdays"),
        "weekly": _("Every week"),
        "monthly": _("Every month"),
        "yearly": _("Every year"),
        "custom": _("Custom…"),
    }


def preset_labels() -> dict[str, str]:
    return {
        "in-1h": _("In 1 hour"),
        "in-3h": _("In 3 hours"),
        "morning-today": _("This morning"),
        "noon-today": _("At noon"),
        "afternoon-today": _("This afternoon"),
        "evening-today": _("Tonight"),
        "morning-tomorrow": _("Tomorrow morning"),
        "noon-tomorrow": _("Tomorrow noon"),
        "afternoon-tomorrow": _("Tomorrow afternoon"),
        "evening-tomorrow": _("Tomorrow evening"),
        "tomorrow": _("Tomorrow"),
        "weekend": _("This weekend"),
        "next-week": _("Next week"),
        "today": _("Today"),
    }


def _glib_date(day: date) -> GLib.DateTime:
    return GLib.DateTime.new_local(day.year, day.month, day.day, 0, 0, 0)


def _py_date(value: GLib.DateTime) -> date:
    return date(value.get_year(), value.get_month(), value.get_day_of_month())


class WhenRow(Adw.ActionRow):
    """A date (due) or date-time (reminder) row: quick presets first, then a calendar for anything else."""

    def __init__(self, title: str, icon: str, with_time: bool, zone: ZoneInfo,
                 on_change: Callable[[datetime | date | None], None], prefs: Callable[[], dict]) -> None:
        super().__init__(title=title, use_markup=False, activatable=True)
        self._prefs = prefs
        self.add_prefix(Gtk.Image.new_from_icon_name(icon))
        self._with_time = with_time
        self._zone = zone
        self._on_change = on_change
        self._value: datetime | date | None = None

        self._stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT, vhomogeneous=False)
        presets_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if with_time:  # small gear in the corner instead of a full "Manage shortcuts…" line
            gear = Gtk.Button(icon_name="emblem-system-symbolic", halign=Gtk.Align.END,
                              tooltip_text=_("Manage shortcuts…"))
            gear.add_css_class("flat")
            gear.add_css_class("circular")
            gear.connect("clicked", lambda _b: (self._popover.popdown(),
                                                self.activate_action("app.preferences", None)))
            presets_page.append(gear)
        self._presets_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        presets_page.append(self._presets_box)
        self._stack.add_named(presets_page, "presets")

        custom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._calendar = Gtk.Calendar()
        custom.append(self._calendar)
        if with_time:
            time_box = Gtk.Box(spacing=4, halign=Gtk.Align.CENTER)
            self._hour = Gtk.SpinButton.new_with_range(0, 23, 1)
            self._minute = Gtk.SpinButton.new_with_range(0, 55, 5)
            for spin in (self._hour, self._minute):
                spin.set_orientation(Gtk.Orientation.VERTICAL)
                spin.set_wrap(True)
            time_box.append(self._hour)
            time_box.append(Gtk.Label(label=":"))
            time_box.append(self._minute)
            custom.append(time_box)
        buttons = Gtk.Box(spacing=8, homogeneous=True)
        back = Gtk.Button(label=_("Back"))
        back.connect("clicked", lambda _b: self._stack.set_visible_child_name("presets"))
        apply = Gtk.Button(label=_("Set"))
        apply.add_css_class("suggested-action")
        apply.connect("clicked", self._apply_custom)
        buttons.append(back)
        buttons.append(apply)
        custom.append(buttons)
        self._stack.add_named(custom, "custom")

        frame = Gtk.Box(margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        frame.append(self._stack)
        self._popover = Gtk.Popover(child=frame)
        self._popover.connect("show", lambda _p: self._build_presets())
        self._popover.set_parent(self)
        self.connect("activated", lambda _r: self._popover.popup())
        self.add_suffix(Gtk.Image.new_from_icon_name("pan-down-symbolic"))

    def _choice(self, label: str, detail: str, callback: Callable[[], None]) -> Gtk.Button:
        box = Gtk.Box(spacing=24)
        box.append(Gtk.Label(label=label, xalign=0, hexpand=True))
        hint = Gtk.Label(label=detail, xalign=1)
        hint.add_css_class("dim-label")
        box.append(hint)
        button = Gtk.Button(child=box)
        button.add_css_class("flat")
        button.connect("clicked", lambda _b: (self._popover.popdown(), callback()))
        return button

    def _build_presets(self) -> None:
        self._stack.set_visible_child_name("presets")
        while child := self._presets_box.get_first_child():
            self._presets_box.remove(child)
        now = datetime.now(self._zone)
        labels = preset_labels()
        if self._with_time:
            prefs = self._prefs()
            for preset in reminder_presets(now, prefs.get("times"), prefs.get("custom_presets")):
                moment = preset.moment
                hint = moment.strftime("%H:%M") if moment.date() == now.date() else \
                    f"{moment.strftime('%a')} {moment.strftime('%H:%M')}"
                label = preset.label or labels[preset.key]
                self._presets_box.append(self._choice(label, hint, lambda m=moment: self._on_change(m)))
        else:
            for key, day in due_presets(now.date()):
                self._presets_box.append(self._choice(labels[key], day.strftime("%a %d"),
                                                      lambda d=day: self._on_change(d)))
        self._presets_box.append(Gtk.Separator(margin_top=4, margin_bottom=4))
        pick = _("Pick a date and time…") if self._with_time else _("Pick a date…")
        self._presets_box.append(self._choice(pick, "", self._show_custom))
        if self._value is not None:
            remove = self._choice(_("Remove"), "", lambda: self._on_change(None))
            remove.add_css_class("error")
            self._presets_box.append(remove)


    def _show_custom(self) -> None:
        base = self._value or datetime.now(self._zone)
        day = base.date() if isinstance(base, datetime) else base
        self._calendar.select_day(_glib_date(day))
        if self._with_time:
            moment = self._value if isinstance(self._value, datetime) else datetime.now().replace(hour=9, minute=0)
            self._hour.set_value(moment.hour)
            self._minute.set_value(moment.minute - moment.minute % 5)
        self._popover.popup()
        self._stack.set_visible_child_name("custom")

    def _apply_custom(self, _button: Gtk.Button) -> None:
        self._popover.popdown()
        day = _py_date(self._calendar.get_date())
        if self._with_time:
            self._on_change(datetime(day.year, day.month, day.day, int(self._hour.get_value()),
                                     int(self._minute.get_value()), tzinfo=self._zone))
        else:
            self._on_change(day)

    def show_value(self, value: datetime | date | None) -> None:
        self._value = value
        if value is None:
            self.set_subtitle(_("None"))
            return
        today = datetime.now(self._zone).date()
        if isinstance(value, datetime):
            self.set_subtitle(f"{describe_day(value.date(), today)}, {value.strftime('%H:%M')}")
        else:
            self.set_subtitle(describe_day(value, today))


class TaskDetail(Gtk.Box):
    def __init__(self, engine: SyncEngine, zone: ZoneInfo, on_changed: Callable[[], None],
                 on_close: Callable[[], None], toast_undo: Callable[[str, Callable[[], None], Callable[[], None]], None],
                 prefs: Callable[[], dict]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.engine = engine
        self.zone = zone
        self._on_changed = on_changed
        self._toast_undo = toast_undo
        self.task_id: str | None = None
        self._snapshot = ""
        self._loading = False
        self._hidden_steps: set[str] = set()

        toolbar = Adw.ToolbarView(vexpand=True)
        header = Adw.HeaderBar()  # keeps the window buttons when the pane is open
        self._heading = Adw.WindowTitle()
        header.set_title_widget(self._heading)
        close = Gtk.Button(icon_name="go-next-symbolic", tooltip_text=_("Hide details"))
        close.connect("clicked", lambda _b: on_close())
        header.pack_start(close)
        toolbar.add_top_bar(header)
        page = Adw.PreferencesPage()
        toolbar.set_content(page)
        self.append(toolbar)

        main = Adw.PreferencesGroup()
        self._title = Adw.EntryRow(title=_("Title"), show_apply_button=True)
        self._title.connect("apply", self._apply_title)
        main.add(self._title)
        self._important = Adw.SwitchRow(title=_("Important"))
        self._important.connect("notify::active", self._toggle_important)
        main.add(self._important)
        page.add(main)

        self._steps_group = Adw.PreferencesGroup(title=_("Steps"))
        # hand-made rows: check box, text and ⋮ on one line, the "+" of the last row in the check box column
        self._steps_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._steps_list.add_css_class("boxed-list")
        self._steps_group.add(self._steps_list)
        self._step_rows: list[Gtk.Widget] = []
        self._new_step = Gtk.Entry(placeholder_text=_("Add a step"), hexpand=True, has_frame=False)
        self._new_step.connect("activate", self._add_step)
        self._new_step_row = self._step_line(Gtk.Image.new_from_icon_name("list-add-symbolic"), self._new_step, None)
        self._steps_list.append(self._new_step_row)
        page.add(self._steps_group)

        dates = Adw.PreferencesGroup(title=_("Dates"))
        self._reminder = WhenRow(_("Remind me"), "alarm-symbolic", True, zone, self._set_reminder, prefs)
        dates.add(self._reminder)
        self._due = WhenRow(_("Due date"), "x-office-calendar-symbolic", False, zone, self._set_due, prefs)
        dates.add(self._due)
        self._repeat = Adw.ComboRow(title=_("Repeat"))
        self._repeat.add_prefix(Gtk.Image.new_from_icon_name("media-playlist-repeat-symbolic"))
        self._repeat_kinds = list(REPEAT_KINDS) + ["custom"]
        labels = repeat_labels()
        self._repeat.set_model(Gtk.StringList.new([labels[kind] for kind in self._repeat_kinds]))
        self._repeat.connect("notify::selected", self._set_repeat)
        dates.add(self._repeat)
        page.add(dates)

        notes = Adw.PreferencesGroup()
        self._note = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10,
                                  left_margin=12, right_margin=12)
        self._note.add_css_class("card")
        self._note.set_size_request(-1, 90)
        self._note_hint = Gtk.Label(label=_("Add a note"), xalign=0, margin_start=14, margin_top=10, can_target=False,
                                    valign=Gtk.Align.START)
        self._note_hint.add_css_class("dim-label")
        self._note.get_buffer().connect("changed", lambda b: self._note_hint.set_visible(
            not b.get_text(b.get_start_iter(), b.get_end_iter(), False).strip()))
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", self._save_note)
        self._note.add_controller(focus)
        overlay = Gtk.Overlay(child=self._note)
        overlay.add_overlay(self._note_hint)
        notes.add(overlay)
        page.add(notes)

        footer = Adw.PreferencesGroup()
        footer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12)
        self._created = Gtk.Label()
        self._created.add_css_class("dim-label")
        self._created.add_css_class("caption")
        footer_box.append(self._created)
        delete = Gtk.Button(label=_("Delete task"), halign=Gtk.Align.CENTER)
        delete.add_css_class("destructive-action")
        delete.add_css_class("pill")
        delete.connect("clicked", self._confirm_delete)
        footer_box.append(delete)
        footer.add(footer_box)
        page.add(footer)

        self._files_group = Adw.PreferencesGroup(title=_("Files"))
        self._file_rows: list[Gtk.Widget] = []
        add_file = Adw.ButtonRow(title=_("Add a file"), start_icon_name="mail-attachment-symbolic")
        add_file.connect("activated", self._pick_file)
        self._add_file_row = add_file
        self._files_group.add(add_file)
        self._attachments: list[dict] = []

        # phone-like order, with the note high enough to be seen
        for group in (notes, self._steps_group, dates, self._files_group, footer):
            if group.get_parent() is not None:
                page.remove(group)
            page.add(group)
        self._page = page

    # --- loading --------------------------------------------------------------------------------------

    def show_task(self, task_id: str | None, focus_title: bool = False) -> None:
        changed = task_id != self.task_id
        self.task_id = task_id
        self._hidden_steps.clear()
        self.reload(force=True)
        if changed:
            self._page.scroll_to_top()  # a new task starts at its title, not where the previous one was scrolled
        if focus_title:
            self._title.grab_focus()

    def follow(self, renamed: dict[str, str]) -> None:
        """A task created offline got its server id: keep showing it."""
        if self.task_id in renamed:
            self.task_id = renamed[self.task_id]

    def reload(self, force: bool = False) -> bool:
        """Refresh from the cache. Returns False when the task no longer exists."""
        if not self.task_id:
            return False
        raw = self.engine.store.raw_task(self.task_id)
        if raw is None:
            return False
        snapshot = json.dumps(raw, sort_keys=True)
        if not force and snapshot == self._snapshot:
            return True
        if not force and (self._note.has_focus() or self._title.has_focus()):
            return True  # don't yank text from under the user's fingers; the next refresh catches up
        self._snapshot = snapshot
        self._loading = True
        try:
            self._fill(Task.from_graph(raw))
        finally:
            self._loading = False
        return True

    def _fill(self, task: Task) -> None:
        self._heading.set_title(task.title)
        self._title.set_text(task.title)
        self._important.set_active(task.importance == "high")

        for row in self._step_rows:
            self._steps_list.remove(row)
        self._step_rows = []
        hidden = {self.engine.renamed.get(sid, sid) for sid in self._hidden_steps}
        for step in task.steps:
            if step.id in hidden:
                continue
            check = Gtk.CheckButton(active=step.checked, tooltip_text=_("Done"))
            check.connect("toggled", self._check_step, step.id)
            text = Gtk.EditableLabel(text=step.title, hexpand=True, tooltip_text=_("Click to rename"))
            if step.checked:
                text.add_css_class("dim-label")
            text.connect("notify::editing", self._rename_step, step.id)
            menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=4, margin_bottom=4,
                           margin_start=4, margin_end=4)
            popover = Gtk.Popover(child=menu)
            for label, handler in ((_("Promote to task"), self._promote_step),
                                   (_("Delete step"), self._delete_step)):
                item = Gtk.Button(label=label)
                item.add_css_class("flat")
                item.get_child().set_xalign(0)
                item.connect("clicked", lambda _b, h=handler, sid=step.id, title=step.title, pop=popover:
                             (pop.popdown(), h(None, sid, title)))
                menu.append(item)
            more = Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER, popover=popover,
                                  tooltip_text=_("Step actions"))
            more.add_css_class("flat")
            row = self._step_line(check, text, more)
            self._steps_list.insert(row, len(self._step_rows))
            self._step_rows.append(row)

        self._due.show_value(local_due_date(task.due, self.zone))
        self._reminder.show_value(task.reminder.astimezone(self.zone) if task.reminder_on and task.reminder else None)
        self._repeat.set_selected(self._repeat_kinds.index(recurrence_kind(task.recurrence)))
        # the phone stores an "empty" note as a line break: show it as empty, so the placeholder shows
        self._note.get_buffer().set_text(task.note if task.note.strip() else "")
        self._created.set_label(self._created_text(task))
        kind = recurrence_kind(task.recurrence)
        self._repeat.set_subtitle(self._custom_text(task.recurrence) if kind == "custom" else "")
        if task.id != getattr(self, "_files_for", None):
            self._files_for = task.id
            self._attachments = []
            self._fill_files()
            self._load_files()

    def _created_text(self, task: Task) -> str:
        if not task.created:
            return ""
        age = datetime.now(self.zone) - task.created.astimezone(self.zone)
        minutes = int(age.total_seconds() // 60)
        if minutes < 1:
            return _("Created just now")
        if minutes < 60:
            return _("Created {n} min ago").format(n=minutes)
        if minutes < 24 * 60:
            return _("Created {n} h ago").format(n=minutes // 60)
        if age.days < 7:
            return _("Created {n} day(s) ago").format(n=age.days)
        return _("Created {day}").format(day=task.created.astimezone(self.zone).strftime("%d/%m/%Y"))

    def _custom_text(self, recurrence: dict | None) -> str:
        info = describe_recurrence(recurrence)
        if not info:
            return _("Set on another device")
        interval, unit, days = info
        units = {"day": _("day(s)"), "week": _("week(s)"), "month": _("month(s)"), "year": _("year(s)")}
        text = _("Every {n} {unit}").format(n=interval, unit=units[unit])
        if unit == "week" and days:
            names = [date(2026, 12, 7 + d).strftime("%a") for d in days]  # 07/12/2026 is a Monday
            text += " (" + ", ".join(names) + ")"
        return text

    # --- files (online only) --------------------------------------------------------------------------

    def _fill_files(self) -> None:
        for row in self._file_rows:
            self._files_group.remove(row)
        self._file_rows = []
        self._files_group.remove(self._add_file_row)
        for item in self._attachments:
            row = Adw.ActionRow(title=item["name"], subtitle=GLib.format_size(item.get("size", 0)), use_markup=False,
                                activatable=True)
            row.add_prefix(Gtk.Image.new_from_icon_name("text-x-generic-symbolic"))
            row.connect("activated", lambda _r, att=item: self._open_file(att))
            remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text=_("Delete file"))
            remove.add_css_class("flat")
            remove.connect("clicked", lambda _b, att=item: self._delete_file(att))
            row.add_suffix(remove)
            self._files_group.add(row)
            self._file_rows.append(row)
        self._files_group.add(self._add_file_row)

    def _online(self, work, done, failure: str) -> None:
        task_id = self.task_id

        def worker() -> None:
            try:
                result = work()
            except Exception as exc:  # offline or refused
                message = _("Files need a connection") if not isinstance(exc, GraphError) else str(exc.message)
                if isinstance(exc, GraphError) and exc.code == "attachmentTooLarge":
                    message = _("Files above 3 MB cannot be attached yet")
                GLib.idle_add(lambda: (self._toast(f"{failure} : {message}"), False)[1])
                return
            GLib.idle_add(lambda: (done(result) if self.task_id == task_id else None, False)[1])

        threading.Thread(target=worker, daemon=True).start()

    def _toast(self, text: str) -> None:
        root = self.get_root()
        if root is not None and hasattr(root, "toast"):
            root.toast(text)

    def _where(self) -> tuple[str, str] | None:
        if not self.task_id or self.task_id.startswith("local-"):
            return None
        list_id = self.engine.store.task_list_id(self.task_id)
        return (list_id, self.task_id) if list_id else None

    def _load_files(self) -> None:
        where = self._where()
        raw = self.engine.store.raw_task(self.task_id) if self.task_id else None
        if not where or not (raw or {}).get("hasAttachments"):
            return

        def done(items) -> None:
            self._attachments = items
            self._fill_files()

        self._online(lambda: self.engine.client.attachments(*where), done, _("Could not load files"))

    def _pick_file(self, _row) -> None:
        if not self._where():
            self._toast(_("Wait for the task to be synced first"))
            return
        dialog = Gtk.FileDialog(title=_("Add a file"))
        dialog.open(self.get_root(), None, self._file_picked)

    def _file_picked(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return  # cancelled
        where = self._where()
        if not gfile or not where:
            return
        path = gfile.get_path()
        name = gfile.get_basename()

        def work():
            content = open(path, "rb").read()
            kind, _uncertain = Gio.content_type_guess(name, content[:4096])
            mime = Gio.content_type_get_mime_type(kind) or "application/octet-stream"
            return self.engine.client.add_attachment(*where, name, content, mime)

        def done(_item) -> None:
            raw = self.engine.store.raw_task(where[1]) or {}
            raw["hasAttachments"] = True
            self.engine.store.put_task(where[0], raw)
            self._toast(_("File added"))
            self._load_files()
            self._on_changed()

        self._online(work, done, _("Could not add the file"))

    def _open_file(self, item: dict) -> None:
        where = self._where()
        if not where:
            return
        target = attachment_path(default_paths().files_cache, item["id"], item.get("name", ""))

        def work():
            write_private(target, self.engine.client.download_attachment(*where, item["id"]))
            return target

        def done(path) -> None:
            Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(self.get_root(), None, None)

        self._online(work, done, _("Could not open the file"))

    def _delete_file(self, item: dict) -> None:
        where = self._where()
        if not where:
            return

        def done(_r) -> None:
            self._attachments = [a for a in self._attachments if a["id"] != item["id"]]
            raw = self.engine.store.raw_task(where[1]) or {}
            raw["hasAttachments"] = bool(self._attachments)
            self.engine.store.put_task(where[0], raw)
            self._fill_files()
            self._on_changed()

        self._online(lambda: self.engine.client.delete_attachment(*where, item["id"]), done,
                     _("Could not delete the file"))

    # --- edits ----------------------------------------------------------------------------------------

    def _edit(self, patch: dict) -> None:
        if self._loading or not self.task_id:
            return
        self.engine.update_task(self.task_id, patch)
        self._on_changed()
        self.reload()

    def _apply_title(self, row: Adw.EntryRow) -> None:
        title = row.get_text().strip()
        if title:
            self._edit({"title": title})

    def _toggle_important(self, row: Adw.SwitchRow, _pspec) -> None:
        self._edit({"importance": "high" if row.get_active() else "normal"})

    def _set_due(self, day: date | None) -> None:
        patch = due_payload(day)
        raw = self.engine.store.raw_task(self.task_id) if self.task_id else None
        if day is None and raw and raw.get("recurrence"):
            patch["recurrence"] = None  # a repeat needs a due date
        self._edit(patch)

    def _set_reminder(self, moment: datetime | None) -> None:
        self._edit(reminder_payload(moment))

    def _set_repeat(self, row: Adw.ComboRow, _pspec) -> None:
        kind = self._repeat_kinds[row.get_selected()]
        if self._loading or not self.task_id:
            return
        if kind == "custom":
            self._custom_repeat_dialog()
            return
        task = Task.from_graph(self.engine.store.raw_task(self.task_id) or {"id": self.task_id})
        due = local_due_date(task.due, self.zone)
        patch: dict = {}
        if kind != "none" and due is None:
            due = datetime.now(self.zone).date()
            patch.update(due_payload(due))
        patch["recurrence"] = make_recurrence(kind, due) if kind != "none" else None
        self._edit(patch)

    def _custom_repeat_dialog(self) -> None:
        task = Task.from_graph(self.engine.store.raw_task(self.task_id) or {"id": self.task_id})
        interval, unit, days = describe_recurrence(task.recurrence) or (1, "week", [])
        due = local_due_date(task.due, self.zone) or datetime.now(self.zone).date()
        if not days:
            days = [due.weekday()]

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        line = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        line.append(Gtk.Label(label=_("Every")))
        spin = Gtk.SpinButton.new_with_range(1, 99, 1)
        spin.set_value(interval)
        line.append(spin)
        units = ["day", "week", "month", "year"]
        unit_names = [_("day(s)"), _("week(s)"), _("month(s)"), _("year(s)")]
        dropdown = Gtk.DropDown.new_from_strings(unit_names)
        dropdown.set_selected(units.index(unit))
        line.append(dropdown)
        box.append(line)
        day_box = Gtk.Box(spacing=4, halign=Gtk.Align.CENTER)
        toggles = []
        for d in range(7):
            toggle = Gtk.ToggleButton(label=date(2026, 12, 7 + d).strftime("%a")[:2], active=d in days)
            toggle.add_css_class("circular")
            toggles.append(toggle)
            day_box.append(toggle)
        box.append(day_box)
        day_box.set_visible(units[dropdown.get_selected()] == "week")
        dropdown.connect("notify::selected", lambda dd, _p: day_box.set_visible(units[dd.get_selected()] == "week"))

        dialog = Adw.AlertDialog(heading=_("Repeat"))
        dialog.set_extra_child(box)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("ok", _("Set"))
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def on_response(_dialog, response: str) -> None:
            if response != "ok":
                self.reload(force=True)  # put the combo back
                return
            chosen = [d for d, toggle in enumerate(toggles) if toggle.get_active()]
            patch: dict = {}
            if task.due is None:
                patch.update(due_payload(due))
            patch["recurrence"] = make_custom_recurrence(int(spin.get_value()), units[dropdown.get_selected()],
                                                         due, chosen)
            self._edit(patch)

        dialog.connect("response", on_response)
        dialog.present(self.get_root())

    def _save_note(self, _controller) -> None:
        if not self.task_id:
            return
        buffer = self._note.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        raw = self.engine.store.raw_task(self.task_id) or {}
        stored = (raw.get("body") or {}).get("content", "")
        if text.strip() != stored.strip() or (text.strip() and text != stored):
            self._edit({"body": {"content": text, "contentType": "text"}})

    def _add_step(self, row: Gtk.Entry) -> None:
        title = row.get_text().strip()
        if title and self.task_id:
            self.engine.add_step(self.task_id, title)
            row.set_text("")
            self._on_changed()
            self.reload()
            row.grab_focus()

    @staticmethod
    def _step_line(lead: Gtk.Widget, body: Gtk.Widget, tail: Gtk.Widget | None) -> Gtk.ListBoxRow:
        box = Gtk.Box(spacing=12, margin_start=12, margin_end=6, height_request=48)
        holder = Gtk.Box(width_request=24, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        lead.set_halign(Gtk.Align.CENTER)
        lead.set_valign(Gtk.Align.CENTER)
        holder.append(lead)
        box.append(holder)
        body.set_valign(Gtk.Align.CENTER)
        box.append(body)
        if tail is not None:
            box.append(tail)
        return Gtk.ListBoxRow(child=box, activatable=False)

    def _rename_step(self, label: Gtk.EditableLabel, _pspec, step_id: str) -> None:
        if label.get_editing():
            return  # wait until editing ends
        title = label.get_text().strip()
        raw = self.engine.store.raw_task(self.task_id) if self.task_id else None
        current = next((i.get("displayName") for i in (raw or {}).get("checklistItems", []) if i["id"] == step_id), None)
        if title and title != current and self.task_id:
            self.engine.rename_step(self.task_id, step_id, title)
            self._on_changed()

    def _check_step(self, button: Gtk.CheckButton, step_id: str) -> None:
        if not self._loading and self.task_id:
            self.engine.check_step(self.task_id, step_id, button.get_active())
            self._on_changed()
            self._snapshot = json.dumps(self.engine.store.raw_task(self.task_id), sort_keys=True)

    def _promote_step(self, _button, step_id: str, title: str) -> None:
        """Turn a step into a task of the same list (the step goes away)."""
        if not self.task_id:
            return
        list_id = self.engine.store.task_list_id(self.task_id)
        self.engine.add_task(list_id, {"title": title})
        self.engine.delete_step(self.task_id, step_id)
        self._on_changed()
        self.reload(force=True)
        self._toast(_("“{title}” is now a task").format(title=title))

    def _delete_step(self, _button: Gtk.Button, step_id: str, title: str) -> None:
        """Hide at once, delete for real when the undo toast goes away."""
        task_id = self.task_id
        if not task_id:
            return
        self._hidden_steps.add(step_id)
        self.reload(force=True)

        def undo() -> None:
            self._hidden_steps.discard(step_id)
            if self.task_id == task_id:
                self.reload(force=True)

        def commit() -> None:
            self._hidden_steps.discard(step_id)
            if self.engine.store.raw_task(task_id):
                self.engine.delete_step(task_id, step_id)
                self._on_changed()

        self._toast_undo(_("Step “{title}” deleted").format(title=title), undo, commit)

    def _confirm_delete(self, _button: Gtk.Button) -> None:
        if not self.task_id:
            return
        dialog = Adw.AlertDialog(heading=_("Delete this task?"), body=_("It will be deleted on all your devices."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", self._on_delete_response)
        dialog.present(self.get_root())

    def _on_delete_response(self, _dialog: Adw.AlertDialog, response: str) -> None:
        if response == "delete" and self.task_id:
            self.engine.delete_task(self.task_id)
            self.task_id = None
            self._on_changed()
