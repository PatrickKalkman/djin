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
    """What was asked for on the command line. Hours are None when they were not given."""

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


def parse_entry_arguments(tokens: list[str], customers: Collection[str], today: date) -> EntryRequest:
    """
    Read a date, a customer, hours and manual tasks, in any order.

    Manual tasks are a list such as ["task one", "task two"], or quoted phrases. Any other
    word that is not recognised is refused, because taking it as a task would book the
    entry on today when the word was a mistyped date.

    Args:
        tokens: The arguments as split by the shell, so without their quotes.
        customers: The valid customer codes, in upper case.
        today: The date used when none is given, and that relative dates count from.

    Raises:
        EntryArgumentError: If an argument is not recognised, is given twice or is missing.
    """
    values: dict = {}
    descriptions: list[str] = []

    def keep(name: str, value: object) -> None:
        if name in values:
            raise EntryArgumentError(f"The {name} is given twice: {values[name]} and {value}.")
        values[name] = value

    remaining = list(tokens)
    while remaining:
        token = remaining.pop(0)
        if token.startswith("["):
            bracketed = [token]
            while not bracketed[-1].endswith("]"):
                if not remaining:
                    raise EntryArgumentError("The list of manual tasks has no closing ].")
                bracketed.append(remaining.pop(0))
            descriptions += _parse_task_list(" ".join(bracketed))
        elif " " in token:
            descriptions.append(token.strip().rstrip(","))
        elif token.upper() in customers:
            keep("customer", token.upper())
        elif re.fullmatch(r"\d+(\.\d+)?", token):
            keep("hours", parse_hours(token))
        elif (day := _parse_date(token, today)) is not None:
            keep("date", day)
        else:
            raise EntryArgumentError(
                f"'{token}' is not a customer ({', '.join(customers)}), a date (2026-12-31, "
                'yesterday, fri) or a number of hours. Put manual tasks in a list: ["my task"].'
            )

    if "customer" not in values:
        raise EntryArgumentError(f"Customer is required. Valid customers: {', '.join(customers)}.")

    return EntryRequest(
        date=values.get("date", today),
        customer=values["customer"],
        hours=values.get("hours"),
        descriptions=descriptions,
    )


def _parse_date(token: str, today: date) -> date | None:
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
