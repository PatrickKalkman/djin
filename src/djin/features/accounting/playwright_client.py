"""
ABOUTME: Playwright-based client for registering hours on MoneyMonk, and reading them back.
ABOUTME: Handles login (with TOTP), the hour entry form and the entries of a week.
"""

import contextlib
import os
import signal
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import keyring
import pyotp
from loguru import logger
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Response, StorageState, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from djin.common.config import SERVICE_NAME, load_config
from djin.common.errors import LOG_DIR, ConfigurationError, MoneyMonkError

# The only site the credentials may be entered on.
MONEYMONK_HOST = "app.moneymonk.nl"

# Goes to the dashboard, or to the login form when not logged in. The login page itself shows
# its form for a moment with a valid session too, so it cannot tell whether a login is needed.
START_URL = f"https://{MONEYMONK_HOST}/"

# How long to wait for the page to show what is expected next (in milliseconds)
DEFAULT_TIMEOUT = 15 * 1000

SCREENSHOT_DIR = LOG_DIR / "logs"

EMAIL_INPUT = "#email"
TOTP_INPUT = "#tfaCode"
BUTTON = "button[data-testid='button']"
MENU_LINK = "a[href*='/administrations/']"  # Only there when logged in
TIME_INPUT = "input#time"
DESCRIPTION_INPUT = "input#description"
ADD_BUTTON = f"{BUTTON}:has-text('Toevoegen')"

# The cookies of the last login, used by every browser djin opens until it quits. MoneyMonk
# blocks the account after about five logins in five minutes. They are kept in memory only,
# because they give access to the bookkeeping.
_session: StorageState | None = None


@dataclass(frozen=True)
class BookedEntry:
    """A time entry as MoneyMonk has it."""

    date: Date
    hours: float
    project: str
    client: str


def _get_moneymonk_credentials() -> dict[str, str]:
    """Loads MoneyMonk credentials from the environment, or else from config and keyring."""
    config = load_config()  # Also loads the .env files into the environment
    mm_config = config.get("moneymonk", {})

    username = os.environ.get("EMAIL") or mm_config.get("username")
    if not username:
        raise ConfigurationError("MoneyMonk username not configured. Please run 'djin --setup' or edit config.")

    # Keys as used in config setup
    password = os.environ.get("PASSWORD") or keyring.get_password(SERVICE_NAME, f"moneymonk_password_{username}")
    if not password:
        raise ConfigurationError("MoneyMonk password not found in keyring. Please run 'djin --setup' to configure it.")
    totp_secret = os.environ.get("TOTP_SECRET") or keyring.get_password(SERVICE_NAME, f"moneymonk_totp_{username}")
    if not totp_secret:
        raise ConfigurationError(
            "MoneyMonk TOTP secret not found in keyring. Please run 'djin --setup' to configure it."
        )

    return {"username": username, "password": password, "totp_secret": totp_secret}


def _is_moneymonk(url: str) -> bool:
    parts = urlparse(url)
    return parts.scheme == "https" and parts.hostname == MONEYMONK_HOST


def _hours_url(date: str) -> str:
    """The address of the hours page of a date (YYYY-MM-DD)."""
    base_time_entry_url = os.environ.get("BASE_TIME_ENTRY_URL")
    if not base_time_entry_url:
        raise ConfigurationError("BASE_TIME_ENTRY_URL not set in environment. Please add it to your .env file.")
    if not _is_moneymonk(base_time_entry_url):
        raise ConfigurationError(f"BASE_TIME_ENTRY_URL is '{base_time_entry_url}', not on {START_URL}.")
    return f"{base_time_entry_url}?date={date}"


@contextlib.contextmanager
def _interrupt_after_browser() -> Iterator[None]:
    """
    Raise the KeyboardInterrupt of a Ctrl+C once the browser is gone.

    Raised right away, it would land inside Playwright's event loop, and Playwright then
    waits forever. Ctrl+C in a terminal ends the browser too, which ends any waiting.
    """
    interrupted = False

    def remember(signum: int, frame: object) -> None:
        nonlocal interrupted
        interrupted = True

    previous = signal.signal(signal.SIGINT, remember)
    try:
        yield
    except Exception as e:
        if interrupted:
            raise KeyboardInterrupt from e
        raise
    finally:
        signal.signal(signal.SIGINT, previous)


@contextlib.contextmanager
def playwright_context(headless: bool = False) -> Iterator[Page]:
    """Provides a page in a new browser, logged in when there was a login before."""
    with _interrupt_after_browser(), sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=headless)
        except PlaywrightError as e:
            logger.error(f"Playwright setup failed: {e}")
            raise MoneyMonkError(f"Failed to initialize Playwright browser: {e}") from e
        logger.info(f"Playwright browser launched (headless={headless}).")
        try:
            page = browser.new_context(storage_state=_session).new_page()
            page.set_default_timeout(DEFAULT_TIMEOUT)
            yield page
        finally:
            # The browser can be gone already, closed by hand or by Ctrl+C. Playwright reports
            # the loss of its driver as a plain Exception.
            with contextlib.suppress(Exception):
                browser.close()


