"""
ABOUTME: Tests for /register-time and /work-summary, from the typed command to the browser.
ABOUTME: Only the outside world is replaced: Jira and Azure DevOps, the LLM and the browser.
"""

import shlex
from collections.abc import Callable, Iterator
from datetime import date, timedelta

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from djin.cli.commands import help_command
from djin.common.errors import MoneyMonkError
from djin.features.accounting.graph import nodes
from djin.features.orchestrator import commands

SUMMARY = "Worked on the [red] badge reader (FF-1)."
CTRL_A_CTRL_K = "\x01\x0b"  # Go to the start of the line and clear it
CTRL_C = "\x03"
CTRL_D = "\x04"


class OutsideWorld:
    """What djin asked of the task sources, the LLM and MoneyMonk."""

    def __init__(self) -> None:
        self.tasks = [{"key": "FF-1", "summary": "Badge reader"}]
        self.fetched: list[tuple[str, str]] = []
        self.summarized: list[list[dict]] = []
        self.registered: list[dict] = []
        self.website_error: str | None = None
        self.website_error_for = ""  # A part of the project name, so without one it is for every project
        self.without_tasks: str | None = None

    def fetch(self, customer: str, date_str: str) -> list[dict]:
        self.fetched.append((customer, date_str))
        return [] if customer == self.without_tasks else self.tasks

    def summarize(self, tasks: list[dict]) -> str:
        self.summarized.append(tasks)
        return SUMMARY

    def register(self, date: str, description: str, hours: float, project_name: str, client_name: str | None, headless: bool) -> bool:
        if self.website_error and self.website_error_for in project_name:
            raise MoneyMonkError(self.website_error)
        self.registered.append(
            {"date": date, "description": description, "hours": hours, "project": project_name, "client": client_name}
        )
        return True


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> OutsideWorld:
    world = OutsideWorld()
    monkeypatch.setattr(commands.orchestrator_agent, "_get_tasks_for_customer", world.fetch)
    monkeypatch.setattr(commands.orchestrator_agent._textsynth_api, "summarize_tasks", world.summarize)
    monkeypatch.setattr(nodes, "register_hours_on_website", world.register)
    return world


@pytest.fixture
def register_time(world: OutsideWorld) -> Iterator[Callable[[str, str], bool]]:
    """Run /register-time with the given arguments and the keys pressed at its prompts."""
    with create_pipe_input() as keyboard, create_app_session(input=keyboard, output=DummyOutput()):

        def run(typed: str, keys: str) -> bool:
            keyboard.send_text(keys)
            return commands.register_time_command(shlex.split(typed))

        yield run


def test_registers_what_was_shown_after_yes(world, register_time, capsys):
    assert register_time("hg 2026-12-4 6", "y\r") is True

    assert world.fetched == [("HG", "2026-12-04")]
    assert world.registered == [
        {"date": "2026-12-04", "description": SUMMARY, "hours": 6.0, "project": "FieldFlow", "client": "Hoogendoorn Growth Management"}
    ]
    shown = capsys.readouterr().out
    assert "Friday 4 December 2026" in shown
    assert SUMMARY in shown


def test_defaults_to_eight_hours_today(world, register_time):
    register_time("aion", "y\r")

    entry = world.registered[0]
    assert (entry["date"], entry["hours"], entry["project"]) == (date.today().isoformat(), 8.0, "AION Titan")


def test_says_how_far_back_the_date_is(world, register_time, capsys):
    three_days_ago = date.today() - timedelta(days=3)

    register_time(f"hg {three_days_ago.isoformat()}", "n\r")

    assert "3 days ago" in capsys.readouterr().out


@pytest.mark.parametrize("keys", ["n\r", CTRL_C, CTRL_D, "e\r" + CTRL_C], ids=["no", "ctrl-c", "ctrl-d", "ctrl-c in edit"])
def test_cancelling_registers_nothing(world, register_time, capsys, keys: str):
    assert register_time("hg 6", keys) is False

    assert world.registered == []
    assert "Nothing registered" in capsys.readouterr().out


def test_enter_alone_does_not_register(world, register_time):
    register_time("hg 6", "\r\rn\r")

    assert world.registered == []


def test_edited_hours_and_description_are_registered(world, register_time, capsys):
    register_time("hg 6", f"e\r{CTRL_A_CTRL_K}4.5\r{CTRL_A_CTRL_K}Workshop in Vlaardingen\ry\r")

    assert (world.registered[0]["hours"], world.registered[0]["description"]) == (4.5, "Workshop in Vlaardingen")
    assert "Workshop in Vlaardingen" in capsys.readouterr().out


def test_edit_keeps_what_is_left_as_it_is(world, register_time):
    register_time("hg 6", "e\r\r\ry\r")

    assert (world.registered[0]["hours"], world.registered[0]["description"]) == (6.0, SUMMARY)


