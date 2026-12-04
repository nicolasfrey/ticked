# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""List rows: sidebar entries and task rows."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from zoneinfo import ZoneInfo

from gi.repository import Adw, GLib, Gtk

from ..i18n import _
from ..models import Task, local_due_date


class SidebarRow(Gtk.ListBoxRow):
    def __init__(self, item_id: str, title: str, icon: str, count: int, menu=None) -> None:
        super().__init__()
        self.item_id = item_id
        self.menu_button: Gtk.MenuButton | None = None
        # fixed height: rows with a ⋮ button must not be taller than the others
        box = Gtk.Box(spacing=12, margin_start=6, margin_end=2, height_request=36)
        box.append(Gtk.Image.new_from_icon_name(icon))
        label = Gtk.Label(label=title, xalign=0, hexpand=True, ellipsize=3, valign=Gtk.Align.CENTER)
        box.append(label)
        counter = Gtk.Label(label=str(count) if count else "", xalign=0.5, valign=Gtk.Align.CENTER)
        counter.add_css_class("dim-label")
        counter.add_css_class("numeric")
        # one column for the count and the ⋮: the count shows, the ⋮ takes its place while the pointer is over the row
        slot = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            width_request=34,
            hhomogeneous=True,
            valign=Gtk.Align.CENTER,
        )
        slot.add_named(counter, "count")
        if menu is not None:  # list actions live on the list itself: ⋮ on hover and right click
            self.menu_button = Gtk.MenuButton(
                icon_name="view-more-symbolic", menu_model=menu, halign=Gtk.Align.CENTER, tooltip_text=_("List actions")
            )
            self.menu_button.add_css_class("flat")
            self.menu_button.add_css_class("circular")
            slot.add_named(self.menu_button, "menu")
            hover = Gtk.EventControllerMotion()
            hover.connect("enter", lambda *_a: slot.set_visible_child_name("menu"))
            hover.connect(
                "leave", lambda *_a: None if self.menu_button.get_active() else slot.set_visible_child_name("count")
            )
            self.menu_button.connect(
                "notify::active",
                lambda button, _p: None if button.get_active() else slot.set_visible_child_name("count"),
            )
            self.add_controller(hover)
            click = Gtk.GestureClick(button=3)
            click.connect("pressed", lambda *_a: self.menu_button.popup())
            self.add_controller(click)
        slot.set_visible_child_name("count")
        box.append(slot)
        self.set_child(box)


def describe_day(day: date, today: date) -> str:
    delta = (day - today).days
    if delta == 0:
        return _("Today")
    if delta == 1:
        return _("Tomorrow")
    if delta == -1:
        return _("Yesterday")
    if day.year == today.year:
        return day.strftime("%a %d %b")
    return day.strftime("%d %b %Y")


LATE, TODAY_TONE = "late", "today"  # tones of a badge: red when late, accent colour when it is for today


def task_badges(
    task: Task, zone: ZoneInfo, now: datetime, list_name: str | None = None
) -> list[tuple[str, str | None]]:
    """The pieces of a task row's subtitle, each with its tone (None, LATE or TODAY_TONE)."""
    today = now.astimezone(zone).date()
    parts: list[tuple[str, str | None]] = []
    if list_name:
        parts.append((list_name, None))
    due = local_due_date(task.due, zone)
    if due:
        tone = None if task.done else (LATE if due < today else TODAY_TONE if due == today else None)
        parts.append((_("Due {day}").format(day=describe_day(due, today)), tone))
    if task.reminder_on and task.reminder:
        local = task.reminder.astimezone(zone)
        text = "⏰ " + (local.strftime("%H:%M") if local.date() == today else describe_day(local.date(), today))
        parts.append((text, TODAY_TONE if local.date() == today and not task.done else None))
    if task.recurrence:
        parts.append(("↻", None))
    if task.steps:
        parts.append((f"{sum(step.checked for step in task.steps)}/{len(task.steps)}", None))
    if task.note.strip():
        parts.append(("✎", None))
    if task.has_attachments:
        parts.append(("📎", None))
    return parts


def _hex(rgba) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(round(channel * 255) for channel in (rgba.red, rgba.green, rgba.blue)))


def badges_markup(parts: list[tuple[str, str | None]]) -> str:
    """Pango markup: the theme's accent colour for today, its error red for late."""
    style = Adw.StyleManager.get_default()
    colours = {
        # the "standalone" variant is the one made for text on the window background (readable in dark too)
        TODAY_TONE: _hex(Adw.AccentColor.to_standalone_rgba(style.get_accent_color(), style.get_dark())),
        LATE: "#ff938c" if style.get_dark() else "#c01c28",  # libadwaita's error colours
    }
    pieces = []
    for text, tone in parts:
        escaped = GLib.markup_escape_text(text)
        pieces.append(f'<span foreground="{colours[tone]}">{escaped}</span>' if tone else escaped)
    return "  ·  ".join(pieces)


class TaskRow(Adw.ActionRow):
    def __init__(
        self,
        task: Task,
        list_id: str,
        zone: ZoneInfo,
        now: datetime,
        on_toggle_done: Callable[[str, bool], None],
        on_toggle_important: Callable[[str, bool], None],
        list_name: str | None = None,
    ) -> None:
        super().__init__(activatable=True, use_markup=True)  # markup for the coloured badges
        self.task_id = task.id
        self.list_id = list_id
        self.set_title(GLib.markup_escape_text(task.title or _("(untitled)")))
        self.set_subtitle(badges_markup(task_badges(task, zone, now, list_name)))
        if task.done:
            self.add_css_class("dim-label")

        check = Gtk.CheckButton(active=task.done, valign=Gtk.Align.CENTER, tooltip_text=_("Mark as done"))
        check.add_css_class("selection-mode")
        check.connect("toggled", lambda button: on_toggle_done(self.task_id, button.get_active()))
        self.add_prefix(check)

        star = Gtk.ToggleButton(
            icon_name="starred-symbolic" if task.importance == "high" else "non-starred-symbolic",
            active=task.importance == "high",
            valign=Gtk.Align.CENTER,
            tooltip_text=_("Important"),
        )
        star.add_css_class("flat")
        star.connect("toggled", lambda button: on_toggle_important(self.task_id, button.get_active()))
        self.add_suffix(star)
