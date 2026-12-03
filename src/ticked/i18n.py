# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Translations read straight from ``ticked/po/<lang>.po`` (no build step, no msgfmt needed).

Packaging may later compile .mo files; the lookup stays the same: ``from ticked.i18n import _``.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

_CATALOG: dict[str, str] = {}
PO_DIRS = [Path(__file__).resolve().parent / "po"]  # inside the package, so an installed copy has them


def _unquote(chunk: str) -> str:
    return ast.literal_eval(chunk)  # PO strings use C escapes, compatible with Python literals


def parse_po(text: str) -> dict[str, str]:
    catalog: dict[str, str] = {}
    msgid: list[str] | None = None
    msgstr: list[str] | None = None
    current: list[str] | None = None

    def flush() -> None:
        if msgid is not None and msgstr is not None:
            key, value = "".join(msgid), "".join(msgstr)
            if key and value:
                catalog[key] = value

    for line in text.splitlines():
        line = line.strip()
        if line.startswith("msgid "):
            flush()
            msgid, msgstr = [_unquote(line[6:])], None
            current = msgid
        elif line.startswith("msgstr "):
            msgstr = [_unquote(line[7:])]
            current = msgstr
        elif line.startswith('"') and current is not None:
            current.append(_unquote(line))
        elif not line or line.startswith("#"):
            continue
    flush()
    return catalog


def _languages() -> list[str]:
    for variable in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(variable)
        if value:
            return [part.split(".")[0] for part in value.split(":") if part and part not in ("C", "POSIX")]
    return []


def setup(languages: list[str] | None = None) -> None:
    _CATALOG.clear()
    for language in languages if languages is not None else _languages():
        for candidate in (language, language.split("_")[0]):
            for directory in PO_DIRS:
                path = directory / f"{candidate}.po"
                if path.exists():
                    _CATALOG.update(parse_po(path.read_text(encoding="utf-8")))
                    return


def _(message: str) -> str:
    return _CATALOG.get(message, message)
