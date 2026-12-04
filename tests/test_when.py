# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from ticked.when import (
    complete_tag,
    due_presets,
    list_tag_at,
    lists_matching,
    parse_quick_add,
    reminder_presets,
    this_weekend,
)

PARIS = ZoneInfo("Europe/Paris")
WED = datetime(2026, 12, 2, 11, 20, tzinfo=PARIS)  # a Wednesday
LISTS = {"L1": "Tâches", "L2": "Courses", "L3": "StanConseil"}


def at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=PARIS)


@pytest.mark.parametrize(
    "text, title, due, reminder",
    [
        ("Appeler le plombier", "Appeler le plombier", None, None),
        ("Appeler le plombier demain", "Appeler le plombier", date(2026, 12, 3), None),
        ("Appeler le plombier demain 9h", "Appeler le plombier", date(2026, 12, 3), at(date(2026, 12, 3), 9)),
        ("Appeler demain à 14h30", "Appeler", date(2026, 12, 3), at(date(2026, 12, 3), 14, 30)),
        ("Sortir le chien 18:15", "Sortir le chien", None, at(date(2026, 12, 2), 18, 15)),
        ("Café 9h", "Café", None, at(date(2026, 12, 3), 9)),  # 9h already passed: tomorrow
        ("Rappeler Paul dans 2h", "Rappeler Paul", None, datetime(2026, 12, 2, 13, 20, tzinfo=PARIS)),
        ("Pain dans 30 min", "Pain", None, datetime(2026, 12, 2, 11, 50, tzinfo=PARIS)),
        ("Sortir les poubelles ce soir", "Sortir les poubelles", None, at(date(2026, 12, 2), 18)),
        ("Footing demain matin", "Footing", date(2026, 12, 3), at(date(2026, 12, 3), 9)),
        ("Rangement ce week-end", "Rangement", date(2026, 12, 5), None),
        ("Bilan semaine prochaine", "Bilan", date(2026, 12, 7), None),
        ("Réunion lundi 10h", "Réunion", date(2026, 12, 7), at(date(2026, 12, 7), 10)),
        ("Réunion mercredi", "Réunion", date(2026, 12, 9), None),  # today is Wednesday: next week's
        ("Anniversaire 15/01", "Anniversaire", date(2027, 1, 15), None),
        ("Facture le 20", "Facture", date(2026, 12, 20), None),
        ("Facture le 1", "Facture", date(2027, 1, 1), None),
        ("Call tomorrow at 3pm", "Call", date(2026, 12, 3), at(date(2026, 12, 3), 15)),
        ("Lire 2 chapitres", "Lire 2 chapitres", None, None),
    ],
)
def test_parse_dates(text, title, due, reminder):
    parsed = parse_quick_add(text, WED, LISTS)
    assert (parsed.title, parsed.due, parsed.reminder) == (title, due, reminder)


def test_important_and_list():
    parsed = parse_quick_add("Lait #courses ! demain", WED, LISTS)
    assert parsed.title == "Lait" and parsed.important and parsed.list_id == "L2"
    assert parsed.due == date(2026, 12, 3)


def test_list_prefix_accent_insensitive():
    assert parse_quick_add("x #taches", WED, LISTS).list_id == "L1"
    assert parse_quick_add("x #stan", WED, LISTS).list_id == "L3"


def test_unknown_list_stays_in_title():
    parsed = parse_quick_add("Tag #inconnu", WED, LISTS)
    assert parsed.list_id is None and parsed.title == "Tag #inconnu"


def test_triple_bang_is_important():
    parsed = parse_quick_add("A tester !!!", WED, LISTS)
    assert parsed.important and parsed.title == "A tester"


def test_reminder_presets_wednesday_morning():
    presets = {p.key: p.moment for p in reminder_presets(WED)}
    assert presets["in-1h"] == datetime(2026, 12, 2, 12, 20, tzinfo=PARIS)
    assert presets["in-3h"] == datetime(2026, 12, 2, 14, 20, tzinfo=PARIS)
    assert presets["noon-today"] == at(date(2026, 12, 2), 12)
    assert presets["afternoon-today"] == at(date(2026, 12, 2), 14)
    assert presets["evening-today"] == at(date(2026, 12, 2), 18)
    assert presets["morning-tomorrow"] == at(date(2026, 12, 3), 9)
    assert presets["weekend"] == at(date(2026, 12, 5), 9)
    assert presets["next-week"] == at(date(2026, 12, 7), 9)


