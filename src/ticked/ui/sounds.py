# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reminder sounds: a few gentle ones from the desktop sound theme, or the user's own file."""

from __future__ import annotations

from pathlib import Path

from gi.repository import Gio, GLib, Gtk

from ..i18n import _

THEME_DIRS = (
    "/app/share/sounds/freedesktop/stereo",  # bundled in the Flatpak (the runtime has no sound theme)
    "/usr/share/sounds/Yaru/stereo",
    "/usr/share/sounds/freedesktop/stereo",
    "/run/host/usr/share/sounds/Yaru/stereo",
    "/run/host/usr/share/sounds/freedesktop/stereo",
)
DEFAULT_SOUND = "message-new-instant"
CUSTOM = "custom"


def sound_choices() -> list[tuple[str, str]]:
    """(id, label) of the sounds offered, in the order shown; only those found on this system, then a custom file."""
    names = [
        ("message-new-instant", _("Soft notification")),
        ("complete", _("Chime")),
        ("message", _("Message")),
        ("bell", _("Bell")),
        ("window-attention", _("Attention")),
        ("phone-incoming-call", _("Ringtone")),
        ("alarm-clock-elapsed", _("Alarm clock")),
    ]
    return [(key, label) for key, label in names if resolve(key)] + [(CUSTOM, _("My own file…"))]


def resolve(name: str, custom_file: str = "") -> Path | None:
    if name == CUSTOM:
        path = Path(custom_file) if custom_file else None
        return path if path and path.is_file() else None
    for directory in THEME_DIRS:
        for extension in (".oga", ".ogg", ".wav"):
            path = Path(directory) / f"{name}{extension}"
            if path.is_file():
                return path
    return None


_player: Gtk.MediaFile | None = None


def play(name: str, custom_file: str = "") -> None:
    """Play through GTK's own media backend (no extra library); keeps a reference while it plays."""
    global _player
    path = resolve(name, custom_file) or resolve(DEFAULT_SOUND)
    if path is None:
        return
    try:
        _player = Gtk.MediaFile.new_for_file(Gio.File.new_for_path(str(path)))
        _player.play()
    except GLib.Error:
        _player = None
