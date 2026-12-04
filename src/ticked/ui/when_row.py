# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A due-date or reminder row: quick choices that follow the time of day, then a calendar."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from zoneinfo import ZoneInfo

from gi.repository import Adw, GLib, Gtk

from ..i18n import _
from ..when import due_presets, reminder_presets
from .rows import describe_day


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
        "end-of-day": _("End of the day"),
        "end-of-week": _("End of the week"),
        "end-of-weekend": _("End of the weekend"),
        "end-of-next-week": _("End of next week"),
        "end-of-month": _("End of the month"),
    }


def _glib_date(day: date) -> GLib.DateTime:
    return GLib.DateTime.new_local(day.year, day.month, day.day, 0, 0, 0)


def _py_date(value: GLib.DateTime) -> date:
    return date(value.get_year(), value.get_month(), value.get_day_of_month())


class WhenRow(Adw.ActionRow):
    """A date (due) or date-time (reminder) row: quick presets first, then a calendar for anything else."""

    def __init__(
        self,
        title: str,
        icon: str,
        with_time: bool,
        zone: ZoneInfo,
        on_change: Callable[[datetime | date | None], None],
        prefs: Callable[[], dict],
    ) -> None:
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
            gear = Gtk.Button(
                icon_name="emblem-system-symbolic", halign=Gtk.Align.END, tooltip_text=_("Manage shortcuts…")
            )
            gear.add_css_class("flat")
            gear.add_css_class("circular")
            gear.connect("clicked", lambda _b: (self._popover.popdown(), self.activate_action("app.preferences", None)))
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
                hint = (
                    moment.strftime("%H:%M")
                    if moment.date() == now.date()
                    else f"{moment.strftime('%a')} {moment.strftime('%H:%M')}"
                )
                label = preset.label or labels[preset.key]
                self._presets_box.append(self._choice(label, hint, lambda m=moment: self._on_change(m)))
        else:
            for key, day in due_presets(now.date()):
                self._presets_box.append(
                    self._choice(labels[key], day.strftime("%a %d"), lambda d=day: self._on_change(d))
                )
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
            self._on_change(
                datetime(
                    day.year,
                    day.month,
                    day.day,
                    int(self._hour.get_value()),
                    int(self._minute.get_value()),
                    tzinfo=self._zone,
                )
            )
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
