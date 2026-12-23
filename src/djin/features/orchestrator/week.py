"""
ABOUTME: Lays out the hours that MoneyMonk has for a week, per day and customer.
ABOUTME: Marks weekdays without hours and customers that are booked twice on a day.
"""

from collections import Counter
from collections.abc import Mapping
from datetime import date, timedelta

from rich.table import Table

from djin.features.accounting.playwright_client import BookedEntry
from djin.features.orchestrator.time_entry import EntryArgumentError, parse_date

OTHER = "Other"


def parse_week_argument(tokens: list[str], today: date) -> date:
    """Return the Monday of the week that is asked for, which is this week without an argument."""
    if len(tokens) > 1:
        raise EntryArgumentError("Give one week at a time.")
    if not tokens:
        day = today
    elif tokens[0].lower() == "last":
        day = today - timedelta(days=7)
    else:
        day = parse_date(tokens[0], today)
        if day is None:
            raise EntryArgumentError(f"'{tokens[0]}' is not a week.")
    return day - timedelta(days=day.weekday())


def week_table(monday: date, entries: list[BookedEntry], customers: Mapping[str, dict], today: date) -> Table:
    """Build the table of a week. Weekend days are only in it when they have hours."""
    booked = [(entry, _customer_of(entry, customers)) for entry in entries]
    columns = list(customers)
    if any(customer == OTHER for _, customer in booked):
        columns.append(OTHER)

    table = Table(title=_title(monday), box=None, show_footer=True, padding=(0, 2))
    table.add_column("", footer="Total", style="cyan", footer_style="bold")
    for column in columns:
        total = sum(entry.hours for entry, customer in booked if customer == column)
        table.add_column(column, footer=_hours(total), justify="right", footer_style="bold")
    table.add_column(
        "Total", footer=_hours(sum(entry.hours for entry in entries)), justify="right", style="bold", footer_style="bold"
    )
    table.add_column("", style="yellow")

    for day in (monday + timedelta(days=number) for number in range(7)):
        of_day = [(entry, customer) for entry, customer in booked if entry.date == day]
        name = f"{day:%a} {day.day}"
        if of_day:
            cells = [_hours(sum(entry.hours for entry, customer in of_day if customer == column)) for column in columns]
            total = _hours(sum(entry.hours for entry, _ in of_day))
            table.add_row(name, *cells, total, _booked_twice(of_day))
        elif day.weekday() < 5:
            table.add_row(name, *[""] * (len(columns) + 1), "no hours" if day <= today else "")
    return table


def _customer_of(entry: BookedEntry, customers: Mapping[str, dict]) -> str:
    """The customer whose project, and client when it has one, is that of the entry."""
    for code, customer in customers.items():
        if customer["moneymonk_project"] in entry.project and customer.get("moneymonk_client", "") in entry.client:
            return code
    return OTHER


def _booked_twice(of_day: list[tuple[BookedEntry, str]]) -> str:
    # Two other projects on a day are two different things, so those go by their own name.
    names = Counter(f"{entry.project} {entry.client}".strip() if customer == OTHER else customer for entry, customer in of_day)
    return ", ".join(f"{name} booked {count} times" for name, count in names.items() if count > 1)


def _hours(hours: float) -> str:
    return f"{round(hours, 2):g}" if hours else "-"


def _title(monday: date) -> str:
    sunday = monday + timedelta(days=6)
    first = f"{monday.day}"
    if monday.month != sunday.month:
        first += f" {monday:%B}"
    if monday.year != sunday.year:
        first += f" {monday.year}"
    return f"Week {monday.isocalendar().week}, {first} - {sunday.day} {sunday:%B %Y}"
