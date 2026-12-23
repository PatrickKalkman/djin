"""
ABOUTME: Tests for /week, from the typed command to the table with the hours of a week.
ABOUTME: Only reading MoneyMonk and today's date are replaced.
"""

from datetime import date

import pytest

from djin.common.errors import MoneyMonkError
from djin.features.accounting import api
from djin.features.accounting.playwright_client import BookedEntry
from djin.features.orchestrator import commands

WEDNESDAY = date(2026, 12, 23)
PROJECTS = {
    "AION": ("AION Titan Streaming Platform Development", "AION STREAMING B.V."),
    "LG": ("LLM Project", "LetsGrow.com B.V."),
    "HG": ("FieldFlow", "Hoogendoorn Growth Management"),
}


def entry(day: int, customer: str, hours: float) -> BookedEntry:
    return BookedEntry(date(2026, 12, day), hours, *PROJECTS[customer])


class Website:
    def __init__(self) -> None:
        self.entries: list[BookedEntry] = []
        self.read: list[date] = []
        self.error: str | None = None

    def read_week(self, day: date) -> list[BookedEntry]:
        self.read.append(day)
        if self.error:
            raise MoneyMonkError(self.error)
        return self.entries


@pytest.fixture
def website(monkeypatch: pytest.MonkeyPatch) -> Website:
    class Today(date):
        @classmethod
        def today(cls) -> date:
            return WEDNESDAY

    website = Website()
    monkeypatch.setattr(api, "read_week", website.read_week)
    monkeypatch.setattr(commands, "date", Today)
    return website


def rows(shown: str) -> dict[str, list[str]]:
    """The words of each line, by the first word and the day number."""
    lines = [line.split() for line in shown.splitlines() if line.strip()]
    return {" ".join(words[:2]) if words[0] in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun") else words[0]: words for words in lines}


def test_shows_the_hours_per_day_and_customer(website, capsys):
    website.entries = [
        entry(21, "HG", 4), entry(21, "LG", 4),
        entry(22, "AION", 8), entry(22, "HG", 5), entry(22, "LG", 3),
        entry(23, "LG", 2.5), entry(23, "HG", 5),
    ]  # fmt: skip

    assert commands.week_command([]) is True

    shown = capsys.readouterr().out
    assert "Week 52, 21 - 27 December 2026" in shown
    assert "Other" not in shown
    table = rows(shown)
    assert table["Mon 21"] == ["Mon", "21", "-", "4", "4", "8"]
    assert table["Tue 22"] == ["Tue", "22", "8", "3", "5", "16"]
    assert table["Wed 23"] == ["Wed", "23", "-", "2.5", "5", "7.5"]
    assert table["Thu 24"] == ["Thu", "24"]
    assert table["Total"] == ["Total", "8", "9.5", "14", "31.5"]
    assert "Sat 26" not in table


def test_marks_weekdays_without_hours_up_to_today(website, capsys):
    website.entries = [entry(21, "HG", 8)]

    commands.week_command([])

    table = rows(capsys.readouterr().out)
    assert table["Tue 22"] == ["Tue", "22", "no", "hours"]
    assert table["Wed 23"] == ["Wed", "23", "no", "hours"]
    assert table["Thu 24"] == ["Thu", "24"]


def test_marks_a_customer_that_is_booked_twice_on_a_day(website, capsys):
    website.entries = [entry(21, "HG", 4), entry(21, "HG", 4), entry(22, "HG", 4), entry(22, "LG", 4)]

    commands.week_command([])

    shown = capsys.readouterr().out
    assert "HG booked 2 times" in shown
    assert shown.count("booked") == 1


def test_other_projects_get_their_own_column(website, capsys):
    # FieldFlow of LetsGrow is not the FieldFlow that HG books on.
    website.entries = [
        BookedEntry(date(2026, 12, 21), 2, "FieldFlow", "LetsGrow.com B.V."),
        BookedEntry(date(2026, 12, 21), 1, "Administration", ""),
        entry(21, "HG", 5),
    ]

    commands.week_command([])

    shown = capsys.readouterr().out
    assert "Other" in shown
    assert rows(shown)["Mon 21"] == ["Mon", "21", "-", "-", "5", "3", "8"]
    assert "booked" not in shown


def test_shows_a_weekend_day_with_hours(website, capsys):
    website.entries = [entry(26, "AION", 4)]

    commands.week_command([])

    table = rows(capsys.readouterr().out)
    assert table["Sat 26"] == ["Sat", "26", "4", "-", "-", "4"]
    assert "Sun 27" not in table


@pytest.mark.parametrize(
    ("typed", "title"),
    [
        ("last", "Week 51, 14 - 20 December 2026"),
        ("2026-12-15", "Week 51, 14 - 20 December 2026"),
        ("fri", "Week 51, 14 - 20 December 2026"),
        ("2027-01-01", "Week 53, 28 December 2026 - 3 January 2027"),
    ],
)
def test_reads_the_week_that_was_asked_for(website, capsys, typed: str, title: str):
    commands.week_command([typed])

    shown = capsys.readouterr().out
    assert title in shown
    assert f"Week {website.read[0].isocalendar().week}," in title


@pytest.mark.parametrize("typed", [["next"], ["15-12-2026"], ["last", "fri"]])
def test_refuses_what_is_not_a_week(website, capsys, typed: list[str]):
    assert commands.week_command(typed) is False

    assert website.read == []
    assert "Usage: /week" in capsys.readouterr().out


def test_a_failure_shows_no_table(website, capsys):
    website.error = "MoneyMonk did not send the entries of the week."

    assert commands.week_command([]) is False

    shown = capsys.readouterr().out
    assert "did not send the entries" in shown
    assert "Total" not in shown