def test_presets_never_repeat_a_moment():
    at_15 = datetime(2026, 12, 2, 15, 0, tzinfo=PARIS)  # in 3 h = 18:00 = evening: shown once
    moments = [p.moment for p in reminder_presets(at_15)]
    assert len(moments) == len(set(moments))
    assert [p.key for p in reminder_presets(at_15)][:2] == ["in-1h", "in-3h"]


def test_presets_use_configured_times_and_custom_ones():
    presets = reminder_presets(
        WED,
        {"morning": "07:30", "evening": "19h00"},
        [{"label": "Pause café", "time": "10:30"}, {"label": "Goûter", "time": "16:15"}],
    )
    by_key = {p.key: p for p in presets}
    assert by_key["morning-tomorrow"].moment == at(date(2026, 12, 3), 7, 30)
    assert by_key["evening-today"].moment == at(date(2026, 12, 2), 19)
    custom = [(p.label, p.moment) for p in presets if p.key == "custom"]
    assert custom == [("Pause café", at(date(2026, 12, 3), 10, 30)), ("Goûter", at(date(2026, 12, 2), 16, 15))]


def test_reminder_presets_late_friday():
    friday_night = datetime(2026, 12, 4, 22, 0, tzinfo=PARIS)
    assert [p.key for p in reminder_presets(friday_night)] == [
        "in-1h",
        "morning-tomorrow",
        "noon-tomorrow",
        "afternoon-tomorrow",
        "evening-tomorrow",
        "next-week",
    ]


def test_evening_passed_becomes_tomorrow_evening():
    at_1835 = datetime(2026, 12, 2, 18, 35, tzinfo=PARIS)
    keys = [p.key for p in reminder_presets(at_1835)]
    assert "evening-today" not in keys and "evening-tomorrow" in keys
    assert keys.index("morning-tomorrow") < keys.index("noon-tomorrow") < keys.index("evening-tomorrow")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Déjeuner à midi", at(date(2026, 12, 2), 12)),
        ("Appel cet aprem", at(date(2026, 12, 2), 14)),
        ("Appel demain midi", at(date(2026, 12, 3), 12)),
    ],
)
def test_parse_parts_of_day(text, expected):
    assert parse_quick_add(text, WED, LISTS).reminder == expected


def test_parse_uses_configured_times():
    assert parse_quick_add("Sport ce soir", WED, LISTS, {"evening": "19:30"}).reminder == at(date(2026, 12, 2), 19, 30)


def test_due_presets_and_weekend():
    wednesday = dict(due_presets(date(2026, 12, 2)))
    assert wednesday == {
        "end-of-day": date(2026, 12, 2),
        "tomorrow": date(2026, 12, 3),
        "end-of-week": date(2026, 12, 4),
        "end-of-weekend": date(2026, 12, 6),
        "end-of-next-week": date(2026, 12, 11),
        "end-of-month": date(2026, 12, 31),
    }
    assert this_weekend(date(2026, 12, 5)) == date(2026, 12, 12)


def test_part_of_day_switches_to_tomorrow_exactly_at_its_time():
    keys_0859 = [p.key for p in reminder_presets(datetime(2026, 12, 2, 8, 59, tzinfo=PARIS))]
    keys_0900 = [p.key for p in reminder_presets(datetime(2026, 12, 2, 9, 0, tzinfo=PARIS))]
    assert "morning-today" in keys_0859 and "morning-tomorrow" not in keys_0859
    assert "morning-tomorrow" in keys_0900 and "morning-today" not in keys_0900


def test_list_tag_leaves_the_title_even_right_after_a_time():
    now = datetime(2026, 12, 3, 16, 30, tzinfo=ZoneInfo("Europe/Paris"))
    parsed = parse_quick_add("Appeler Paul demain 9h #boulot !", now, {"L1": "Boulot"})
    assert parsed.title == "Appeler Paul" and parsed.list_id == "L1" and parsed.important
    monday = parse_quick_add("Appeler Paul lundi 9h", now)
    assert monday.title == "Appeler Paul" and monday.reminder == datetime(2026, 12, 7, 9, tzinfo=now.tzinfo)


TAG_LISTS = {"L1": "Tâches", "L2": "Liste de courses", "L3": "StanConseil", "L4": "Stage"}


