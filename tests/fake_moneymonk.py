"""
ABOUTME: A stand-in for the MoneyMonk website, served to a real browser by the tests.
ABOUTME: Copies how the site behaved on 2026-12-23: login with TOTP, the time entry form and a week's entries.
"""

import json
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

import pyotp
from playwright.sync_api import Route

HOST = "app.moneymonk.nl"
HOURS_URL = f"https://{HOST}/v2/administrations/1/time/entry"
EMAIL = "someone@example.com"
PASSWORD = "correct horse"
TOTP_SECRET = pyotp.random_base32()

LOGIN_PAGE = """
<div id="login">
  <input id="email"><input id="password" type="password"><button data-testid="button">Inloggen</button>
</div>
<script>
const post = (path, data) => fetch(path, {method: "POST", body: JSON.stringify(data)}).then(r => r.json());
const login = document.getElementById("login");
// With a session the form is there for a moment, before the site goes to the dashboard
if (document.cookie.includes("Authorization=" + SESSION))
  setTimeout(() => location.href = "/v2/administrations/1/dashboard", 200);
login.querySelector("button").onclick = async () => {
  const email = document.getElementById("email").value, password = document.getElementById("password").value;
  const answer = await post("/fake/login", {email, password});
  if (answer.blocked) login.querySelector("button").innerText = "Je account is 5 minuten geblokkeerd";
  if (!answer.ok) return;
  login.innerHTML = '<input id="tfaCode"><button data-testid="button">Inloggen</button>';
  login.querySelector("button").onclick = async () => {
    const checked = await post("/fake/totp", {code: document.getElementById("tfaCode").value});
    if (!checked.ok) return;
    document.cookie = "Authorization=" + SESSION + "; path=/; Secure";
    location.href = "/v2/administrations/1/time/entry";  // The date that was asked for is lost
  };
};
</script>
"""

START_PAGE = """
<script>
const loggedIn = document.cookie.includes("Authorization=" + SESSION);
location.href = loggedIn ? "/v2/administrations/1/dashboard" : "/v2/authenticate";
</script>
"""

DASHBOARD_PAGE = """
<a href="/v2/administrations/1/dashboard">Dashboard</a>
<script>
if (!document.cookie.includes("Authorization=" + SESSION)) location.href = "/v2/authenticate";
else setTimeout(() => console.log("dashboard shown"), 100);
</script>
"""

HOURS_PAGE = """
<a href="/v2/administrations/1/dashboard">Dashboard</a><div id="app"></div>
<script>
const app = document.getElementById("app");
if (!document.cookie.includes("Authorization=" + SESSION)) location.href = "/v2/authenticate";
else { setTimeout(showForm, 100); setTimeout(fetchWeek, SITE.entries_delay); }
function fetchWeek() {
  // The page reads the week, from Monday to Sunday, of the date it was opened with
  const monday = new Date(new URLSearchParams(location.search).get("date") || Date.now());
  monday.setUTCDate(monday.getUTCDate() - (monday.getUTCDay() + 6) % 7);
  const sunday = new Date(monday);
  sunday.setUTCDate(sunday.getUTCDate() + 6);
  const day = d => d.toISOString().slice(0, 10);
  fetch(`/api/v2/administrations/1/time-entries?userId=1&startEntryDate=${day(monday)}&endEntryDate=${day(sunday)}`);
}
function showForm() {
  app.innerHTML = `<input id="time">
    <div class="react-select__control">Alle projecten</div><div id="options"></div><div id="task"></div>
    <input id="description"><button data-testid="button" disabled>Start timer</button><div id="entries"></div>`;
  const time = document.getElementById("time"), description = document.getElementById("description");
  const control = app.querySelector(".react-select__control"), options = document.getElementById("options");
  const button = app.querySelector("button");
  let chosen = null, task = null;
  const update = () => {
    button.innerText = time.value && !SITE.no_add_button ? "Toevoegen" : "Start timer";
    button.disabled = !(time.value && task);
  };
  time.oninput = update;
  control.onclick = () => setTimeout(() => {
    options.innerHTML = "";
    for (const [project, client] of SITE.projects) {
      const option = document.createElement("div");
      option.className = "react-select__option";
      option.innerHTML = `<div>${project}</div><div>${client}</div>`;
      option.onclick = () => {
        options.innerHTML = "";
        if (SITE.ignores_choice) return;
        chosen = {project, client};
        control.innerHTML = `<div class="react-select__single-value">${project}</div>`;
        setTimeout(() => { task = "Algemeen"; update(); }, 300);
      };
      options.append(option);
    }
  }, 50);
  button.onclick = async () => {
    const date = new URLSearchParams(location.search).get("date");
    const entry = {date, time: time.value, ...chosen, description: description.value};
    const answer = await fetch("/fake/entries", {method: "POST", body: JSON.stringify(entry)}).then(r => r.json());
    if (!answer.ok) return;
    document.getElementById("entries").innerText = "Algemeen - " + description.value;
    time.value = description.value = ""; update();
  };
}
</script>
"""


