"""
ABOUTME: Reads the arguments of /register-time and /work-summary.
ABOUTME: Accepts them in any order and refuses whatever it does not recognise.
"""

import json
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date, timedelta

from djin.common.errors import DjinError

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MAX_HOURS_PER_DAY = 24


class EntryArgumentError(DjinError):
    """The arguments of a time entry command cannot be read."""


@dataclass(frozen=True)
class EntryRequest:
    """What was asked for one customer on the command line. Hours are None when they were not given."""

    date: date
    customer: str
    hours: float | None = None
    descriptions: list[str] = field(default_factory=list)


def parse_hours(text: str) -> float:
    """Read a number of hours that fits in a day."""
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        raise EntryArgumentError(f"'{text}' is not a number of hours. Use for example 4 or 7.5.")
    hours = float(text)
    if not 0 < hours <= MAX_HOURS_PER_DAY:
        raise EntryArgumentError(f"'{text}' hours does not fit in a day.")
    return hours


def parse_entry_arguments(tokens: list[str], customers: Collection[str], today: date) -> list[EntryRequest]:
    """
    Read a date, a customer, hours and manual tasks, in any order, or several customers.

    Several customers share the date. Each has its own hours, and manual tasks if any, after
    it: lg 3 hg 5. In any other order it would be a guess which hours belong to whom.

    Manual tasks are a list such as ["task one", "task two"], or quoted phrases. Any other
    word that is not recognised is refused, because taking it as a task would book the
    entry on today when the word was a mistyped date.

    Args:
        tokens: The arguments as split by the shell, so without their quotes.
        customers: The valid customer codes, in upper case.
        today: The date used when none is given, and that relative dates count from.

    Returns:
        One request per customer, in the order they were typed.

    Raises:
        EntryArgumentError: If an argument is not recognised, is given twice or is missing.
    """
    day: date | None = None
    codes: list[str] = []
    hours: list[tuple[int, float]] = []  # Each with the number of customers typed before it
    tasks: list[tuple[int, list[str]]] = []

    remaining = list(tokens)
    while remaining:
        token = remaining.pop(0)
        if token.startswith("["):
            bracketed = [token]
            while not bracketed[-1].endswith("]"):
                if not remaining:
                    raise EntryArgumentError("The list of manual tasks has no closing ].")
                bracketed.append(remaining.pop(0))
            tasks.append((len(codes), _parse_task_list(" ".join(bracketed))))
        elif " " in token:
            tasks.append((len(codes), [token.strip().rstrip(",")]))
        elif token.upper() in customers:
            if token.upper() in codes:
                raise EntryArgumentError(f"The customer {token.upper()} is given twice.")
            codes.append(token.upper())
        elif re.fullmatch(r"\d+(\.\d+)?", token):
            hours.append((len(codes), parse_hours(token)))
        elif (parsed := parse_date(token, today)) is not None:
            if day is not None:
                raise EntryArgumentError(f"The date is given twice: {day} and {parsed}.")
            day = parsed
        else:
            raise EntryArgumentError(
                f"'{token}' is not a customer ({', '.join(customers)}), a date (2026-12-31, "
                'yesterday, fri) or a number of hours. Put manual tasks in a list: ["my task"].'
            )

    if not codes:
        raise EntryArgumentError(f"Customer is required. Valid customers: {', '.join(customers)}.")
    if len(codes) == 1:
        # With one customer everything is of that customer, also what was typed before it.
        hours = [(1, value) for _, value in hours]
        tasks = [(1, items) for _, items in tasks]

    requests = []
    for number, code in enumerate(codes, start=1):
        own_hours = [value for position, value in hours if position == number]
        if len(own_hours) > 1:
            raise EntryArgumentError(f"The hours of {code} are given twice: {own_hours[0]:g} and {own_hours[1]:g}.")
        requests.append(
            EntryRequest(
                date=day or today,
                customer=code,
                hours=own_hours[0] if own_hours else None,
                descriptions=[item for position, items in tasks if position == number for item in items],
            )
        )

    if len(codes) > 1:
        before_first = any(position == 0 for position, _ in [*hours, *tasks])
        if before_first or any(request.hours is None for request in requests):
            raise EntryArgumentError("With several customers, put the hours and tasks after each customer: lg 3 hg 5.")
        total = sum(request.hours for request in requests)
        if total > MAX_HOURS_PER_DAY:
            raise EntryArgumentError(f"{total:g} hours does not fit in a day.")
    return requests


def parse_date(token: str, today: date) -> date | None:
    """Return the date a token stands for, or None when it is not written as a date."""
    word = token.lower()
    if word == "today":
        return today
    if word == "yesterday":
        return today - timedelta(days=1)
    for number, weekday in enumerate(WEEKDAYS):
        if word in (weekday, weekday[:3]):
            # The most recent one, which is today when today is that weekday.
            return today - timedelta(days=(today.weekday() - number) % 7)

    match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", token)
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups()))
    except ValueError:
        raise EntryArgumentError(f"'{token}' is not an existing date.")


def _parse_task_list(raw: str) -> list[str]:
    """
    Read a bracketed list of tasks.

    The shell splitter strips the quotes from ["task one", "task two"], so text that is
    not valid JSON is split on its commas.
    """
    try:
        items = [str(item) for item in json.loads(raw)]
    except ValueError:
        items = [part.strip().strip("\"'") for part in raw[1:-1].split(",")]
    return [item.strip() for item in items if item.strip()]
