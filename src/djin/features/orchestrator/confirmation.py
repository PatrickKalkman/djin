"""
ABOUTME: Shows a time entry before it goes to MoneyMonk and asks what to do with it.
ABOUTME: The entry can be registered, edited or cancelled.
"""

from dataclasses import dataclass, replace
from datetime import date

from prompt_toolkit import prompt
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from djin.features.orchestrator.time_entry import EntryArgumentError, parse_hours

console = Console()


@dataclass(frozen=True)
class TimeEntry:
    """A time entry as it will be registered on MoneyMonk."""

    date: date
    customer: str
    project: str
    hours: float
    description: str


def confirm_entry(entry: TimeEntry, today: date) -> TimeEntry | None:
    """Return the entry to register, with any edits, or None when it is cancelled."""
    try:
        while True:
            _show(entry, today)
            answer = _ask_yes_edit_no()
            if answer == "y":
                return entry
            if answer == "n":
                return None
            entry = _edit(entry)
    except (KeyboardInterrupt, EOFError):
        return None


def describe_date(day: date, today: date) -> str:
    """Write a date with its weekday and its distance from today."""
    days_ago = (today - day).days
    if days_ago == 0:
        distance = "today"
    elif days_ago == 1:
        distance = "yesterday"
    elif days_ago > 1:
        distance = f"{days_ago} days ago"
    elif days_ago == -1:
        distance = "tomorrow"
    else:
        distance = f"in {-days_ago} days"
    return f"{day:%A} {day.day} {day:%B %Y} ({distance})"


def _show(entry: TimeEntry, today: date) -> None:
    # Text instead of str, so that brackets in a description are not taken as markup.
    rows = Table.grid(padding=(0, 2))
    rows.add_column(style="cyan")
    rows.add_column()
    rows.add_row("Date", Text(describe_date(entry.date, today), style="bold"))
    rows.add_row("Hours", Text(f"{entry.hours:g}", style="bold"))
    rows.add_row("Customer", Text(f"{entry.customer} ({entry.project})"))
    rows.add_row("Description", Text(entry.description))
    console.print(Panel(rows, title="Register this?", border_style="cyan"))


def _ask_yes_edit_no() -> str:
    """Ask until the answer is y, e or n. Enter alone is no answer, so it never registers."""
    while True:
        answer = prompt("[y]es, [e]dit or [n]o: ").strip().lower()
        if answer in ("y", "yes", "e", "edit", "n", "no"):
            return answer[0]


def _edit(entry: TimeEntry) -> TimeEntry:
    while True:
        try:
            hours = parse_hours(prompt("Hours: ", default=f"{entry.hours:g}").strip())
            break
        except EntryArgumentError as e:
            console.print(Text(str(e), style="red"))

    description = ""
    while not description:
        description = prompt("Description: ", default=entry.description).strip()

    return replace(entry, hours=hours, description=description)
