"""
ABOUTME: Tests for the MoneyMonk browser client, run in a real browser against a fake MoneyMonk.
ABOUTME: Covers the reused login, where credentials may go, reading a week, and stopping when something is off.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path

import pytest
from fake_moneymonk import EMAIL, HOURS_URL, PASSWORD, TOTP_SECRET, FakeMoneyMonk, booked
from loguru import logger
from playwright.sync_api import Browser

from djin.common.errors import ConfigurationError, MoneyMonkError
from djin.features.accounting import playwright_client as client

ENTRY = {"date": "2026-12-04", "description": "Worked on the badge reader (FF-1).", "hours": 1.5}


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeMoneyMonk:
    """Send every request of the browsers that the client opens to a fake MoneyMonk."""
    site = FakeMoneyMonk()
    new_context = Browser.new_context

    def new_routed_context(browser: Browser, **options):
        context = new_context(browser, **options)
        context.route("**/*", site.answer)
        # Someone who closes the window once the dashboard is there.
        context.on("console", lambda message: message.page.close() if "dashboard" in message.text else None)
        return context

    monkeypatch.setattr(Browser, "new_context", new_routed_context)
    monkeypatch.setattr(client, "load_config", lambda: {})
    monkeypatch.setattr(client, "SCREENSHOT_DIR", tmp_path)
    monkeypatch.setattr(client, "DEFAULT_TIMEOUT", 2000)
    monkeypatch.setattr(client, "_session", None)
    settings = {
        "BASE_TIME_ENTRY_URL": HOURS_URL,
        "EMAIL": EMAIL,
        "PASSWORD": PASSWORD,
        "TOTP_SECRET": TOTP_SECRET,
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    return site


@pytest.fixture
def log() -> Iterator[Callable[[], str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="DEBUG")
    yield lambda: "".join(lines)
    logger.remove(sink)


def register(project: str = "LLM Project", **changes) -> bool:
    return client.register_hours_on_website(**{**ENTRY, "project_name": project, "headless": True, **changes})


def test_registers_the_entry_on_its_date(site):
    assert register() is True

    assert site.entries == [
        {
            "date": "2026-12-04",
            "time": "1.5",
            "project": "LLM Project",
            "client": "LetsGrow.com B.V.",
            "description": ENTRY["description"],
        }
    ]


def test_entries_and_the_login_command_share_one_login(site):
    register()
    register(date="2026-12-05")
    client.login_to_moneymonk(headless=True)

    assert len(site.logins) == 1
    assert [entry["date"] for entry in site.entries] == ["2026-12-04", "2026-12-05"]


def test_an_expired_session_logs_in_again(site):
    register()
    site.expire_session()
    register(date="2026-12-05")

    assert len(site.logins) == 2
    assert [entry["date"] for entry in site.entries] == ["2026-12-04", "2026-12-05"]


def test_the_client_decides_between_projects_with_the_same_name(site):
    register("FieldFlow", client_name="Hoogendoorn Growth Management")

    assert site.entries[0]["client"] == "Hoogendoorn Growth Management"


@pytest.mark.parametrize(
    ("project", "reason"), [("FieldFlow", "2 projects"), ("Unknown", "not found")], ids=["ambiguous", "unknown"]
)
def test_a_project_that_is_not_exactly_one_is_refused(site, project: str, reason: str):
    with pytest.raises(MoneyMonkError, match=reason):
        register(project)

    assert site.entries == []


def test_a_project_that_does_not_stay_selected_is_refused(site):
    site.ignores_choice = True

    with pytest.raises(MoneyMonkError, match="LLM Project"):
        register()

    assert site.entries == []


def test_without_the_add_button_nothing_is_clicked(site):
    site.no_add_button = True

    with pytest.raises(MoneyMonkError, match="Toevoegen"):
        register()

    assert site.entries == []


def test_an_entry_moneymonk_does_not_take_is_an_error(site, tmp_path):
    site.rejects_entries = True

    with pytest.raises(MoneyMonkError, match="Check MoneyMonk"):
        register()

    assert list(tmp_path.glob("*.png"))


def test_a_blocked_account_is_named_as_such(site):
    site.blocked = True

    with pytest.raises(MoneyMonkError, match="blocked"):
        register()

    assert len(site.logins) == 1


def test_a_wrong_password_is_tried_once(site, monkeypatch):
    monkeypatch.setenv("PASSWORD", "wrong")

    with pytest.raises(MoneyMonkError, match="Login failed"):
        register()

    assert len(site.logins) == 1


@pytest.mark.parametrize("url", ["https://moneymonk.com", "http://app.moneymonk.nl", "https://app.moneymonk.nl.evil.com"])
def test_another_address_is_refused_before_it_is_opened(site, monkeypatch, url: str):
    monkeypatch.setenv("BASE_TIME_ENTRY_URL", url)

    with pytest.raises(ConfigurationError, match="app.moneymonk.nl"):
        register()

    assert site.visited == []


def test_credentials_are_not_entered_after_a_redirect_elsewhere(site):
    site.redirect_hours_to = "https://moneymonk.com/login"

    with pytest.raises(MoneyMonkError, match="moneymonk.com"):
        register()

    assert site.logins == []


@pytest.mark.parametrize("delay", [0, 600], ids=["before the form", "after the form"])
def test_reads_the_entries_of_the_week_of_a_date(site, delay: int):
    site.entries_delay = delay
    site.booked = [
        booked("2026-12-20", 4, "AION Titan Streaming Platform Development", "AION STREAMING B.V."),
        booked("2026-12-21", 4.5, "FieldFlow", "Hoogendoorn Growth Management"),
        booked("2026-12-27", 1, "Administration", None),
    ]

    assert client.read_week(date(2026, 12, 23)) == [
        client.BookedEntry(date(2026, 12, 21), 4.5, "FieldFlow", "Hoogendoorn Growth Management"),
        client.BookedEntry(date(2026, 12, 27), 1, "Administration", ""),
    ]


def test_a_week_without_entries_is_empty(site):
    assert client.read_week(date(2026, 12, 23)) == []


def test_reading_a_week_shares_the_login_and_registers_nothing(site):
    register()
    client.read_week(date(2026, 12, 23))

    assert len(site.logins) == 1
    assert len(site.entries) == 1


def test_a_week_that_does_not_arrive_is_an_error(site):
    site.entries_status = 500

    with pytest.raises(MoneyMonkError, match="did not send the entries"):
        client.read_week(date(2026, 12, 23))


@pytest.mark.parametrize(
    "entry",
    [{}, {**booked("2026-12-21", 4, "FieldFlow", None), "entryDate": "21-12-2026"}, "FieldFlow"],
    ids=["no fields", "other date", "no object"],
)
def test_entries_that_look_different_are_an_error(site, monkeypatch, entry):
    monkeypatch.setattr(site, "answer_entries", lambda first, last: [entry])

    with pytest.raises(MoneyMonkError, match="look different"):
        client.read_week(date(2026, 12, 23))


def test_settings_from_the_env_file_are_used(site, monkeypatch):
    monkeypatch.delenv("BASE_TIME_ENTRY_URL")
    monkeypatch.setattr(client, "load_config", lambda: monkeypatch.setenv("BASE_TIME_ENTRY_URL", HOURS_URL) or {})

    assert register() is True


def test_secrets_stay_out_of_the_log(site, log, monkeypatch):
    monkeypatch.setattr(client.pyotp.TOTP, "verify", lambda *args, **options: True)
    monkeypatch.setattr(client.pyotp.TOTP, "now", lambda self: "918273")

    register()

    assert "918273" not in log()
    assert PASSWORD not in log()


def test_closing_the_window_ends_the_login_command_normally(site):
    assert client.login_to_moneymonk(headless=True) is True

    assert site.visited[-1].endswith("/dashboard")


def test_ctrl_c_closes_the_login_window_and_cancels_a_registration():
    window = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("login_window.py"))],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    watchdog = threading.Timer(25, os.killpg, (window.pid, signal.SIGKILL))
    watchdog.start()
    try:
        output = []
        for line in window.stdout:
            output.append(line.strip())
            if line.strip() in ("dashboard shown", "submitting"):
                time.sleep(0.5)  # Until djin waits for the window to be closed
                os.killpg(window.pid, signal.SIGINT)  # What Ctrl+C in a terminal does
    finally:
        watchdog.cancel()
        window.wait()

    assert output == ["dashboard shown", "closed: True", "dashboard shown", "closed: True", "submitting", "registration cancelled", "logins: 1"]
