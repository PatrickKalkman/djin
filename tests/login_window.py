"""
ABOUTME: Opens the browser three times against a fake MoneyMonk, for the Ctrl+C test.
ABOUTME: A separate program, because Ctrl+C goes to a whole process group.
"""

import os
import signal

from fake_moneymonk import EMAIL, HOURS_URL, PASSWORD, TOTP_SECRET, FakeMoneyMonk
from playwright.sync_api import Browser, BrowserType

from djin.features.accounting import playwright_client as client
from djin.features.orchestrator import commands

# A shell can start the tests with Ctrl+C ignored, and that would be inherited here.
signal.signal(signal.SIGINT, signal.default_int_handler)

site = FakeMoneyMonk()
new_context = Browser.new_context


def new_routed_context(browser: Browser, **options):
    context = new_context(browser, **options)
    context.route("**/*", site.answer)
    context.on("console", lambda message: print(message.text, flush=True))
    return context


Browser.new_context = new_routed_context
client.load_config = lambda: {}
launch = BrowserType.launch
BrowserType.launch = lambda browser_type, headless: launch(browser_type, headless=True)
os.environ.update(BASE_TIME_ENTRY_URL=HOURS_URL, EMAIL=EMAIL, PASSWORD=PASSWORD, TOTP_SECRET=TOTP_SECRET)
for _ in range(2):
    print("closed:", client.login_to_moneymonk(headless=True), flush=True)

site.no_add_button = True  # Keeps the registration waiting until Ctrl+C
submit = client._submit_entry
client._submit_entry = lambda *args: (print("submitting", flush=True), submit(*args))
try:
    commands.orchestrator_agent.register_hours("2026-12-04", 4, "HG", "Badge reader")
except KeyboardInterrupt:
    print("registration cancelled", flush=True)
print("logins:", len(site.logins), flush=True)
