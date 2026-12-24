"""
ABOUTME: Command handlers for orchestrator operations.
ABOUTME: Registers CLI commands for task overview, work summary, time registration, and the hours of a week.
"""

import logging
import os
from datetime import date
from typing import List

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from djin.cli.commands import register_command
from djin.common.config import load_config
from djin.common.errors import DjinError, handle_error
from djin.features.accounting.api import get_accounting_api
from djin.features.orchestrator.agent import CUSTOMERS, OrchestratorAgent
from djin.features.orchestrator.confirmation import TimeEntry, confirm_entries
from djin.features.orchestrator.time_entry import EntryArgumentError, parse_entry_arguments
from djin.features.orchestrator.week import parse_week_argument, week_table

# Create console and agent
console = Console()
orchestrator_agent = OrchestratorAgent()
logger = logging.getLogger("djin.orchestrator.commands")  # Define logger at module level

DEFAULT_HOURS = 8.0
VALID_CUSTOMERS = "|".join(CUSTOMERS)
WORK_SUMMARY_USAGE = f"Usage: /work-summary <{VALID_CUSTOMERS}> [date]"
REGISTER_TIME_USAGE = (
    f"Usage: /register-time <{VALID_CUSTOMERS}> [date] [hours] [[\"manual task\", ...]], in any order. "
    "A date is 2026-12-31, yesterday or a weekday such as fri. "
    "For several customers, put the hours and tasks after each of them: lg 3 hg 5."
)

WEEK_USAGE = "Usage: /week [last|date]. A date is 2026-12-31, yesterday or a weekday such as fri, and stands for its week."


