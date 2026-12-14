"""The real interface in a real browser, against the real app and a scripted model.

Run with ``AURA_RUN_BROWSER=1 python -m pytest -m browser -q`` after installing
``requirements-dev.txt`` and ``requirements-browser.txt`` and Chromium. Tests
start a real Uvicorn process with disposable SQLite data; the browser guard is
installed before the first page is created and aborts every non-local host.
Set ``AURA_BROWSER_CHANNEL=msedge`` (or ``chrome``) to use an installed browser.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import uvicorn
from sqlalchemy.orm import sessionmaker

from backend.app import main
from backend.app.providers.secret_store import MasterKeyMaterial, SecretStore
from backend.app.providers.service import ProviderService, get_provider_service

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(
        os.getenv("AURA_RUN_BROWSER") != "1",
        reason="browser job is opt-in; install Playwright/Chromium and set AURA_RUN_BROWSER=1",
    ),
]

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_VIEWPORTS = (
    (1440, 900),
    (1024, 768),
    (768, 1024),
    (390, 844),
    (320, 844),
)


@dataclass(repr=False)
class BrowserSession:
    application: "BrowserApplication"
    base_url: str
    page: object
    context: object
    external_attempts: list[str]
    unauthenticated_data_requests: list[str]
    console_errors: list[str]
    page_errors: list[str]


@dataclass(repr=False)
class BrowserApplication:
    base_url: str
    provider_transport: object
    session_factory: sessionmaker


@dataclass(repr=False)
class BrowserCredentials:
    identifier: str
    password: str

    def __repr__(self) -> str:
        return "BrowserCredentials(<redacted>)"


def _hostname(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _safe_request_label(url: str) -> str:
    """Keep network evidence useful without writing query credentials to disk."""
    parsed = urlsplit(url)
    host = parsed.hostname or "<invalid-host>"
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return f"{parsed.scheme}://{host}{parsed.path}"


def _safe_console_error(message: str) -> str:
    """Redact query strings if a browser error includes a signed URL."""
    return re.sub(
        r"((?:https?|wss?)://[^\s\"'<>?]+)\?[^\s\"'<>]+",
        r"\1?<redacted>",
        message,
    )


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _wait_for_app(base_url: str, server_thread: threading.Thread) -> None:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if not server_thread.is_alive():
            raise RuntimeError("The AURA test server exited before becoming ready.")
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=1) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError):
            time.sleep(0.25)
    raise RuntimeError("AURA did not become ready within the server startup limit.")


class BrowserKeyProtector:
    """Synthetic test-only protector; no real OS vault or key is accessed."""

    _key = b"B" * 32

    def active_key(self) -> MasterKeyMaterial:
        return MasterKeyMaterial("browser-synthetic-key", self._key)

    def load_key(self, key_id: str) -> bytes | None:
        return self._key if key_id == "browser-synthetic-key" else None

    def create_key(self) -> MasterKeyMaterial:
        return self.active_key()


@pytest.fixture
def aura_server(isolated_runtime, synthetic_provider_transport) -> BrowserApplication:
    """Serve the real FastAPI app with isolated SQLite and fake upstream I/O."""
    port = _free_local_port()
    base_url = f"http://127.0.0.1:{port}"
    service = ProviderService(
        transport=synthetic_provider_transport,
        secret_store=SecretStore(BrowserKeyProtector()),
    )
    main.app.dependency_overrides[get_provider_service] = lambda: service
    server = uvicorn.Server(
        uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=2)
    )
    thread = threading.Thread(target=server.run, name="aura-browser-server", daemon=True)
    thread.start()
    try:
        _wait_for_app(base_url, thread)
        yield BrowserApplication(
            base_url,
            synthetic_provider_transport,
            isolated_runtime,
        )
    finally:
        synthetic_provider_transport.release_slow_stream.set()
        server.should_exit = True
        thread.join(timeout=10)
        main.app.dependency_overrides.pop(get_provider_service, None)
        if thread.is_alive():
            raise RuntimeError("The AURA browser test server did not shut down cleanly.")


@pytest.fixture
def browser_account(aura_server: BrowserApplication) -> BrowserCredentials:
    """Create one ephemeral account through the actual local auth endpoint."""
    credentials = BrowserCredentials(
        identifier=f"a0-browser-{uuid.uuid4().hex[:12]}@example.test",
        password=secrets.token_urlsafe(24),
    )
    request = urllib.request.Request(
        f"{aura_server.base_url}/api/auth/register",
        data=json.dumps(
            {"identifier": credentials.identifier, "password": credentials.password}
        ).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        if response.status != 201:
            raise RuntimeError(f"Synthetic browser account registration returned {response.status}")
    return credentials


@pytest.fixture
def browser_session(
    aura_server: BrowserApplication, request: pytest.FixtureRequest
) -> BrowserSession:
    playwright = pytest.importorskip("playwright.sync_api")
    playwright_runtime = playwright.sync_playwright().start()
    browser = playwright_runtime.chromium.launch(headless=True, channel=os.getenv("AURA_BROWSER_CHANNEL") or None)
    evidence_dir = os.getenv("AURA_BROWSER_EVIDENCE_DIR")
    context_options: dict[str, object] = {
        "service_workers": "block",
        "viewport": {"width": 1440, "height": 900},
    }
    context = browser.new_context(**context_options)
    external_attempts: list[str] = []
    seen_external: set[str] = set()
    unauthenticated_data_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    def note_external(url: str) -> None:
        label = _safe_request_label(url)
        if label not in seen_external:
            seen_external.add(label)
            external_attempts.append(label)

    def observe_request(browser_request: object) -> None:
        url = browser_request.url
        if _hostname(url) not in _LOCAL_HOSTS:
            note_external(url)

    def guard_http(route: object) -> None:
        url = route.request.url
        if _hostname(url) not in _LOCAL_HOSTS:
            note_external(url)
            route.abort("blockedbyclient")
            return
        route.continue_()

    def guard_websocket(websocket_route: object) -> None:
        if _hostname(websocket_route.url) not in _LOCAL_HOSTS:
            note_external(websocket_route.url)
            websocket_route.close()
            return
        websocket_route.connect_to_server()

    # Register all network controls before creating a page or navigating.
    context.on("request", observe_request)
    context.route("**/*", guard_http)
    context.route_web_socket("**/*", guard_websocket)
    page = context.new_page()
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on(
        "response",
        lambda response: unauthenticated_data_requests.append(_safe_request_label(response.url))
        if response.status == 401
        and urlsplit(response.url).path.startswith("/api/")
        and "/auth/" not in urlsplit(response.url).path
        else None,
    )
    page.on(
        "console",
        lambda message: console_errors.append(message.text) if message.type == "error" else None,
    )
    session = BrowserSession(
        application=aura_server,
        base_url=aura_server.base_url,
        page=page,
        context=context,
        external_attempts=external_attempts,
        unauthenticated_data_requests=unauthenticated_data_requests,
        console_errors=console_errors,
        page_errors=page_errors,
    )
    try:
        yield session
    finally:
        context.close()
        browser.close()
        playwright_runtime.stop()

        if evidence_dir:
            evidence_path = Path(evidence_dir)
            evidence_path.mkdir(parents=True, exist_ok=True)
            summary_path = evidence_path / "browser-run-summary.jsonl"
            with summary_path.open("a", encoding="utf-8") as summary:
                summary.write(
                    json.dumps(
                        {
                            "test": request.node.name,
                            "external_attempts": external_attempts,
                            "unauthenticated_data_requests": unauthenticated_data_requests,
                            "uncaught_javascript_errors": page_errors,
                            "console_errors": [_safe_console_error(error) for error in console_errors],
                        }
                    )
                    + "\n"
                )

        assert not external_attempts, (
            "Browser attempted non-local requests; all were blocked and recorded: "
            + ", ".join(external_attempts)
        )


def _contrast_failures(page: object, selector: str) -> list[dict[str, object]]:
    return page.evaluate(
        """selector => {
            const root = document.querySelector(selector);
            const parse = value => {
                const parts = value.match(/[\\d.]+/g)?.map(Number);
                if (!parts || parts.length < 3) return null;
                return {rgb: parts.slice(0, 3), alpha: parts.length > 3 ? parts[3] : 1};
            };
            const composite = (top, bottom) => top.rgb.map((value, index) =>
                value * top.alpha + bottom[index] * (1 - top.alpha)
            );
            const luminance = rgb => {
                const channels = rgb.map(value => value / 255).map(value =>
                    value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
                );
                return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
            };
            const failures = [];
            const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
            while (walker.nextNode()) {
                const node = walker.currentNode;
                const text = node.textContent.trim();
                const element = node.parentElement;
                if (!text || !element || element.closest('.visually-hidden, [aria-hidden="true"]')
                    || !element.getClientRects().length) continue;
                const ancestors = [];
                for (let current = element; current; current = current.parentElement) ancestors.push(current);
                let background = [255, 255, 255];
                for (const current of ancestors.reverse()) {
                    const layer = parse(getComputedStyle(current).backgroundColor);
                    if (layer && layer.alpha > 0) background = composite(layer, background);
                }
                const foreground = parse(getComputedStyle(element).color);
                if (!foreground) continue;
                const shown = composite(foreground, background);
                const values = [luminance(shown), luminance(background)].sort((a, b) => b - a);
                const ratio = (values[0] + 0.05) / (values[1] + 0.05);
                if (ratio < 4.5) failures.push({text: text.slice(0, 60), ratio: Number(ratio.toFixed(2))});
            }
            return failures;
        }""",
        selector,
    )


@pytest.fixture
def aura(browser_session, browser_account):
    """A signed-in page that fails the test on any script error."""
    from backend.app.utils.security import limiter

    limiter._storage.reset()
    page = browser_session.page
    page.set_default_timeout(8000)
    page.goto(browser_session.base_url)
    page.get_by_label("Name or email").fill(browser_account.identifier)
    page.get_by_label("Password").fill(browser_account.password)
    page.get_by_role("button", name="Sign in").click()
    page.get_by_role("navigation", name="Your world").wait_for()
    yield browser_session
    assert not browser_session.page_errors, browser_session.page_errors
    assert not browser_session.unauthenticated_data_requests
    # Asking whether a session exists answers 401 on the very first visit.
    unexpected = [e for e in browser_session.console_errors if "401" not in e and "409" not in e]
    assert not unexpected, [_safe_console_error(e) for e in unexpected]


def _choose_model(page) -> None:
    page.get_by_role("button", name="Start with this").click()
    page.get_by_placeholder("Ask Aura, or say what to do").wait_for()


def _say(page, text: str) -> None:
    page.locator("#say").fill(text)
    page.keyboard.press("Enter")


def _open(page, view: str) -> None:
    page.get_by_role("navigation", name="Your world").get_by_role("link", name=view).click()
    page.get_by_role("heading", level=1, name=view).wait_for()


def test_a_new_account_chooses_a_model_acts_and_takes_it_back(aura):
    page, model = aura.page, aura.application.provider_transport
    page.get_by_role("button", name=re.compile("^Conversations")).wait_for()
    _choose_model(page)
    model.script = [[("add_task", {"title": "Renew passport", "due": "in 3 days"})], "Added to your plan."]
    _say(page, "I need to renew my passport in three days")
    page.locator(".action.done", has_text="Renew passport").wait_for()
    page.get_by_text("Added to your plan.").wait_for()
    _open(page, "Tasks")
    page.locator(".task", has_text="Renew passport").wait_for()
    _open(page, "Activity")
    page.locator(".entry", has_text="Renew passport").get_by_role("button", name="Undo").click()
    page.locator(".entry.undone", has_text="Renew passport").wait_for()
    _open(page, "Tasks")
    page.get_by_text("Nothing to do yet.").wait_for()


def test_a_deletion_waits_through_a_reload_and_a_session_outlives_it(aura):
    page, model = aura.page, aura.application.provider_transport
    _choose_model(page)
    _open(page, "Tasks")
    page.locator("#capture").fill("Water the fern tomorrow")
    page.locator(".preview", has_text="tomorrow").wait_for()
    page.keyboard.press("Enter")
    page.locator(".task", has_text="Water the fern").wait_for()
    model.script = [[("remove", {"kind": "task", "name": "water the fern"})]]
    _say(page, "delete the fern task")
    page.get_by_role("group", name="Aura is asking first").wait_for()
    assert page.locator(".task").count() == 1
    page.reload()
    ask = page.get_by_role("group", name="Aura is asking first")
    ask.wait_for()
    model.script = ["It is gone."]
    ask.get_by_role("button", name="Go ahead").click()
    page.get_by_text("It is gone.").wait_for()
    page.get_by_text("Nothing to do yet.").wait_for()


def test_a_reply_can_be_stopped_and_what_arrived_is_kept(aura):
    page, model = aura.page, aura.application.provider_transport
    _choose_model(page)
    model.next_stream_behavior = "slow"
    _say(page, "tell me something long")
    page.get_by_text("Synthetic partial").wait_for()
    page.get_by_role("button", name="Stop").click()
    page.get_by_role("button", name="Send").wait_for()
    assert model.streams_closed_event.wait(5), "stopping must reach the model"
    page.reload()
    page.get_by_text("Synthetic partial").wait_for()
    page.get_by_text("You stopped this.").wait_for()


def test_time_is_edited_directly_and_found_again(aura):
    page = aura.page
    tomorrow = page.evaluate("() => new Date(Date.now() + 864e5).toLocaleDateString('en-CA')")
    page.goto(f"{aura.base_url}/#day/{tomorrow}")
    page.get_by_role("link", name="Back to today").wait_for()
    page.locator(".lane").click(position={"x": 200, "y": 54 * 2 + 4})
    page.get_by_label("New event at 10:00").fill("Dentist")
    page.keyboard.press("Enter")
    page.locator(".block", has_text="Dentist").click()
    sheet = page.get_by_role("dialog", name="Event")
    sheet.get_by_label("Lasts").select_option("120")
    page.locator(".block", has_text="10:00 to 12:00").wait_for()
    page.keyboard.press("Escape")
    sheet.wait_for(state="detached")
    page.keyboard.press("Control+k")
    page.get_by_role("combobox", name="Search everything").fill("dentist")
    page.get_by_role("option", name=re.compile("Dentist")).wait_for()
    page.keyboard.press("Enter")
    page.get_by_role("dialog", name="Event").get_by_role("button", name="Delete").click()
    page.locator(".toast").get_by_role("button", name="Undo").click()
    page.locator(".block", has_text="Dentist").wait_for()


def test_documents_and_answers_are_shown_as_text_never_run(aura):
    page, model = aura.page, aura.application.provider_transport
    _choose_model(page)
    _open(page, "Documents")
    hostile = "# Pets\nOne cat is allowed in the flat.\n\n<img src=x onerror=window.ran=1><script>window.ran=1</script>"
    page.locator("input[type=file]").set_input_files({"name": "lease.md", "mimeType": "text/markdown", "buffer": hostile.encode()})
    page.locator(".documents a", has_text="lease.md").wait_for()
    model.script = ["One cat. <img src=x onerror=window.ran=1> [a link](javascript:window.ran=1)"]
    _say(page, "Is a cat allowed in the flat?")
    page.get_by_text("One cat. <img").wait_for()
    page.locator(".sources .link").first.click()
    page.locator(".document mark", has_text="One cat is allowed").wait_for()
    assert page.locator(".document img, .reply img, .reply a").count() == 0
    assert page.evaluate("() => window.ran") is None


@pytest.mark.parametrize("theme", ["graphite", "daybreak"])
def test_every_view_fits_and_is_readable(aura, theme):
    page = aura.page
    page.evaluate("theme => window.applyTheme(theme)", theme)
    page.goto(f"{aura.base_url}/#plan")
    for line in ("Submit the reimbursement form for the field trip including every one of the ferry receipts yesterday", "Call Sam today 18:00-19:00", "Swim every tuesday 7am"):
        page.locator("#capture").fill(line)
        page.locator(".preview").wait_for()
        page.keyboard.press("Enter")
        page.wait_for_function("() => !document.querySelector('#capture').value")
    for width, height in _VIEWPORTS:
        page.set_viewport_size({"width": width, "height": height})
        for view in ("day", "plan", "library", "memory", "ledger", "settings"):
            page.goto(f"{aura.base_url}/#{view}")
            page.locator(f".view.{view}").wait_for()
            page.wait_for_timeout(80)
            spill = page.evaluate("() => { const w = document.querySelector('.world'); return [document.documentElement.scrollWidth - innerWidth, w.scrollWidth - w.clientWidth]; }")
            assert max(spill) <= 0, (view, width, spill)
            if width in (1440, 390):
                assert not _contrast_failures(page, ".world"), (view, width)
    page.locator(".tabs .centre").click()
    page.locator("#say").wait_for()
    assert not _contrast_failures(page, ".other")