@contextlib.contextmanager
def _browser_errors(action: str) -> Iterator[None]:
    """Raise whatever goes wrong in the browser during an action as a MoneyMonkError."""
    try:
        yield
    except (ConfigurationError, MoneyMonkError) as e:
        logger.error(f"MoneyMonk {action} failed: {e}")
        raise
    except PlaywrightError as e:
        logger.error(f"A Playwright error occurred during {action}: {e}")
        raise MoneyMonkError(f"A browser automation error occurred during {action}: {e}") from e


@contextlib.contextmanager
def _expecting(page: Page, message: str, screenshot: str) -> Iterator[None]:
    """Raise a MoneyMonkError with this message when the page does not show what is waited for."""
    try:
        yield
    except PlaywrightTimeoutError as e:
        logger.error(f"{message} {e}")
        raise MoneyMonkError(f"{message} Screenshot: {_screenshot(page, screenshot)}") from e


def _screenshot(page: Page, name: str) -> str:
    path = SCREENSHOT_DIR / f"{name}.png"
    page.screenshot(path=str(path))  # Creates the directory when needed
    logger.debug(f"Screenshot saved to: {path}")
    return str(path)


def _open_page(page: Page, url: str, ready: str, credentials: dict[str, str]) -> None:
    """Open a MoneyMonk page, logging in only when MoneyMonk asks for it."""
    with _expecting(page, "MoneyMonk did not open.", "page_not_opened"):
        page.goto(url)
        page.locator(f"{ready}, {EMAIL_INPUT}").first.wait_for()
    if page.locator(EMAIL_INPUT).is_visible():
        _log_in(page, credentials)
        with _expecting(page, "MoneyMonk did not open after the login.", "page_not_opened"):
            page.goto(url)  # The login does not return to the date that was asked for
            page.locator(ready).first.wait_for()
    else:
        logger.info("Already logged in, using the session of the last login.")


def _log_in(page: Page, credentials: dict[str, str]) -> None:
    """Log in on the login form that the page shows, and keep the session."""
    global _session

    if not _is_moneymonk(page.url):
        raise MoneyMonkError(f"The login form is on '{page.url}', not on {MONEYMONK_HOST}. Nothing was entered.")

    logger.info("Logging in...")
    with _expecting(page, "Login failed. MoneyMonk does not ask for the TOTP code.", "login_failure"):
        page.fill(EMAIL_INPUT, credentials["username"])
        page.fill("#password", credentials["password"])
        page.click(BUTTON)
        blocked = page.get_by_text("geblokkeerd")
        page.locator(TOTP_INPUT).or_(blocked).first.wait_for()
    if blocked.first.is_visible():
        _screenshot(page, "login_failure")
        raise MoneyMonkError("MoneyMonk blocked the account after too many logins. Try again in 5 minutes.")

    with _expecting(page, "Login failed. MoneyMonk does not accept the TOTP code.", "login_failure"):
        page.fill(TOTP_INPUT, pyotp.TOTP(credentials["totp_secret"]).now())
        page.click(BUTTON)
        page.locator(MENU_LINK).first.wait_for()

    _session = page.context.storage_state()
    logger.info("Login successful.")


def login_to_moneymonk(headless: bool = False) -> bool:
    """
    Opens a browser that is logged into MoneyMonk, and waits until it is closed.

    Args:
        headless: Run the browser in headless mode (default False).

    Returns:
        True when the window was closed, or Ctrl+C was pressed.

    Raises:
        ConfigurationError: If credentials are not configured.
        MoneyMonkError: If login fails due to Playwright or website issues.
    """
    with contextlib.suppress(KeyboardInterrupt), _browser_errors("login"):
        credentials = _get_moneymonk_credentials()
        with playwright_context(headless=headless) as page:
            _open_page(page, START_URL, MENU_LINK, credentials)
            logger.info("Browser is now open and logged in. Close it, or press Ctrl+C in the terminal.")
            while not page.is_closed():
                try:
                    page.wait_for_timeout(500)
                except PlaywrightError:
                    break  # The window was closed during the wait
    return True


