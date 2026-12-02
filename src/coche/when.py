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
    "lundi": 0, "monday": 0, "mardi": 1, "tuesday": 1, "mercredi": 2, "wednesday": 2, "jeudi": 3, "thursday": 3,
    "vendredi": 4, "friday": 4, "samedi": 5, "saturday": 5, "dimanche": 6, "sunday": 6,
}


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


# --- presets ------------------------------------------------------------------------------------------


def reminder_presets(now: datetime) -> list[tuple[str, datetime]]:
    """(id, moment) choices offered next to "Pick a date and time", in the order shown."""
    today = now.date()
    tz = now.tzinfo
    presets: list[tuple[str, datetime]] = []
    later = (now + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    if later.date() == today and later.time() <= time(21, 0):
        presets.append(("later", later))
    if now.time() < time(17, 0):
        presets.append(("tonight", datetime.combine(today, EVENING, tz)))
    presets.append(("tomorrow", datetime.combine(today + timedelta(days=1), MORNING, tz)))
    if today.weekday() < 4:  # Monday-Thursday: the weekend is a useful, distinct choice
        presets.append(("weekend", datetime.combine(this_weekend(today), MORNING, tz)))
    presets.append(("next-week", datetime.combine(next_monday(today), MORNING, tz)))
    return presets


def due_presets(today: date) -> list[tuple[str, date]]:
    return [
        ("today", today),
        ("tomorrow", today + timedelta(days=1)),
        ("next-week", next_monday(today)),
    ]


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
    r"\b(demain|tomorrow)\s+(matin|morning|soir|evening|apres-midi|afternoon)\b|\b(ce soir|tonight|ce matin)\b", re.I
)
_DAY_WORD = re.compile(
    r"\b(aujourd'hui|aujourdhui|today|apres-demain|apres demain|demain|tomorrow|ce week-?end|this weekend|"
    r"(?:la )?semaine prochaine|next week|(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|monday|tuesday|"
    r"wednesday|thursday|friday|saturday|sunday)(?: prochain)?)\b",
    re.I,
)
_DATE = re.compile(r"\b(?:le\s+)?(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2}|\d{4}))?\b", re.I)
_DAY_OF_MONTH = re.compile(r"\ble\s+(\d{1,2})(?!\s*(?:h|:|/|\.|\d))\b", re.I)
_TIME = re.compile(
    r"(?:\b(?:a|à|at)\s+)?\b(\d{1,2})\s*(?:h\s*(\d{2})?|:(\d{2})|\s*(am|pm))(?![\w/])", re.I
)
_IMPORTANT = re.compile(r"(?:^|\s)!+(?=\s|$)")
_LIST = re.compile(r"(?:^|\s)#(\S+)")


def _day_from_word(word: str, today: date) -> date:
    word = _fold(word).replace("  ", " ")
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


def parse_quick_add(text: str, now: datetime, lists: dict[str, str] | None = None) -> QuickAdd:
    """Extract due date, reminder, importance and target list from a typed task.

    ``lists`` maps list id -> display name; ``#name`` picks a list by (accent-insensitive) prefix.
    A date alone sets the due date; a time (with or without a date) sets a reminder, and the due date when a date
    was given; "dans 2h" / "ce soir" set a reminder only.
    """
    today = now.date()
    tz = now.tzinfo
    folded = _fold(text)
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
        delta = timedelta(minutes=amount) if unit.startswith("m") else (
            timedelta(days=amount) if unit[0] in "jd" else timedelta(hours=amount))
        result.reminder = (now + delta).replace(second=0, microsecond=0)
        reminder_only = True
        take(match)
    elif match := _PART_OF_DAY.search(folded):
        if match.group(3):
            phrase = match.group(3).lower()
            day, at = today, (time(9, 0) if "matin" in phrase else EVENING)
            reminder_only = True
        else:
            day = today + timedelta(days=1)
            part = match.group(2).lower()
            at = MORNING if part in ("matin", "morning") else (time(14, 0) if "midi" in part or part == "afternoon"
                                                                 else EVENING)
        take(match)

    if day is None and (match := _DATE.search(folded)):
        d, m, y = int(match.group(1)), int(match.group(2)), match.group(3)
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
        candidate_month = (today.year, today.month) if d >= today.day else (
            (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1))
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
        for start, end in sorted(spans):
            if start >= cursor:
                keep.append(text[cursor:start])
                cursor = end
        keep.append(text[cursor:])
        title = re.sub(r"\s{2,}", " ", "".join(keep)).strip(" ,;-")
        result.title = title or text.strip()
    return result