def test_list_tag_at_cursor():
    assert list_tag_at("Appeler #bo", 11).prefix == "bo"
    assert list_tag_at("Appeler #", 9).prefix == ""
    assert list_tag_at("Appeler #bo demain", 10).prefix == "b"  # cursor inside the word
    assert list_tag_at("Appeler a#bo", 12) is None  # "#" inside a word is not a tag
    assert list_tag_at("Appeler #bo ", 12) is None  # the word is finished
    assert list_tag_at("Appeler", 7) is None


def test_lists_matching_like_the_parser():
    assert [name for _id, name in lists_matching("sta", TAG_LISTS)] == ["Stage", "StanConseil"]
    assert [name for _id, name in lists_matching("tach", TAG_LISTS)] == ["Tâches"]  # accents ignored
    assert [name for _id, name in lists_matching("listede", TAG_LISTS)] == ["Liste de courses"]
    assert len(lists_matching("", TAG_LISTS)) == 4


def test_complete_tag_and_parse_back():
    text = "Acheter du pain #lis demain"
    tag = list_tag_at(text, 20)
    completed, cursor = complete_tag(text, tag, "Liste de courses")
    assert completed == "Acheter du pain #Listedecourses demain" and completed[cursor:] == "demain"
    now = datetime(2026, 12, 3, 16, 30, tzinfo=ZoneInfo("Europe/Paris"))
    assert parse_quick_add(completed, now, TAG_LISTS).list_id == "L2"


def test_due_presets_one_per_day_in_date_order():
    friday = due_presets(date(2026, 12, 4))
    assert [key for key, _day in friday][:3] == ["end-of-day", "tomorrow", "end-of-weekend"]  # Friday = end of week
    saturday = dict(due_presets(date(2026, 12, 5)))
    assert saturday["end-of-week"] == date(2026, 12, 11) and "end-of-next-week" not in saturday
    days = [day for _key, day in due_presets(date(2026, 12, 30))]
    assert days == sorted(days) and len(days) == len(set(days))
    assert dict(due_presets(date(2026, 2, 10)))["end-of-month"] == date(2026, 2, 28)


@pytest.mark.parametrize(
    ("text", "due"),
    [
        ("Rapport fin de semaine", date(2026, 12, 4)),
        ("Rapport fin du week-end", date(2026, 12, 6)),
        ("Rapport fin de la semaine prochaine", date(2026, 12, 11)),
        ("Rapport fin du mois", date(2026, 12, 31)),
        ("Rapport fin de journée", date(2026, 12, 2)),
        ("Report end of the week", date(2026, 12, 4)),
        ("Report end of next week", date(2026, 12, 11)),
        ("Report end of the weekend", date(2026, 12, 6)),
    ],
)
def test_parse_end_of(text, due):
    parsed = parse_quick_add(text, WED, LISTS)
    assert parsed.due == due and parsed.title in ("Rapport", "Report") and parsed.reminder is None


@pytest.mark.parametrize(
    ("text", "title", "hour"),
    [
        ("Sieste cet après-midi", "Sieste", 14),
        ("Sieste demain après-midi", "Sieste", 14),
        ("Nap this afternoon", "Nap", 14),
        ("Déjeuner à midi", "Déjeuner", 12),
    ],
)
def test_afternoon_is_not_noon(text, title, hour):
    parsed = parse_quick_add(text, WED, LISTS)
    assert parsed.title == title and parsed.reminder.hour == hour


def test_emoji_and_decomposed_accents_keep_the_title_whole():
    import unicodedata

    assert parse_quick_add("❤️ appeler Paul demain", WED, LISTS).title == "❤️ appeler Paul"
    decomposed = unicodedata.normalize("NFD", "Réunion équipe demain")
    assert parse_quick_add(decomposed, WED, LISTS).title == unicodedata.normalize("NFD", "Réunion équipe")


@pytest.mark.parametrize("text", ["Installer Ubuntu 24.04", "Passer à Python 3.12"])
def test_version_numbers_are_not_dates(text):
    parsed = parse_quick_add(text, WED, LISTS)
    assert parsed.title == text and parsed.due is None and parsed.reminder is None


def test_dotted_dates_with_le_or_a_year():
    assert parse_quick_add("Rendu le 24.12", WED, LISTS).due == date(2026, 12, 24)
    assert parse_quick_add("Rendu 24.12.2027", WED, LISTS).due == date(2027, 12, 24)