def booked(day: str, hours: float, project: str, client: str | None) -> dict:
    """An entry as MoneyMonk's own page receives it, without the fields that djin has no use for."""
    contact = {"id": 1, "type": "company", "name": client, "consumerName": None} if client else None
    return {
        "id": 1,
        "project": {"id": 1, "name": project, "contact": contact},
        "timeWorkedInSeconds": int(hours * 3600),
        "description": "Worked on something.",
        "entryDate": day,
    }


@dataclass
class FakeMoneyMonk:
    """The website's state, and what was sent to it."""

    projects: list[tuple[str, str]] = field(
        default_factory=lambda: [
            ("AION Titan Streaming Platform Development", "AION STREAMING B.V."),
            ("LLM Project", "LetsGrow.com B.V."),
            ("FieldFlow", "LetsGrow.com B.V."),
            ("FieldFlow", "Hoogendoorn Growth Management"),
        ]
    )
    blocked: bool = False
    ignores_choice: bool = False
    no_add_button: bool = False
    rejects_entries: bool = False
    session: int = 1
    redirect_hours_to: str | None = None
    booked: list[dict] = field(default_factory=list)
    entries_status: int = 200
    entries_delay: int = 0
    visited: list[str] = field(default_factory=list)
    logins: list[dict] = field(default_factory=list)
    entries: list[dict] = field(default_factory=list)

    def expire_session(self) -> None:
        self.session += 1

    def answer(self, route: Route) -> None:
        """Answer a browser request, for whichever host it was meant."""
        url = urlparse(route.request.url)
        if route.request.method == "POST":
            route.fulfill(json=self._receive(url.path, json.loads(route.request.post_data or "{}")))
            return
        if url.path.endswith("/time-entries"):
            week = parse_qs(url.query)
            first, last = week["startEntryDate"][0], week["endEntryDate"][0]
            route.fulfill(status=self.entries_status, json=self.answer_entries(first, last))
            return
        self.visited.append(route.request.url)
        page = LOGIN_PAGE
        if url.path == "/":
            page = START_PAGE
        elif url.path.endswith("/dashboard"):
            page = DASHBOARD_PAGE
        elif url.path.endswith("/time/entry"):
            page = HOURS_PAGE
            if self.redirect_hours_to:
                page = f"<script>location.href = {json.dumps(self.redirect_hours_to)}</script>"
        site = {
            "projects": self.projects,
            "ignores_choice": self.ignores_choice,
            "no_add_button": self.no_add_button,
            "entries_delay": self.entries_delay,
        }
        state = f"<script>const SESSION = 's{self.session}', SITE = {json.dumps(site)};</script>"
        route.fulfill(content_type="text/html", body=state + page)

    def answer_entries(self, first: str, last: str) -> list:
        return [entry for entry in self.booked if first <= entry["entryDate"] <= last]

    def _receive(self, path: str, data: dict) -> dict:
        if path == "/fake/login":
            self.logins.append(data)
            right = (data["email"], data["password"]) == (EMAIL, PASSWORD)
            return {"ok": right and not self.blocked, "blocked": self.blocked}
        if path == "/fake/totp":
            return {"ok": pyotp.TOTP(TOTP_SECRET).verify(data["code"], valid_window=1)}
        if path == "/fake/entries":
            if not self.rejects_entries:
                self.entries.append(data)
            return {"ok": not self.rejects_entries}
        raise AssertionError(f"Unexpected request to {path}")

    def dates_opened(self) -> list[str | None]:
        """The dates of the hours pages that were opened, in order."""
        hours = [url for url in self.visited if urlparse(url).path.endswith("/time/entry")]
        return [parse_qs(urlparse(url).query).get("date", [None])[0] for url in hours]
