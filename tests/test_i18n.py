import re
from pathlib import Path

from coche import i18n

ROOT = Path(__file__).resolve().parents[1]


def test_every_ui_string_has_a_french_translation():
    catalog = i18n.parse_po((ROOT / "po" / "fr.po").read_text(encoding="utf-8"))
    used = set()
    for path in (ROOT / "src" / "coche" / "ui").glob("*.py"):
        used |= {eval(f'"{m}"') for m in re.findall(r'_\("((?:[^"\\]|\\.)*)"\)', path.read_text())}
    used |= {"Morning", "Noon", "Afternoon", "Evening"}  # translated through a variable in prefs.py
    missing = sorted(used - set(catalog))
    assert not missing, missing


def test_placeholders_survive_translation():
    catalog = i18n.parse_po((ROOT / "po" / "fr.po").read_text(encoding="utf-8"))
    for key, value in catalog.items():
        assert re.findall(r"\{\w+\}", key) == re.findall(r"\{\w+\}", value), key


def test_setup_and_lookup():
    i18n.setup(["fr_FR"])
    assert i18n._("Today") == "Aujourd'hui"
    assert i18n._("A native Linux client for Microsoft To Do.\nNot affiliated with Microsoft.").startswith("Un client")
    i18n.setup(["de_DE"])
    assert i18n._("Today") == "Today"
