# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Small user preferences in ~/.config/ticked/settings.json (no GSettings schema to install)."""

from __future__ import annotations

import json
import os
from typing import Any

from .auth import config_dir

DEFAULTS: dict[str, Any] = {
    "show_flagged_emails": False,
    "theme": "system",  # "system", "light" or "dark"
    "times": {"morning": "09:00", "noon": "12:00", "afternoon": "14:00", "evening": "18:00"},
    "custom_presets": [],  # [{"label": "Pause café", "time": "10:30"}]
    "notifications": True,
    "sticky_reminders": False,  # True = urgent banner that stays; False = normal, kept in GNOME's notification list
    "reminder_sound": True,
    "reminder_sound_name": "message-new-instant",  # see ui/sounds.py; "custom" = reminder_sound_file
    "reminder_sound_file": "",
    "sync_open_seconds": 30,  # periodic sync while the window is shown (plus one on each return to it)
    "sync_closed_minutes": 2,  # while only the tray icon is there
    "tray_show_reminders": True,  # reminders that rang, at the top of the icon's menu
    "tray_show_today": True,  # today's tasks in the menu of the icon next to the clock
    "tray_max_items": 5,  # per section; beyond, a "N more…" entry opens the window
}


def load() -> dict[str, Any]:
    try:
        stored = json.loads((config_dir() / "settings.json").read_text())
    except (OSError, ValueError):
        return dict(DEFAULTS)
    if not isinstance(stored, dict):  # hand-edited into something else: start from the defaults
        return dict(DEFAULTS)
    merged = {**DEFAULTS, **stored}
    times = stored.get("times")
    merged["times"] = {**DEFAULTS["times"], **(times if isinstance(times, dict) else {})}
    return merged


def save(values: dict[str, Any]) -> None:
    path = config_dir() / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(values, indent=2))
    os.replace(temporary, path)  # atomic: a crash never leaves half a settings file
