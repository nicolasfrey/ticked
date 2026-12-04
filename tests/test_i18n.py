# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import re
from pathlib import Path

from ticked import i18n

ROOT = Path(__file__).resolve().parents[1]


def test_every_ui_string_has_a_french_translation():
    catalog = i18n.parse_po((ROOT / "src" / "ticked" / "po" / "fr.po").read_text(encoding="utf-8"))
    used = set()
    for path in (ROOT / "src" / "ticked" / "ui").glob("*.py"):
        text = path.read_text()
        used |= {eval(f'"{m}"') for m in re.findall(r'(?<!C)_\("((?:[^"\\]|\\.)*)"\)', text)}
        used |= {i18n.context_key(c, m) for c, m in re.findall(r'C_\("([^"]*)", "((?:[^"\\]|\\.)*)"\)', text)}
    used |= {"Morning", "Noon", "Afternoon", "Evening"}  # translated through a variable in prefs.py
    missing = sorted(used - set(catalog))
    assert not missing, missing


def test_placeholders_survive_translation():
    catalog = i18n.parse_po((ROOT / "src" / "ticked" / "po" / "fr.po").read_text(encoding="utf-8"))
    for key, value in catalog.items():
        assert re.findall(r"\{\w+\}", key) == re.findall(r"\{\w+\}", value), key


def test_setup_and_lookup():
    i18n.setup(["fr_FR"])
    assert i18n._("Today") == "Aujourd'hui"
    assert i18n._("Important") == "Importante" and i18n.C_("view", "Important") == "Important"
    assert i18n._("A native Linux client for Microsoft To Do.\nNot affiliated with Microsoft.").startswith("Un client")
    i18n.setup(["de_DE"])
    assert i18n._("Today") == "Today"
