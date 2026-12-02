"""Small user preferences in ~/.config/coche/settings.json (no GSettings schema to install)."""

from __future__ import annotations

import json
from typing import Any

from .auth import config_dir

DEFAULTS: dict[str, Any] = {"show_flagged_emails": False}


def load() -> dict[str, Any]:
    try:
        return {**DEFAULTS, **json.loads((config_dir() / "settings.json").read_text())}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(values: dict[str, Any]) -> None:
    path = config_dir() / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values, indent=2))
