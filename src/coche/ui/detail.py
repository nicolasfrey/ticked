"""Task detail pane: title, steps, due date, reminder, repeat, importance, note, delete."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime
from gettext import gettext as _
from zoneinfo import ZoneInfo

from gi.repository import Adw, GLib, Gtk

from ..models import (
    REPEAT_KINDS,
    Task,
    due_payload,
    local_due_date,
    make_recurrence,
    recurrence_kind,
    reminder_payload,
)
from ..sync import SyncEngine

REPEAT_LABELS = {
    "none": _("Never"),
    "daily": _("Every day"),
    "weekly": _("Every week"),
    "monthly": _("Every month"),
    "yearly": _("Every year"),
    "custom": _("Custom (set on another device)"),
}


def _glib_date(day: date) -> GLib.DateTime:
    return GLib.DateTime.new_local(day.year, day.month, day.day, 0, 0, 0)


def _py_date(value: GLib.DateTime) -> date:
    return date(value.get_year(), value.get_month(), value.get_day_of_month())


class DatePickerRow(Adw.ActionRow):
    """A row with a calendar popover; optionally an hour/minute picker (reminder)."""

    def __init__(self, title: str, icon: str, with_time: bool, on_change: Callable[[datetime | date | None], None]):
        super().__init__(title=title, use_markup=False)
        self.add_prefix(Gtk.Image.new_from_icon_name(icon))
        self._with_time = with_time
        self._on_change = on_change

        self._calendar = Gtk.Calendar()
        popover_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8,
                              margin_start=8, margin_end=8)
        popover_box.append(self._calendar)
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
            popover_box.append(time_box)
        buttons = Gtk.Box(spacing=8, homogeneous=True)
        clear = Gtk.Button(label=_("Remove"))
        clear.connect("clicked", self._clear)
        apply = Gtk.Button(label=_("Set"))
        apply.add_css_class("suggested-action")
        apply.connect("clicked", self._apply)
        buttons.append(clear)
        buttons.append(apply)
        popover_box.append(buttons)
        self._popover = Gtk.Popover(child=popover_box)

        self._button = Gtk.MenuButton(popover=self._popover, valign=Gtk.Align.CENTER, icon_name="document-edit-symbolic")
        self._button.add_css_class("flat")
        self.add_suffix(self._button)
        self.set_activatable_widget(self._button)

    def show_value(self, text: str, initial: datetime | date | None) -> None:
        self.set_subtitle(text)
        base = initial or datetime.now()
        day = base.date() if isinstance(base, datetime) else base
        self._calendar.select_day(_glib_date(day))
        if self._with_time:
            moment = initial if isinstance(initial, datetime) else datetime.now().replace(hour=9, minute=0)
            self._hour.set_value(moment.hour)
            self._minute.set_value(moment.minute - moment.minute % 5)

    def _clear(self, _button: Gtk.Button) -> None:
        self._popover.popdown()
        self._on_change(None)

    def _apply(self, _button: Gtk.Button) -> None:
        self._popover.popdown()
        day = _py_date(self._calendar.get_date())
        if self._with_time:
            self._on_change(datetime(day.year, day.month, day.day, int(self._hour.get_value()),
                                     int(self._minute.get_value())))
        else:
            self._on_change(day)


class TaskDetail(Gtk.Box):
    def __init__(self, engine: SyncEngine, zone: ZoneInfo, on_changed: Callable[[], None],
                 on_close: Callable[[], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.engine = engine
        self.zone = zone
        self._on_changed = on_changed
        self.task_id: str | None = None
        self._snapshot = ""
        self._loading = False

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_title=False)
        close = Gtk.Button(icon_name="window-close-symbolic", tooltip_text=_("Close"))
        close.connect("clicked", lambda _b: on_close())
        header.pack_end(close)
        delete = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=_("Delete task"))
        delete.connect("clicked", self._confirm_delete)
        header.pack_start(delete)
        toolbar.add_top_bar(header)

        page = Adw.PreferencesPage()
        toolbar.set_content(page)
        self.append(toolbar)
        toolbar.set_vexpand(True)

        main = Adw.PreferencesGroup()
        self._title = Adw.EntryRow(title=_("Title"), show_apply_button=True)
        self._title.connect("apply", self._apply_title)
        main.add(self._title)
        self._important = Adw.SwitchRow(title=_("Important"))
        self._important.connect("notify::active", self._toggle_important)
        main.add(self._important)
        page.add(main)

        self._steps_group = Adw.PreferencesGroup(title=_("Steps"))
        self._step_rows: list[Gtk.Widget] = []
        self._new_step = Adw.EntryRow(title=_("Add a step"))
        self._new_step.connect("entry-activated", self._add_step)
        self._steps_group.add(self._new_step)
        page.add(self._steps_group)

        dates = Adw.PreferencesGroup(title=_("Dates"))
        self._due = DatePickerRow(_("Due"), "x-office-calendar-symbolic", False, self._set_due)
        dates.add(self._due)
        self._reminder = DatePickerRow(_("Remind me"), "alarm-symbolic", True, self._set_reminder)
        dates.add(self._reminder)
        self._repeat = Adw.ComboRow(title=_("Repeat"))
        self._repeat_kinds = list(REPEAT_KINDS) + ["custom"]
        self._repeat.set_model(Gtk.StringList.new([REPEAT_LABELS[kind] for kind in self._repeat_kinds]))
        self._repeat.connect("notify::selected", self._set_repeat)
        dates.add(self._repeat)
        page.add(dates)

        notes = Adw.PreferencesGroup(title=_("Note"))
        self._note = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                                  left_margin=8, right_margin=8)
        self._note.add_css_class("card")
        self._note.set_size_request(-1, 120)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", self._save_note)
        self._note.add_controller(focus)
        notes.add(self._note)
        page.add(notes)

    # --- loading --------------------------------------------------------------------------------------

    def show_task(self, task_id: str | None) -> None:
        self.task_id = task_id
        self.reload(force=True)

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
            return True  # don't yank text from under the user's fingers; next refresh will catch up
        self._snapshot = snapshot
        task = Task.from_graph(raw)
        self._loading = True
        try:
            self._fill(task)
        finally:
            self._loading = False
        return True

    def _fill(self, task: Task) -> None:
        self._title.set_text(task.title)
        self._important.set_active(task.importance == "high")

        for row in self._step_rows:
            self._steps_group.remove(row)
        self._step_rows = []
        self._steps_group.remove(self._new_step)
        for step in task.steps:
            row = Adw.ActionRow(title=step.title, use_markup=False)
            check = Gtk.CheckButton(active=step.checked, valign=Gtk.Align.CENTER)
            check.connect("toggled", self._check_step, step.id)
            row.add_prefix(check)
            row.set_activatable_widget(check)
            remove = Gtk.Button(icon_name="list-remove-symbolic", valign=Gtk.Align.CENTER, tooltip_text=_("Remove step"))
            remove.add_css_class("flat")
            remove.connect("clicked", self._delete_step, step.id)
            row.add_suffix(remove)
            self._steps_group.add(row)
            self._step_rows.append(row)
        self._steps_group.add(self._new_step)

        due = local_due_date(task.due, self.zone)
        self._due.show_value(due.strftime("%A %d %B %Y") if due else _("None"), due)
        reminder = task.reminder.astimezone(self.zone) if task.reminder_on and task.reminder else None
        self._reminder.show_value(reminder.strftime("%A %d %B %Y, %H:%M") if reminder else _("None"),
                                  reminder.replace(tzinfo=None) if reminder else None)
        self._repeat.set_selected(self._repeat_kinds.index(recurrence_kind(task.recurrence)))
        self._note.get_buffer().set_text(task.note)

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
        patch = due_payload(day, self.zone)
        raw = self.engine.store.raw_task(self.task_id) if self.task_id else None
        if day is None and raw and raw.get("recurrence"):
            patch["recurrence"] = None  # To Do refuses a repeat without a due date
        self._edit(patch)

    def _set_reminder(self, moment: datetime | None) -> None:
        self._edit(reminder_payload(moment.replace(tzinfo=self.zone) if moment else None))

    def _set_repeat(self, row: Adw.ComboRow, _pspec) -> None:
        kind = self._repeat_kinds[row.get_selected()]
        if self._loading or kind == "custom" or not self.task_id:
            return
        raw = self.engine.store.raw_task(self.task_id) or {}
        task = Task.from_graph(raw)
        due = local_due_date(task.due, self.zone)
        patch: dict = {}
        if kind != "none" and due is None:
            due = datetime.now(self.zone).date()
            patch.update(due_payload(due, self.zone))
        patch["recurrence"] = make_recurrence(kind, due) if kind != "none" else None
        self._edit(patch)

    def _save_note(self, _controller) -> None:
        if not self.task_id:
            return
        buffer = self._note.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        raw = self.engine.store.raw_task(self.task_id) or {}
        if text != (raw.get("body") or {}).get("content", ""):
            self._edit({"body": {"content": text, "contentType": "text"}})

    def _add_step(self, row: Adw.EntryRow) -> None:
        title = row.get_text().strip()
        if title and self.task_id:
            self.engine.add_step(self.task_id, title)
            row.set_text("")
            self._on_changed()
            self.reload()
            row.grab_focus()

    def _check_step(self, button: Gtk.CheckButton, step_id: str) -> None:
        if not self._loading and self.task_id:
            self.engine.check_step(self.task_id, step_id, button.get_active())
            self._on_changed()
            self._snapshot = json.dumps(self.engine.store.raw_task(self.task_id), sort_keys=True)

    def _delete_step(self, _button: Gtk.Button, step_id: str) -> None:
        if self.task_id:
            self.engine.delete_step(self.task_id, step_id)
            self._on_changed()
            self.reload()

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
