# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Suggests list names under the quick-add entry while a "#list" tag is typed."""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Gdk, GLib, Gtk

from ..when import ListTag, complete_tag, list_tag_at, lists_matching

MAX_SUGGESTIONS = 8


class ListCompletion:
    """Up/Down pick a list, Tab or Enter takes it, Escape closes; the focus never leaves the entry."""

    def __init__(self, entry: Gtk.Entry, lists: Callable[[], dict[str, str]]) -> None:
        self._entry = entry
        self._lists = lists
        self._tag: ListTag | None = None
        self._names: list[str] = []
        self._dismissed_at: tuple[str, int] | None = None  # Escape: stay closed until the text changes

        self._box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, can_focus=False)
        self._box.add_css_class("navigation-sidebar")
        self._box.connect("row-activated", lambda _b, row: self._take(row.get_index()))
        self._popover = Gtk.Popover(
            child=self._box, autohide=False, has_arrow=False, can_focus=False, position=Gtk.PositionType.BOTTOM
        )
        self._popover.set_parent(entry)
        entry.connect("destroy", lambda _e: self._popover.unparent())

        entry.connect("changed", lambda _e: GLib.idle_add(self._update))  # the cursor moves after "changed"
        entry.connect("notify::cursor-position", lambda *_a: self._update())
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda _c: self._hide())
        entry.add_controller(focus)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        entry.add_controller(keys)

    # --- state ---------------------------------------------------------------------------------------

    def _update(self) -> bool:
        text, cursor = self._entry.get_text(), self._entry.get_position()
        tag = list_tag_at(text, cursor)
        hits = lists_matching(tag.prefix, self._lists())[:MAX_SUGGESTIONS] if tag else []
        if not hits or self._dismissed_at == (text, cursor):
            self._hide()
            return GLib.SOURCE_REMOVE
        self._dismissed_at = None
        self._tag = tag
        names = [name for _id, name in hits]
        if names != self._names:
            self._names = names
            self._box.remove_all()
            for name in names:
                label = Gtk.Label(label="#" + name, xalign=0, margin_start=6, margin_end=6)
                self._box.append(Gtk.ListBoxRow(child=label, focusable=False))
            self._box.select_row(self._box.get_row_at_index(0))
        if not self._popover.get_visible():
            self._place()
            self._popover.popup()
        return GLib.SOURCE_REMOVE

    def _place(self) -> None:
        """Under the start of the entry's text, not centred on the entry."""
        height = self._entry.get_height() or 34
        self._popover.set_pointing_to(Gdk.Rectangle(x=40, y=0, width=1, height=height))

    def _hide(self) -> None:
        self._tag = None
        self._names = []
        if self._popover.get_visible():
            self._popover.popdown()

    def _take(self, index: int) -> None:
        if self._tag is None or not 0 <= index < len(self._names):
            return
        text, cursor = complete_tag(self._entry.get_text(), self._tag, self._names[index])
        self._hide()
        self._entry.set_text(text)
        self._entry.set_position(cursor)

    # --- keys ----------------------------------------------------------------------------------------

    def _on_key(self, _controller, keyval: int, _keycode: int, _state) -> bool:
        if not self._popover.get_visible():
            return False
        row = self._box.get_selected_row()
        index = row.get_index() if row else 0
        if keyval in (Gdk.KEY_Down, Gdk.KEY_Up):
            step = 1 if keyval == Gdk.KEY_Down else -1
            self._box.select_row(self._box.get_row_at_index((index + step) % len(self._names)))
            return True
        if keyval in (Gdk.KEY_Tab, Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Left_Tab):
            self._take(index)
            return True
        if keyval == Gdk.KEY_Escape:
            self._dismissed_at = (self._entry.get_text(), self._entry.get_position())
            self._hide()
            return True
        return False
