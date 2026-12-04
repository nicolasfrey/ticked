# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The "Files" part of the task detail: list, open, add and delete attachments (they need the network)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from ..i18n import _
from ..ports import ProviderError, ProviderOffline
from ..store import is_local
from ..tasks import FileTooLarge, TaskService
from .background import describe_error, run_in_background


class FilesSection(Adw.PreferencesGroup):
    def __init__(self, on_changed: Callable[[], None], toast: Callable[[str], None]) -> None:
        super().__init__(title=_("Files"))
        self._on_changed = on_changed
        self._toast_cb = toast
        self.tasks: TaskService | None = None
        self.task_id: str | None = None
        self._attachments: list[dict] = []
        self._file_rows: list[Gtk.Widget] = []
        self._add_file_row = Adw.ButtonRow(title=_("Add a file"), start_icon_name="mail-attachment-symbolic")
        self._add_file_row.connect("activated", self._pick_file)
        self.add(self._add_file_row)

    def show(self, tasks: TaskService, task_id: str) -> None:
        """Show the files of ``task_id``; reloads only when the task changes."""
        if tasks is self.tasks and task_id == self.task_id:
            return
        self.tasks, self.task_id = tasks, task_id
        self._attachments = []
        self._fill_files()
        self._load_files()

    def _fill_files(self) -> None:
        for row in self._file_rows:
            self.remove(row)
        self._file_rows = []
        self.remove(self._add_file_row)
        for item in self._attachments:
            row = Adw.ActionRow(
                title=item["name"], subtitle=GLib.format_size(item.get("size", 0)), use_markup=False, activatable=True
            )
            row.add_prefix(Gtk.Image.new_from_icon_name("text-x-generic-symbolic"))
            row.connect("activated", lambda _r, att=item: self._open_file(att))
            remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text=_("Delete file"))
            remove.add_css_class("flat")
            remove.connect("clicked", lambda _b, att=item: self._delete_file(att))
            row.add_suffix(remove)
            self.add(row)
            self._file_rows.append(row)
        self.add(self._add_file_row)

    def _online(self, work, done, failure: str) -> None:
        """Files need the server: run off the GTK thread; drop the result if another task is shown by then."""
        task_id = self.task_id

        def failed(exc: BaseException) -> None:
            if isinstance(exc, FileTooLarge) or (isinstance(exc, ProviderError) and exc.code == "attachmentTooLarge"):
                message = _("Files above 3 MB cannot be attached yet")
            elif isinstance(exc, ProviderOffline):
                message = _("Files need a connection")
            else:
                message = describe_error(exc)
            self._toast_cb(f"{failure} : {message}")

        run_in_background(work, lambda result: done(result) if self.task_id == task_id else None, failed)

    def _load_files(self) -> None:
        task_id = self.task_id
        if not task_id or not self.tasks.has_files(task_id):
            return

        def done(items) -> None:
            self._attachments = items
            self._fill_files()

        self._online(lambda: self.tasks.files(task_id), done, _("Could not load files"))

    def _pick_file(self, _row) -> None:
        if not self.task_id or is_local(self.tasks.current_id(self.task_id)):
            self._toast_cb(_("Wait for the task to be synced first"))
            return
        dialog = Gtk.FileDialog(title=_("Add a file"))
        dialog.open(self.get_root(), None, self._file_picked)

    def _file_picked(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return  # cancelled
        task_id = self.task_id
        if not gfile or not gfile.get_path() or not task_id:
            return
        path = Path(gfile.get_path())

        def done(_item) -> None:
            self._toast_cb(_("File added"))
            self._load_files()
            self._on_changed()

        self._online(lambda: self.tasks.add_file(task_id, path), done, _("Could not add the file"))

    def _open_file(self, item: dict) -> None:
        task_id = self.task_id
        if not task_id:
            return

        def done(path) -> None:
            Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(self.get_root(), None, None)

        self._online(lambda: self.tasks.download_file(task_id, item), done, _("Could not open the file"))

    def _delete_file(self, item: dict) -> None:
        task_id = self.task_id
        if not task_id:
            return
        remaining = len([a for a in self._attachments if a["id"] != item["id"]])

        def done(_r) -> None:
            self._attachments = [a for a in self._attachments if a["id"] != item["id"]]
            self._fill_files()
            self._on_changed()

        self._online(
            lambda: self.tasks.delete_file(task_id, item["id"], remaining=remaining),
            done,
            _("Could not delete the file"),
        )
