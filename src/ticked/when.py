# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Dates the way people say them: quick-add parsing ("demain 9h #courses !") and reminder / due-date presets.

French and English keywords. Pure functions, no GTK, fully tested.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

MORNING = time(9, 0)
EVENING = time(18, 0)

_WEEKDAYS = {
    "lundi": 0,
    "monday": 0,
    "mardi": 1,
    "tuesday": 1,
    "mercredi": 2,
    "wednesday": 2,
    "jeudi": 3,
    "thursday": 3,
    "vendredi": 4,
    "friday": 4,
    "samedi": 5,
    "saturday": 5,
    "dimanche": 6,
    "sunday": 6,
}


def _fold_aligned(text: str) -> str:
    """Like ``_fold``, one character for one: match positions in it are positions in the original text."""

    def one(char: str) -> str:
        base = [c for c in unicodedata.normalize("NFD", char.lower()) if unicodedata.category(c) != "Mn"]
        return base[0] if len(base) == 1 else char  # an emoji selector, a combining accent: kept as is

    return "".join(one(char) for char in text)


def _fold(text: str) -> str:
    """Lowercase without accents, for matching list names and keywords."""
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")


def next_weekday(today: date, weekday: int) -> date:
    """Next occurrence strictly after today."""
    return today + timedelta(days=(weekday - today.weekday() - 1) % 7 + 1)


def next_monday(today: date) -> date:
    return next_weekday(today, 0)


def this_weekend(today: date) -> date:
    """Saturday of this weekend; on a Saturday or Sunday, the next one."""
    return next_weekday(today, 5)


def end_of_week(today: date) -> date:
    """Friday of this week (today on a Friday); on a Saturday or Sunday, Friday of the coming week."""
    return today + timedelta(days=(4 - today.weekday()) % 7)


def end_of_weekend(today: date) -> date:
    """The coming Sunday (today on a Sunday)."""
    return today + timedelta(days=6 - today.weekday())


def end_of_next_week(today: date) -> date:
    """Friday of the week after this one (a week is Monday to Sunday)."""
    return next_monday(today) + timedelta(days=4)