def test_edit_asks_again_for_hours_it_cannot_read_and_an_empty_description(world, register_time):
    register_time("hg 6", f"e\r{CTRL_A_CTRL_K}lots\r{CTRL_A_CTRL_K}5\r{CTRL_A_CTRL_K}\r{CTRL_A_CTRL_K}Demo\ry\r")

    assert (world.registered[0]["hours"], world.registered[0]["description"]) == (5.0, "Demo")


def test_manual_tasks_are_summarized_with_the_fetched_ones(world, register_time):
    register_time('hg 5 ["Meeting AI native team"]', "y\r")

    assert [task["summary"] for task in world.summarized[0]] == ["Badge reader", "Meeting AI native team"]


def test_unreadable_date_stops_before_anything_is_fetched(world, register_time, capsys):
    assert register_time("aion 15-12-2026 8", "") is False

    assert (world.fetched, world.registered) == ([], [])
    shown = capsys.readouterr().out
    assert "15-12-2026" in shown
    assert "Usage: /register-time" in shown


def test_without_tasks_there_is_nothing_to_confirm(world, register_time, capsys):
    world.tasks = []

    assert register_time("hg 6", "") is False

    assert world.registered == []
    assert "No tasks were found" in capsys.readouterr().out


def test_failed_registration_shows_the_reason_and_the_description(world, register_time, capsys):
    world.website_error = "Login failed. Still on login or TOTP screen."

    assert register_time("hg 6", "y\r") is False

    shown = capsys.readouterr().out
    assert "Login failed" in shown
    assert SUMMARY in shown


def test_several_customers_are_registered_after_one_yes(world, register_time, capsys):
    assert register_time("lg 3 hg 5 2026-12-4", "y\r") is True

    assert [(entry["date"], entry["project"], entry["hours"]) for entry in world.registered] == [
        ("2026-12-04", "LLM Project", 3.0),
        ("2026-12-04", "FieldFlow", 5.0),
    ]
    shown = capsys.readouterr().out
    assert shown.count("Friday 4 December 2026") == 1
    assert "LG (LLM Project)" in shown
    assert "HG (FieldFlow)" in shown


def test_cancelling_several_customers_registers_none(world, register_time):
    assert register_time("lg 3 hg 5", "n\r") is False

    assert world.registered == []


def test_edit_goes_through_every_customer(world, register_time):
    register_time("lg 3 hg 5", f"e\r{CTRL_A_CTRL_K}2\r\r{CTRL_A_CTRL_K}6\r{CTRL_A_CTRL_K}Demo\ry\r")

    assert [(entry["hours"], entry["description"]) for entry in world.registered] == [(2.0, SUMMARY), (6.0, "Demo")]


def test_manual_tasks_go_to_their_own_customer(world, register_time):
    register_time('lg 3 ["Demo"] hg 5 ["Team meeting"]', "y\r")

    assert [[task["summary"] for task in tasks] for tasks in world.summarized] == [
        ["Badge reader", "Demo"],
        ["Badge reader", "Team meeting"],
    ]


def test_one_customer_without_tasks_registers_none(world, register_time, capsys):
    world.without_tasks = "HG"

    assert register_time("lg 3 hg 5", "") is False

    assert world.registered == []
    assert "No tasks were found for HG" in " ".join(capsys.readouterr().out.split())


def test_a_failure_stops_and_names_what_was_not_tried(world, register_time, capsys):
    world.website_error, world.website_error_for = "MoneyMonk did not confirm the entry.", "LLM"

    assert register_time("aion 8 lg 3 hg 5", "y\r") is False

    assert [entry["project"] for entry in world.registered] == ["AION Titan"]
    shown = " ".join(capsys.readouterr().out.split())
    assert "Successfully registered 8 hours for AION" in shown
    assert "did not confirm" in shown
    assert "Not tried: 5 hours for HG" in shown


def test_work_summary_refuses_several_customers(world, capsys):
    assert commands.work_summary_command(["lg", "3", "hg", "5"]) is False

    assert world.fetched == []
    assert "Usage: /work-summary" in capsys.readouterr().out


def test_work_summary_reads_the_date_after_the_customer(world, capsys):
    assert commands.work_summary_command(["aion", "2026-12-15"]) is True

    assert world.fetched == [("AION", "2026-12-15")]
    assert SUMMARY in capsys.readouterr().out


def test_work_summary_refuses_hours(world, capsys):
    assert commands.work_summary_command(["aion", "4"]) is False

    assert world.fetched == []
    assert "Usage: /work-summary" in capsys.readouterr().out


def test_help_shows_the_optional_arguments(capsys):
    commands.register_orchestrator_commands()

    help_command(["work-summary"])
    help_command(["register-time"])

    shown = capsys.readouterr().out
    assert commands.WORK_SUMMARY_USAGE in " ".join(shown.split())
    assert commands.REGISTER_TIME_USAGE in " ".join(shown.split())
