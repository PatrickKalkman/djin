"""
ABOUTME: Tests for reading the arguments of /register-time and /work-summary.
ABOUTME: Runs commands as they are typed through the same shell splitting the CLI uses.
"""

import shlex
from datetime import date

import pytest

from djin.features.orchestrator.time_entry import (
    EntryArgumentError,
    parse_entry_arguments,
)

CUSTOMERS = ("AION", "LG", "HG")
WEDNESDAY = date(2026, 12, 23)


def parse_all(typed: str):
    return parse_entry_arguments(shlex.split(typed), CUSTOMERS, today=WEDNESDAY)


def parse(typed: str):
    [request] = parse_all(typed)
    return request


@pytest.mark.parametrize(
    "typed",
    [
        "2026-12-15 lg 4",
        "2026-12-15 4 lg",
        "lg 2026-12-15 4",
        "lg 4 2026-12-15",
        "4 lg 2026-12-15",
        "4 2026-12-15 lg",
    ],
)
def test_date_customer_and_hours_are_read_in_any_order(typed: str):
    request = parse(typed)

    assert (request.date, request.customer, request.hours) == (date(2026, 12, 15), "LG", 4.0)
    assert request.descriptions == []


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("2026-12-04", date(2026, 12, 4)),
        ("2026-12-4", date(2026, 12, 4)),
        ("2026-1-4", date(2026, 1, 4)),
        ("today", date(2026, 12, 23)),
        ("yesterday", date(2026, 12, 22)),
        ("Yesterday", date(2026, 12, 22)),
        ("tue", date(2026, 12, 22)),
        ("fri", date(2026, 12, 18)),
        ("friday", date(2026, 12, 18)),
        ("thu", date(2026, 12, 17)),
        ("wed", date(2026, 12, 23)),
    ],
)
def test_date_forms(typed: str, expected: date):
    assert parse(f"aion {typed}").date == expected


def test_date_defaults_to_today_and_hours_are_left_open():
    request = parse("aion")

    assert request.date == WEDNESDAY
    assert request.hours is None


@pytest.mark.parametrize(
    "typed",
    [
        "aion 2026-13-01",
        "aion 2026-02-30",
        "aion 2025-10-111",
        "aion 15-12-2026",
        "aion 2026/12/15",
        "aion 20261215",
        "aion 12-15",
        "aion yesterdy",
    ],
)
def test_a_date_that_cannot_be_read_is_refused(typed: str):
    with pytest.raises(EntryArgumentError) as error:
        parse(typed)

    assert typed.split()[1] in str(error.value)


@pytest.mark.parametrize("typed", ["lg 0", "lg 25", "lg -4", "lg nan", "lg 7,5"])
def test_hours_that_cannot_be_right_are_refused(typed: str):
    with pytest.raises(EntryArgumentError):
        parse(typed)


@pytest.mark.parametrize("typed", ["lg 4 8", "lg yesterday 2026-12-15", "lg 4 lg 4", "lg 3 4 hg 5"])
def test_a_value_given_twice_is_refused(typed: str):
    with pytest.raises(EntryArgumentError, match="twice"):
        parse(typed)


@pytest.mark.parametrize("typed", ["2026-12-15 lg 3 hg 5", "lg 3 2026-12-15 hg 5", "lg 2026-12-15 3 hg 5", "lg 3 hg 5 2026-12-15"])
def test_several_customers_each_have_the_hours_after_them(typed: str):
    requests = parse_all(typed)

    assert [(request.date, request.customer, request.hours) for request in requests] == [
        (date(2026, 12, 15), "LG", 3.0),
        (date(2026, 12, 15), "HG", 5.0),
    ]


def test_several_customers_each_have_the_tasks_after_them():
    requests = parse_all('aion 8 lg 3 ["Demo", "Review"] hg ["Team meeting"] 5')

    assert [(request.customer, request.descriptions) for request in requests] == [
        ("AION", []),
        ("LG", ["Demo", "Review"]),
        ("HG", ["Team meeting"]),
    ]


@pytest.mark.parametrize("typed", ["3 lg 5 hg", "3 lg hg 5", '["Demo"] lg 3 hg 5', "lg hg 4", "lg 3 hg", "lg hg"])
def test_several_customers_without_clear_hours_or_tasks_are_refused(typed: str):
    with pytest.raises(EntryArgumentError, match="after each customer"):
        parse_all(typed)


def test_more_hours_than_a_day_has_are_refused():
    with pytest.raises(EntryArgumentError, match="25 hours"):
        parse_all("aion 13 lg 12")


@pytest.mark.parametrize("typed", ["", "2026-12-15 4"])
def test_customer_is_required(typed: str):
    with pytest.raises(EntryArgumentError, match="Customer is required"):
        parse(typed)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ('hg 5 ["Meeting AI native team"]', ["Meeting AI native team"]),
        ('hg 5 ["Overleg"]', ["Overleg"]),
        ('hg 5 ["Task one", "Task two"]', ["Task one", "Task two"]),
        ('["Task one", "Task two"] hg 5', ["Task one", "Task two"]),
        ('hg ["Prepared the demo of 2026-12-20"] 5', ["Prepared the demo of 2026-12-20"]),
        ('hg 5 "Internal launch", "Workshop 2 DataScience"', ["Internal launch", "Workshop 2 DataScience"]),
    ],
)
def test_manual_tasks(typed: str, expected: list[str]):
    request = parse(typed)

    assert (request.date, request.customer, request.hours) == (WEDNESDAY, "HG", 5.0)
    assert request.descriptions == expected


def test_an_unclosed_task_list_is_refused():
    with pytest.raises(EntryArgumentError, match="closing"):
        parse('hg 5 ["Task one", "Task two"')
