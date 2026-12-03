# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Task detail pane: title, importance, steps, due date, reminder, repeat, note, delete."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from zoneinfo import ZoneInfo

from gi.repository import Adw, Gtk

from ..i18n import _
from ..models import REPEAT_KINDS, Task, describe_recurrence, local_due_date, recurrence_kind
from ..tasks import TaskService
from .files_section import FilesSection
from .when_row import WhenRow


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


class TaskDetail(Gtk.Box):
    def __init__(
        self,
        tasks: TaskService | None,
        zone: ZoneInfo,
        on_changed: Callable[[], None],
        on_close: Callable[[], None],
        toast_undo: Callable[[str, Callable[[], None], Callable[[], None]], None],
        prefs: Callable[[], dict],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.tasks = tasks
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
        self._note = Gtk.TextView(
            wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10, left_margin=12, right_margin=12
        )
        self._note.add_css_class("card")
        self._note.set_size_request(-1, 90)
        self._note_hint = Gtk.Label(
            label=_("Add a note"), xalign=0, margin_start=14, margin_top=10, can_target=False, valign=Gtk.Align.START
        )
        self._note_hint.add_css_class("dim-label")
        self._note.get_buffer().connect(
            "changed",
            lambda b: self._note_hint.set_visible(not b.get_text(b.get_start_iter(), b.get_end_iter(), False).strip()),
        )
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

        self._files = FilesSection(self._on_changed, self._toast)

        # phone-like order, with the note high enough to be seen
        for group in (notes, self._steps_group, dates, self._files, footer):
            if group.get_parent() is not None:
                page.remove(group)
            page.add(group)
        self._page = page

    # --- loading --------------------------------------------------------------------------------------

    def show_task(self, task_id: str | None, focus_title: bool = False) -> None:
        changed = task_id != self.task_id
        if changed:
            self.save_pending()  # the note of the task being left, typed but not yet saved
        self.task_id = task_id
        self._hidden_steps.clear()
        self.reload(force=True)
        if changed:
            self._page.scroll_to_top()  # a new task starts at its title, not where the previous one was scrolled
        if focus_title:
            self._title.grab_focus()

    def follow(self) -> None:
        """A task created offline got its server id: keep showing it."""
        if self.task_id:
            self.task_id = self.tasks.current_id(self.task_id)

    def reload(self, force: bool = False) -> bool:
        """Refresh from the cache. Returns False when the task no longer exists."""
        if not self.task_id:
            return False
        snapshot = self.tasks.snapshot(self.task_id)
        task = self.tasks.task(self.task_id)
        if snapshot is None or task is None:
            return False
        if not force and snapshot == self._snapshot:
            return True
        if not force and (self._note.has_focus() or self._title.has_focus()):
            return True  # don't yank text from under the user's fingers; the next refresh catches up
        self._snapshot = snapshot
        self._loading = True
        try:
            self._fill(task)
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
        hidden = {self.tasks.current_id(sid) for sid in self._hidden_steps}
        for step in task.steps:
            if step.id in hidden:
                continue
            check = Gtk.CheckButton(active=step.checked, tooltip_text=_("Done"))
            check.connect("toggled", self._check_step, step.id)
            text = Gtk.EditableLabel(text=step.title, hexpand=True, tooltip_text=_("Click to rename"))
            if step.checked:
                text.add_css_class("dim-label")
            text.connect("notify::editing", self._rename_step, step.id)
            menu = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, margin_top=4, margin_bottom=4, margin_start=4, margin_end=4
            )
            popover = Gtk.Popover(child=menu)
            for label, handler in ((_("Promote to task"), self._promote_step), (_("Delete step"), self._delete_step)):
                item = Gtk.Button(label=label)
                item.add_css_class("flat")
                item.get_child().set_xalign(0)
                item.connect(
                    "clicked",
                    lambda _b, h=handler, sid=step.id, title=step.title, pop=popover: (
                        pop.popdown(),
                        h(None, sid, title),
                    ),
                )
                menu.append(item)
            more = Gtk.MenuButton(
                icon_name="view-more-symbolic", valign=Gtk.Align.CENTER, popover=popover, tooltip_text=_("Step actions")
            )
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
        self._files.show(self.tasks, task.id)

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

    def _toast(self, text: str) -> None:
        root = self.get_root()
        if root is not None and hasattr(root, "toast"):
            root.toast(text)

    # --- edits ----------------------------------------------------------------------------------------

    def _apply(self, change: Callable[[str], object]) -> None:
        """Run one change through the task service, then refresh."""
        if self._loading or not self.task_id:
            return
        change(self.task_id)
        self._on_changed()
        self.reload()

    def _today(self) -> date:
        return datetime.now(self.zone).date()

    def _apply_title(self, row: Adw.EntryRow) -> None:
        self._apply(lambda tid: self.tasks.set_title(tid, row.get_text()))

    def _toggle_important(self, row: Adw.SwitchRow, _pspec) -> None:
        self._apply(lambda tid: self.tasks.set_important(tid, row.get_active()))

    def _set_due(self, day: date | None) -> None:
        self._apply(lambda tid: self.tasks.set_due(tid, day))

    def _set_reminder(self, moment: datetime | None) -> None:
        self._apply(lambda tid: self.tasks.set_reminder(tid, moment))

    def _set_repeat(self, row: Adw.ComboRow, _pspec) -> None:
        kind = self._repeat_kinds[row.get_selected()]
        if self._loading or not self.task_id:
            return
        if kind == "custom":
            self._custom_repeat_dialog()
            return
        self._apply(lambda tid: self.tasks.set_repeat(tid, kind, self._today()))

    def _custom_repeat_dialog(self) -> None:
        task = self.tasks.task(self.task_id)
        if task is None:
            return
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
            self._apply(
                lambda tid: self.tasks.set_custom_repeat(
                    tid, int(spin.get_value()), units[dropdown.get_selected()], chosen, self._today()
                )
            )

        dialog.connect("response", on_response)
        dialog.present(self.get_root())

    def save_pending(self) -> None:
        """Save what is typed but not saved yet (the note saves when it loses the focus)."""
        if self.task_id and not self._loading:
            self._save_note(None)

    def _save_note(self, _controller) -> None:
        if not self.task_id:
            return
        buffer = self._note.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        if self.tasks.set_note(self.task_id, text):
            self._on_changed()

    def _add_step(self, row: Gtk.Entry) -> None:
        title = row.get_text().strip()
        if title and self.task_id:
            self.tasks.add_step(self.task_id, title)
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
        if self.task_id and self.tasks.rename_step(self.task_id, step_id, label.get_text()):
            self._on_changed()

    def _check_step(self, button: Gtk.CheckButton, step_id: str) -> None:
        if not self._loading and self.task_id:
            self.tasks.check_step(self.task_id, step_id, button.get_active())
            self._on_changed()
            self._snapshot = self.tasks.snapshot(self.task_id) or ""

    def _promote_step(self, _button, step_id: str, title: str) -> None:
        """Turn a step into a task of the same list (the step goes away)."""
        if not self.task_id:
            return
        self.tasks.promote_step(self.task_id, step_id, title)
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
            if self.tasks.task(task_id):
                self.tasks.delete_step(task_id, step_id)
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
            self.tasks.delete(self.task_id)
            self.task_id = None
            self._on_changed()