def overview_command(args: List[str]) -> bool:
    """Show an overview of tasks."""
    try:
        console.print("[cyan]Fetching task overview...[/cyan]")
        overview = orchestrator_agent.get_task_overview()

        table = Table(title="Task Overview")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", style="magenta")  # Changed style for visibility

        # Add rows for each metric
        table.add_row("Active Tasks", str(overview.get("active_count", "N/A")))
        table.add_row("To Do Tasks", str(overview.get("todo_count", "N/A")))
        table.add_row("Completed (Last 7 Days)", str(overview.get("completed_count", "N/A")))

        # Format time spent safely
        total_seconds = overview.get("total_time_spent", 0)
        hours, remainder = divmod(total_seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        time_spent = f"{int(hours)}h {int(minutes)}m" if hours > 0 else f"{int(minutes)}m"
        table.add_row("Total Time Spent (Active/Completed)", time_spent)

        console.print(table)
        return True
    except DjinError as e:
        # Handle errors raised by the agent (e.g., failed task fetching)
        handle_error(e)
        return False
    except Exception as e:
        # Handle unexpected errors in the command itself
        logger.error(f"Unexpected error in overview command: {e}", exc_info=True)
        console.print("[bold red]An unexpected error occurred while fetching the overview.[/bold red]")
        return False


def work_summary_command(args: List[str]) -> bool:
    """Generate a summary of tasks worked on for a specific date and customer."""
    try:
        try:
            request, *others = parse_entry_arguments(args, CUSTOMERS, today=date.today())
            if others or request.hours is not None or request.descriptions:
                raise EntryArgumentError("A work summary takes a date and a customer only.")
        except EntryArgumentError as e:
            _print_argument_error(e, WORK_SUMMARY_USAGE)
            return False

        display_date = request.date.isoformat()
        console.print(f"[cyan]Generating work summary for {request.customer} on {display_date}...[/cyan]")
        summary_or_message = orchestrator_agent.generate_work_summary(display_date, customer=request.customer)

        if "No tasks found" in summary_or_message:
            console.print(f"[yellow]{summary_or_message}[/yellow]")
        else:
            console.print(
                Panel(
                    Text(summary_or_message),
                    title=f"Work Summary - {request.customer} ({display_date})",
                    border_style="blue",
                )
            )

        return True
    except DjinError as e:
        handle_error(e)
        return False
    except Exception as e:
        logger.error(f"Unexpected error in work-summary command: {e}", exc_info=True)
        console.print("[bold red]An unexpected error occurred while generating the work summary.[/bold red]")
        return False


def register_time_command(args: List[str]) -> bool:
    """Register time for one or more customers with auto-generated work summaries, after confirmation.

    Manual task descriptions are merged with the tasks fetched from Jira/ADO before
    the summary is generated, so hours can be registered even when no tasks are found.
    """
    try:
        today = date.today()
        try:
            requests = parse_entry_arguments(args, CUSTOMERS, today=today)
        except EntryArgumentError as e:
            _print_argument_error(e, REGISTER_TIME_USAGE)
            return False

        entries = []
        for request in requests:
            display_date = request.date.isoformat()
            console.print(f"[cyan]Summarizing the work for {request.customer} on {display_date}...[/cyan]")
            summary = orchestrator_agent.generate_work_summary(
                display_date, customer=request.customer, manual_descriptions=request.descriptions
            )
            if "No tasks found" in summary:
                console.print(
                    f"[yellow]Cannot register time: No tasks were found for {request.customer} on {display_date}.\n"
                    f"Please verify the date or add a manual task.[/yellow]"
                )
                return False
            entries.append(
                TimeEntry(
                    date=request.date,
                    customer=request.customer,
                    project=CUSTOMERS[request.customer]["moneymonk_project"],
                    hours=DEFAULT_HOURS if request.hours is None else request.hours,
                    description=summary,
                )
            )

        entries = confirm_entries(entries, today=today)
        if entries is None:
            console.print("[yellow]Nothing registered.[/yellow]")
            return False

        for number, entry in enumerate(entries, start=1):
            if not _register(entry):
                not_tried = [f"{other.hours:g} hours for {other.customer}" for other in entries[number:]]
                if not_tried:
                    console.print(f"[yellow]Not tried: {', '.join(not_tried)}.[/yellow]")
                return False
        return True

    except DjinError as e:
        handle_error(e)
        return False
    except Exception as e:
        logger.error(f"Unexpected error in register-time command: {e}", exc_info=True)
        console.print("[bold red]An unexpected error occurred while registering time.[/bold red]")
        return False


def week_command(args: List[str]) -> bool:
    """Show the hours that MoneyMonk has for a week, per day and customer."""
    try:
        today = date.today()
        try:
            monday = parse_week_argument(args, today)
        except EntryArgumentError as e:
            _print_argument_error(e, WEEK_USAGE)
            return False

        console.print("[cyan]Reading the hours from MoneyMonk...[/cyan]")
        console.print(week_table(monday, get_accounting_api().read_week(monday), CUSTOMERS, today))
        return True
    except DjinError as e:
        handle_error(e)
        return False
    except Exception as e:
        logger.error(f"Unexpected error in week command: {e}", exc_info=True)
        console.print("[bold red]An unexpected error occurred while reading the week.[/bold red]")
        return False


def _register(entry: TimeEntry) -> bool:
    """Register a confirmed entry on MoneyMonk, and show how that went."""
    display_date = entry.date.isoformat()
    what = f"{entry.hours:g} hours for {entry.customer} on {display_date}"
    console.print(f"[cyan]Registering {what}...[/cyan]")
    result = orchestrator_agent.register_hours(
        display_date, entry.hours, customer=entry.customer, description=entry.description
    )
    if result["success"]:
        console.print(f"[green]Successfully registered {what}.[/green]")
        return True

    message = Text()
    message.append(f"Registration failed: {result['error']}\n\n", style="red")
    message.append("Description: ", style="cyan")
    message.append(entry.description)
    console.print(Panel(message, title=f"Time Registration Failed - {entry.customer}", border_style="red"))
    return False


def _print_argument_error(error: EntryArgumentError, usage: str) -> None:
    # Text instead of str, so that brackets are not taken as markup.
    console.print(Text(f"{error}\n{usage}", style="red"))


def whoami_command(args: List[str]) -> bool:
    """Show which Jira and Azure DevOps accounts djin is authenticated as."""
    console.print()
    console.print("[bold cyan]Jira[/bold cyan]")
    try:
        config = load_config()
        jira_config = config.get("jira", {}) or {}
        console.print(f"  URL:             {jira_config.get('url') or '(not configured)'}")
        console.print(f"  Configured user: {jira_config.get('username') or '(not configured)'}")

        from djin.features.tasks.jira_client import get_jira_client

        jira = get_jira_client()
        me = jira.myself() or {}
        display_name = me.get("displayName") or "?"
        email = me.get("emailAddress") or "?"
        account_id = me.get("accountId") or "?"
        console.print(f"  Resolved user:   {display_name} <{email}> [accountId: {account_id}]")
    except Exception as e:
        console.print(f"  [red]Failed to resolve Jira identity: {e}[/red]")

    console.print()
    console.print("[bold cyan]Azure DevOps[/bold cyan]")
    if not os.environ.get("ADO_PAT"):
        console.print("  [yellow]ADO_PAT environment variable not set[/yellow]")
    else:
        ado_orgs = sorted({
            cfg["ado_org"]
            for cfg in CUSTOMERS.values()
            if cfg.get("task_source") == "ado" and cfg.get("ado_org")
        })
        if not ado_orgs:
            console.print("  [yellow]No ADO orgs configured in CUSTOMERS[/yellow]")
        else:
            from djin.features.tasks.ado_client import get_current_user

            for org in ado_orgs:
                try:
                    user = get_current_user(org)
                    console.print(f"  Org:             {org}")
                    console.print(
                        f"  Resolved user:   {user['displayName'] or '?'} <{user['email'] or '?'}>"
                    )
                except Exception as e:
                    console.print(f"  [red]{org}: {e}[/red]")

    console.print()
    return True


def register_orchestrator_commands():
    """Registers all commands related to the orchestrator feature."""
    # logger is defined at module level

    commands_to_register = {
        "overview": (overview_command, "Show an overview of your tasks"),
        "work-summary": (
            work_summary_command,
            f"Generate a work summary ({escape(WORK_SUMMARY_USAGE)})",
        ),
        "register-time": (
            register_time_command,
            f"Register time with auto-generated summary ({escape(REGISTER_TIME_USAGE)})",
        ),
        "week": (week_command, f"Show the registered hours of a week ({escape(WEEK_USAGE)})"),
        "whoami": (
            whoami_command,
            "Show which Jira and Azure DevOps accounts djin is authenticated as",
        ),
    }
    for name, (func, help_text) in commands_to_register.items():
        register_command(name, func, help_text)
    logger.info(f"Orchestrator commands registered: {list(commands_to_register.keys())}")