def register_hours_on_website(
    date: str,
    description: str,
    hours: float,
    project_name: str = "AION Titan Streaming Platform Development",
    client_name: str | None = None,
    headless: bool = True,
) -> bool:
    """
    Registers hours on MoneyMonk using Playwright, logging in when needed.

    Args:
        date: The date for the hour registration (YYYY-MM-DD).
        description: The description of the work performed.
        hours: The number of hours to register.
        project_name: The MoneyMonk project to register hours against, or a part of its name.
        client_name: The client of the project, for a project name that several clients have.
        headless: Run the browser in headless mode (default True).

    Returns:
        True if registration was successful.

    Raises:
        ConfigurationError: If credentials or necessary URLs are not configured.
        MoneyMonkError: If login or registration fails due to Playwright or website issues.
    """
    logger.info(f"Attempting to register {hours} hours for {date} via Playwright (headless={headless})...")

    with _browser_errors("hour registration"):
        credentials = _get_moneymonk_credentials()
        hours_url = _hours_url(date if date else datetime.now().strftime("%Y-%m-%d"))
        with playwright_context(headless=headless) as page:
            _open_page(page, hours_url, TIME_INPUT, credentials)
            _fill_entry(page, description, hours, project_name, client_name)
            _submit_entry(page, description)
    return True


def _fill_entry(page: Page, description: str, hours: float, project_name: str, client_name: str | None) -> None:
    """Fill in the time entry form, and stop unless exactly one project matches."""
    logger.debug(f"Filling hours: {hours}")
    page.fill(TIME_INPUT, str(hours))

    project = f"'{project_name}'" + (f" of '{client_name}'" if client_name else "")
    logger.debug(f"Selecting project {project} from dropdown")
    with _expecting(page, "The list of projects did not open.", "project_selection_failed"):
        page.click("div.react-select__control >> nth=0")
        options = page.locator("div[class*='react-select__option']")
        options.first.wait_for()
    matching = options.filter(has_text=project_name)
    if client_name:
        matching = matching.filter(has_text=client_name)
    if matching.count() != 1:
        found = f"matches {matching.count()} projects" if matching.count() else "was not found"
        _screenshot(page, "project_selection_failed")
        raise MoneyMonkError(f"Project {project} {found} in MoneyMonk. Nothing was registered.")

    with _expecting(page, f"Project {project} did not stay selected.", "project_selection_verification_failed"):
        matching.click()
        page.locator("div[class*='react-select__single-value']").filter(has_text=project_name).first.wait_for()

    logger.debug(f"Filling description: {description}")
    page.fill(DESCRIPTION_INPUT, description)


def _submit_entry(page: Page, description: str) -> None:
    """Add the entry, and check that MoneyMonk took it."""
    _screenshot(page, "before_submit")
    with _expecting(page, "The 'Toevoegen' button is missing or not active.", "submit_button_not_found"):
        page.click(ADD_BUTTON)  # Waits until it is active, which is when the project's task has loaded

    # The button gets another text once the form is empty again.
    message = "MoneyMonk did not confirm the entry. Check MoneyMonk before you register it again."
    with _expecting(page, message, "submit_not_confirmed"):
        page.locator(ADD_BUTTON).wait_for(state="hidden")
        page.get_by_text(description).first.wait_for()

    _screenshot(page, "after_submit")
    logger.info(f"Hour registration successful. Found the entry with description: '{description}'")


def read_week(day: Date) -> list[BookedEntry]:
    """
    Reads the time entries of the week of a date, from Monday to Sunday.

    The hours page of a date receives the entries of the whole week as JSON from MoneyMonk.
    That answer is read, not what the page shows.

    Raises:
        ConfigurationError: If credentials or necessary URLs are not configured.
        MoneyMonkError: If the login fails, or the entries do not arrive as expected.
    """
    monday = (day - timedelta(days=day.weekday())).isoformat()
    logger.info(f"Reading the time entries of the week of {monday}...")

    def has_entries(response: Response) -> bool:
        url = urlparse(response.url)
        return (
            _is_moneymonk(response.url)
            and url.path.endswith("/time-entries")
            and parse_qs(url.query).get("startEntryDate") == [monday]
            and response.ok
        )

    with _browser_errors("reading of a week"):
        credentials = _get_moneymonk_credentials()
        hours_url = _hours_url(day.isoformat())
        with playwright_context(headless=True) as page:
            answers: list[Response] = []
            page.on("response", lambda response: answers.append(response) if has_entries(response) else None)
            _open_page(page, hours_url, TIME_INPUT, credentials)
            with _expecting(page, "MoneyMonk did not send the entries of the week.", "week_not_read"):
                answer = answers[-1] if answers else page.wait_for_event("response", has_entries)
            return _parse_entries(answer)


def _parse_entries(answer: Response) -> list[BookedEntry]:
    try:
        return [
            BookedEntry(
                date=Date.fromisoformat(entry["entryDate"]),
                hours=entry["timeWorkedInSeconds"] / 3600,
                project=entry["project"]["name"],
                client=(entry["project"]["contact"] or {}).get("name") or "",
            )
            for entry in answer.json()
        ]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise MoneyMonkError(f"The entries that MoneyMonk sent look different than djin expects: {e!r}") from e