def end_of_month(today: date) -> date:
    first_of_next = date(today.year + today.month // 12, today.month % 12 + 1, 1)
    return first_of_next - timedelta(days=1)


# --- presets ------------------------------------------------------------------------------------------

DEFAULT_TIMES = {"morning": "09:00", "noon": "12:00", "afternoon": "14:00", "evening": "18:00"}


def parse_hhmm(value: str, fallback: str = "09:00") -> time:
    try:
        hour, minute = (int(part) for part in value.strip().replace("h", ":").split(":")[:2])
        return time(hour, minute)
    except (ValueError, AttributeError):
        return parse_hhmm(fallback) if value != fallback else time(9, 0)


@dataclass
class Preset:
    key: str  # built-in id, or "custom"
    moment: datetime
    label: str | None = None  # set for user-defined presets


def _times(times: dict[str, str] | None) -> dict[str, time]:
    merged = {**DEFAULT_TIMES, **(times or {})}
    return {key: parse_hhmm(value, DEFAULT_TIMES[key]) for key, value in merged.items() if key in DEFAULT_TIMES}


def reminder_presets(
    now: datetime, times: dict[str, str] | None = None, custom: list[dict[str, str]] | None = None
) -> list[Preset]:
    """Reminder choices, in the order shown; a moment already offered by an earlier choice is skipped."""
    t = _times(times)
    today = now.date()
    tz = now.tzinfo
    margin = timedelta(0)  # a part of the day is offered for today until its time is reached

    def rounded(delta: timedelta) -> datetime:
        moment = (now + delta).replace(second=0, microsecond=0)
        return moment + timedelta(minutes=(5 - moment.minute % 5) % 5)

    def today_at(key: str) -> datetime | None:
        moment = datetime.combine(today, t[key], tz)
        return moment if moment - now > margin else None

    candidates: list[Preset | None] = [
        Preset("in-1h", rounded(timedelta(hours=1))),
        Preset("in-3h", rounded(timedelta(hours=3))) if rounded(timedelta(hours=3)).date() == today else None,
    ]
    # each part of the day: today while it is still ahead, otherwise tomorrow ("ce soir" -> "demain soir")
    parts = []
    for key in ("morning", "noon", "afternoon", "evening"):
        moment = today_at(key)
        if moment:
            parts.append(Preset(f"{key}-today", moment))
        else:
            parts.append(Preset(f"{key}-tomorrow", datetime.combine(today + timedelta(days=1), t[key], tz)))
    candidates += sorted(parts, key=lambda preset: preset.moment)
    if today.weekday() < 4:
        candidates.append(Preset("weekend", datetime.combine(this_weekend(today), t["morning"], tz)))
    candidates.append(Preset("next-week", datetime.combine(next_monday(today), t["morning"], tz)))
    for item in custom or []:
        at = parse_hhmm(item.get("time", ""), "09:00")
        moment = datetime.combine(today, at, tz)
        if moment <= now:
            moment += timedelta(days=1)
        candidates.append(Preset("custom", moment, item.get("label") or item.get("time")))

    seen: set[datetime] = set()
    presets: list[Preset] = []
    for preset in candidates:
        if preset and preset.moment not in seen:
            seen.add(preset.moment)
            presets.append(preset)
    return presets


def due_presets(today: date) -> list[tuple[str, date]]:
    """Due dates are days without a time, as in Microsoft To Do: "end of…" choices, by date, one per day."""
    candidates = [
        ("end-of-day", today),
        ("tomorrow", today + timedelta(days=1)),
        ("end-of-week", end_of_week(today)),
        ("end-of-weekend", end_of_weekend(today)),
        ("end-of-next-week", end_of_next_week(today)),
        ("end-of-month", end_of_month(today)),
    ]
    seen: set[date] = set()
    presets = []
    for key, day in candidates:  # on a Friday, "end of the week" is "end of the day": keep the first
        if day not in seen:
            seen.add(day)
            presets.append((key, day))
    return sorted(presets, key=lambda item: item[1])


# --- quick add ----------------------------------------------------------------------------------------


@dataclass
class QuickAdd:
    title: str
    due: date | None = None
    reminder: datetime | None = None
    important: bool = False
    list_id: str | None = None


_RELATIVE = re.compile(r"\b(?:dans|in)\s+(\d{1,3})\s*(h|heures?|hours?|min|minutes?|mins?|j|jours?|days?)\b", re.I)
_PART_OF_DAY = re.compile(
    r"\b(demain|tomorrow)\s+(matin|morning|midi|noon|soir|evening|apres-midi|aprem|afternoon)\b|"
    r"\b(ce soir|tonight|ce matin|a midi|ce midi|midi|at noon|noon|cet apres-midi|cet aprem|aprem|this afternoon)\b",
    re.I,
)
_PART_KEYS = {
    "matin": "morning",
    "morning": "morning",
    "midi": "noon",
    "noon": "noon",
    "soir": "evening",
    "evening": "evening",
    "tonight": "evening",
    "apres-midi": "afternoon",
    "aprem": "afternoon",
    "afternoon": "afternoon",
}


def _part_key(phrase: str) -> str:
    # longest first: "apres-midi" contains "midi", "afternoon" contains "noon"
    for word, key in sorted(_PART_KEYS.items(), key=lambda item: -len(item[0])):
        if word in phrase:
            return key
    return "evening"


_DAY_WORD = re.compile(
    r"\b(fin de (?:la )?journee|end of (?:the )?day|fin de (?:la )?semaine prochaine|end of next week|"
    r"fin de (?:la )?semaine|end of (?:the )?week|fin du week-?end|end of (?:the )?weekend|"
    r"fin du mois|end of (?:the )?month|"
    r"aujourd'hui|aujourdhui|today|apres-demain|apres demain|demain|tomorrow|ce week-?end|this weekend|"
    r"(?:la )?semaine prochaine|next week|(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|monday|tuesday|"
    r"wednesday|thursday|friday|saturday|sunday)(?: prochain)?)\b",
    re.I,
)
# 24/12, 24/12/2026, le 24.12, 24.12.2026 — but not "Ubuntu 24.04" or "Python 3.12" (a dot needs "le" or a year)
_DATE = re.compile(r"\b(le\s+)?(\d{1,2})([/.])(\d{1,2})(?:[/.](\d{2}|\d{4}))?\b", re.I)
_DAY_OF_MONTH = re.compile(r"\ble\s+(\d{1,2})(?!\s*(?:h|:|/|\.|\d))\b", re.I)
_TIME = re.compile(r"(?:\b(?:a|à|at)\s+)?\b(\d{1,2})\s*(?:h\s*(\d{2})?|:(\d{2})|\s*(am|pm))(?![\w/])", re.I)
_IMPORTANT = re.compile(r"(?:^|\s)!+(?=\s|$)")
_LIST = re.compile(r"(?:^|\s)#(\S+)")


def _day_from_word(word: str, today: date) -> date:
    word = _fold(word).replace("  ", " ")
    if word.startswith(("fin ", "end of")):
        if "prochaine" in word or "next" in word:
            return end_of_next_week(today)
        if "weekend" in word.replace("-", ""):
            return end_of_weekend(today)
        if "semaine" in word or "week" in word:
            return end_of_week(today)
        if "mois" in word or "month" in word:
            return end_of_month(today)
        return today  # end of the day: due dates have no time
    if word in ("aujourd'hui", "aujourdhui", "today"):
        return today
    if word in ("apres-demain", "apres demain"):
        return today + timedelta(days=2)
    if word in ("demain", "tomorrow"):
        return today + timedelta(days=1)
    if "week" in word:
        return this_weekend(today)
    if "semaine" in word or word == "next week":
        return next_monday(today)
    return next_weekday(today, _WEEKDAYS[word.split()[0]])


def parse_quick_add(
    text: str, now: datetime, lists: dict[str, str] | None = None, times: dict[str, str] | None = None
) -> QuickAdd:
    """Extract due date, reminder, importance and target list from a typed task.

    ``lists`` maps list id -> display name; ``#name`` picks a list by (accent-insensitive) prefix.
    A date alone sets the due date; a time (with or without a date) sets a reminder, and the due date when a date
    was given; "dans 2h" / "ce soir" set a reminder only.
    """
    today = now.date()
    tz = now.tzinfo
    folded = _fold_aligned(text)
    spans: list[tuple[int, int]] = []
    result = QuickAdd(title=text.strip())
    day: date | None = None
    at: time | None = None
    reminder_only = False

    def take(match: re.Match) -> None:
        spans.append(match.span())

    if lists:
        for match in _LIST.finditer(text):
            wanted = _fold(match.group(1))
            hits = [lid for lid, name in lists.items() if _fold(name).replace(" ", "").startswith(wanted)]
            if len(hits) == 1:
                result.list_id = hits[0]
                take(match)
                break
    for match in _IMPORTANT.finditer(text):
        result.important = True
        take(match)

    if match := _RELATIVE.search(folded):
        amount, unit = int(match.group(1)), match.group(2).lower()
        delta = (
            timedelta(minutes=amount)
            if unit.startswith("m")
            else (timedelta(days=amount) if unit[0] in "jd" else timedelta(hours=amount))
        )
        result.reminder = (now + delta).replace(second=0, microsecond=0)
        reminder_only = True
        take(match)
    elif match := _PART_OF_DAY.search(folded):
        hours = _times(times)
        if match.group(3):
            day, at = today, hours[_part_key(match.group(3).lower())]
            reminder_only = True
        else:
            day = today + timedelta(days=1)
            at = hours[_part_key(match.group(2).lower())]
        take(match)

    dates = (m for m in _DATE.finditer(folded) if m.group(3) == "/" or m.group(1) or m.group(5))
    if day is None and (match := next(dates, None)):
        d, m, y = int(match.group(2)), int(match.group(4)), match.group(5)
        year = (int(y) + 2000 if len(y) == 2 else int(y)) if y else today.year
        try:
            day = date(year, m, d)
            if not y and day < today:
                day = date(year + 1, m, d)
            take(match)
        except ValueError:
            day = None
    if day is None and (match := _DAY_WORD.search(folded)):
        day = _day_from_word(match.group(1), today)
        take(match)
    if day is None and (match := _DAY_OF_MONTH.search(folded)):
        d = int(match.group(1))
        candidate_month = (
            (today.year, today.month)
            if d >= today.day
            else ((today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1))
        )
        try:
            day = date(candidate_month[0], candidate_month[1], d)
            take(match)
        except ValueError:
            pass

    if at is None and result.reminder is None and (match := _TIME.search(folded)):
        hour = int(match.group(1))
        minute = int(match.group(2) or match.group(3) or 0)
        meridiem = (match.group(4) or "").lower()
        if meridiem == "pm" and hour < 12:
            hour += 12
        if meridiem == "am" and hour == 12:
            hour = 0
        if hour < 24 and minute < 60:
            at = time(hour, minute)
            take(match)

    if at is not None:
        reminder_day = day or today
        moment = datetime.combine(reminder_day, at, tz)
        if day is None and moment <= now:
            moment += timedelta(days=1)
        result.reminder = moment
        if day is not None and not reminder_only:
            result.due = day
    elif day is not None:
        result.due = day

    if spans:
        keep = []
        cursor = 0
        for start, end in sorted(spans):  # spans may overlap ("9h " ends inside " #work"): merge them
            if start > cursor:
                keep.append(text[cursor:start])
            cursor = max(cursor, end)
        keep.append(text[cursor:])
        title = re.sub(r"\s{2,}", " ", "".join(keep)).strip(" ,;-")
        result.title = title or text.strip()
    return result


# --- "#list" completion ---------------------------------------------------------------------------------


@dataclass
class ListTag:
    """The "#…" word under the cursor of the quick-add entry."""

    start: int  # index of "#"
    end: int  # end of the word
    prefix: str  # what was typed after "#"


def list_tag_at(text: str, cursor: int) -> ListTag | None:
    """The list tag being typed at ``cursor``, if any ("#" at the start of a word, cursor inside the word)."""
    start = cursor
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    if start >= len(text) or text[start] != "#" or cursor == start:
        return None
    end = cursor
    while end < len(text) and not text[end].isspace():
        end += 1
    return ListTag(start, end, text[start + 1 : cursor])


def tag_for(name: str) -> str:
    """How a list name is typed after "#": no spaces, so the parser reads it as one word."""
    return name.replace(" ", "")


def lists_matching(prefix: str, lists: dict[str, str]) -> list[tuple[str, str]]:
    """(id, name) of the lists a "#prefix" can mean, as the parser matches them (accents and case ignored)."""
    wanted = _fold(prefix)
    hits = [(lid, name) for lid, name in lists.items() if _fold(tag_for(name)).startswith(wanted)]
    return sorted(hits, key=lambda item: _fold(item[1]))


def complete_tag(text: str, tag: ListTag, name: str) -> tuple[str, int]:
    """The text with the tag replaced by the chosen list, and where the cursor goes (after a space)."""
    before, after = text[: tag.start], text[tag.end :].lstrip(" ")
    inserted = f"#{tag_for(name)} "
    return before + inserted + after, len(before) + len(inserted)
