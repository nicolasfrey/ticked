"""Task detail pane: title, importance, steps, due date, reminder, repeat, note, delete."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime
from ..i18n import _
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
from ..when import due_presets, reminder_presets
from .rows import describe_day


def repeat_labels() -> dict[str, str]:
    return {
        "none": _("Never"),
        "daily": _("Every day"),
        "weekly": _("Every week"),
        "monthly": _("Every month"),
        "yearly": _("Every year"),
        "custom": _("Custom (set on another device)"),
    }


def preset_labels() -> dict[str, str]:
    return {
        "in-1h": _("In 1 hour"),
        "in-3h": _("In 3 hours"),
        "noon": _("At noon"),
        "afternoon": _("This afternoon"),
        "evening": _("Tonight"),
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
        self._presets_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._stack.add_named(self._presets_box, "presets")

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
        if self._with_time:
            manage = self._choice(_("Manage shortcuts…"), "",
                                  lambda: self.activate_action("app.preferences", None))
            manage.add_css_class("dim-label")
            self._presets_box.append(manage)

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
        header = Adw.HeaderBar(show_title=False, show_end_title_buttons=False)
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
        self._step_rows: list[Gtk.Widget] = []
        self._new_step = Adw.EntryRow(title=_("Add a step"))
        self._new_step.add_prefix(Gtk.Image.new_from_icon_name("list-add-symbolic"))
        self._new_step.connect("entry-activated", self._add_step)
        self._steps_group.add(self._new_step)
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

        notes = Adw.PreferencesGroup(title=_("Note"))
        self._note = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10,
                                  left_margin=10, right_margin=10)
        self._note.add_css_class("card")
        self._note.set_size_request(-1, 120)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", self._save_note)
        self._note.add_controller(focus)
        notes.add(self._note)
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

    # --- loading --------------------------------------------------------------------------------------

    def show_task(self, task_id: str | None, focus_title: bool = False) -> None:
        self.task_id = task_id
        self._hidden_steps.clear()
        self.reload(force=True)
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
        self._title.set_text(task.title)
        self._important.set_active(task.importance == "high")

        for row in self._step_rows:
            self._steps_group.remove(row)
        self._step_rows = []
        self._steps_group.remove(self._new_step)
        for step in task.steps:
            if step.id in self._hidden_steps:
                continue
            row = Adw.EntryRow(text=step.title, show_apply_button=True)
            check = Gtk.CheckButton(active=step.checked, valign=Gtk.Align.CENTER, tooltip_text=_("Done"))
            check.connect("toggled", self._check_step, step.id)
            row.add_prefix(check)
            remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                tooltip_text=_("Delete step"))
            remove.add_css_class("flat")
            remove.connect("clicked", self._delete_step, step.id, step.title)
            row.add_suffix(remove)
            row.connect("apply", self._rename_step, step.id)
            self._steps_group.add(row)
            self._step_rows.append(row)
        self._steps_group.add(self._new_step)

        self._due.show_value(local_due_date(task.due, self.zone))
        self._reminder.show_value(task.reminder.astimezone(self.zone) if task.reminder_on and task.reminder else None)
        self._repeat.set_selected(self._repeat_kinds.index(recurrence_kind(task.recurrence)))
        self._note.get_buffer().set_text(task.note)
        created = task.created.astimezone(self.zone) if task.created else None
        self._created.set_label(_("Created {day}").format(day=created.strftime("%d/%m/%Y")) if created else "")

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
        if self._loading or kind == "custom" or not self.task_id:
            return
        task = Task.from_graph(self.engine.store.raw_task(self.task_id) or {"id": self.task_id})
        due = local_due_date(task.due, self.zone)
        patch: dict = {}
        if kind != "none" and due is None:
            due = datetime.now(self.zone).date()
            patch.update(due_payload(due))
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

    def _rename_step(self, row: Adw.EntryRow, step_id: str) -> None:
        title = row.get_text().strip()
        if title and self.task_id:
            self.engine.rename_step(self.task_id, step_id, title)
            self._on_changed()

    def _check_step(self, button: Gtk.CheckButton, step_id: str) -> None:
        if not self._loading and self.task_id:
            self.engine.check_step(self.task_id, step_id, button.get_active())
            self._on_changed()
            self._snapshot = json.dumps(self.engine.store.raw_task(self.task_id), sort_keys=True)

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
