"""`kitsune login <code>` in a real browser (#717): the user types a sign-in into a terminal, the
extension fills and submits the page's form, and nothing an agent reads or the bridge keeps has it.

Opt-in and built on tests/real_browser_harness.py, which documents how to run it. The command runs
as its own process on a pseudo-terminal, against the harness bridge, so it reads the ID with input()
and the secrets with getpass as it does for a user. The fixture site records every form it is sent.
The agent is an MCP server over stdio (a client without elicitation), or bridge requests under
another owner id, for which a tab the harness opened is a user's tab.

RealBrowserTerminalSignInTrustedTests types with the real OS keyboard into a visible browser, so it
is opt-in twice, as tests/test_real_browser_trusted_keys.py is: macOS or Windows with
KITSUNE_E2E_TRUSTED_INPUT=1, on macOS with Quartz (uv run --extra macos) and Accessibility
permission, while nobody uses the machine. It brings
its own browser to the front by pid and passes focus=false, so another browser of the same name is
left alone.
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
import os
import select
import subprocess
import sys
import time
import unittest
from urllib.parse import parse_qsl

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import real_browser_harness as harness
import test_real_browser_user_tab_reads as reads
from test_bridge_security import _request
from test_real_browser_handoff import BADGE, POPUP, POPUP_CLOSES
from test_real_browser_trusted_click import TRUSTED_INPUT, WINDOWS, front

USER, PASSWORD, OTP = "fox@shop.example", "c0rrect-horse-battery", "731904"
SECRETS = (USER, PASSWORD, OTP)
CONFIRM, ID, PASS, CODE = "[y/N] ", "ID: ", "Password: ", "Verification code: "
AGENT = {"X-Kitsune-Owner": "e2e-sign-in-agent", "X-Kitsune-Client": "e2e-sign-in-agent-1"}
# A form's POST answers with a redirect to the page after it.
NEXT = {"/login": "/home", "/steps": "/steps/password", "/steps/password": "/steps/code", "/steps/code": "/home",
        "/strict": "/home", "/digits": "/home"}
PAGES = {
    # No autocomplete hints, as on many sign-in forms: the ID is the text field before the password.
    "/login": ("<form method=post><input name=id placeholder=ID><input type=password name=pw>"
               "<button>Sign in</button></form>"),
    "/steps": "<form method=post><input name=email autocomplete=username><button>Next</button></form>",
    "/steps/password": ("<form method=post><input type=password name=pw autocomplete=current-password>"
                        "<button>Next</button></form>"),
    "/steps/code": ("<form method=post><input name=otp autocomplete=one-time-code inputmode=numeric>"
                    "<button>Verify</button></form>"),
    # Keeps only what a user types: a value set by a script is cleared.
    "/strict": ("<form method=post><input name=id><input type=password name=pw><button>Sign in</button></form>"
                "<script>addEventListener('input', e => { if (!e.isTrusted) e.target.value = ''; }, true)</script>"),
    # No form to submit: the page's own button signs in.
    "/app": ("<input id=id aria-label=ID><input id=pw type=password aria-label=Password>"
             "<button type=button>Sign in</button>"),
    "/home": "<h1>Welcome</h1><input id=q placeholder=Search>",
    # A new password is a sign-up or a password change, not a sign-in.
    "/signup": "<form method=post><input name=id><input type=password name=pw autocomplete=new-password></form>",
    # A search box and a hidden field are not the ID, a code field is known by its name, and the form
    # cannot be submitted yet.
    "/fields": ("<form method=post><input name=q type=search><input name=user><input type=password name=pw>"
                "<input name=totpPin><input name=hidden_user autocomplete=username style=display:none>"
                "<button disabled>Sign in</button></form>"),
    # A code typed a digit a box: only the first box says what it is, and the page joins them when it submits.
    "/digits": ("<form method=post><input type=password name=pw><input autocomplete=one-time-code maxlength=1 size=1>"
                + "<input maxlength=1 size=1>" * 5 + "<input type=hidden name=code><button>Verify</button></form>"
                "<script>document.forms[0].addEventListener('submit', () => { document.forms[0].code.value = "
                "[...document.querySelectorAll('[maxlength]')].map(box => box.value).join(''); })</script>"),
}


# Reads the toolbar popup's sign-in cards and optionally clicks the button of the one with a command.
SIGN_IN_FRAME = r"""(name, click) => {
  const doc = content.document;
  const cards = [...doc.querySelectorAll('#sign-ins .handoff')];
  const text = (card, selector) => card.querySelector(selector)?.textContent ?? null;
  let clicked = false;
  if (click) {
    const card = cards.find(c => text(c, '.sign-in-command') === click.command);
    const button = card && [...card.querySelectorAll('button')].find(b => b.textContent === click.button && !b.disabled);
    if (button) {
      button.click();
      clicked = true;
    }
  }
  sendAsyncMessage(name, {ready: doc.readyState === 'complete', clicked,
    cards: cards.map(card => ({site: text(card, 'h3'), client: text(card, '.handoff-client'),
      command: text(card, '.sign-in-command'), buttons: [...card.querySelectorAll('button')].map(b => b.textContent)}))});
}"""


def _site():
    """A fixture handler class with its own record of the forms posted to it."""

    class Site(BaseHTTPRequestHandler):
        posts = []

        def do_GET(self):
            path = self.path.split("?")[0]
            if path not in PAGES:
                self.send_error(404)
                return
            body = (f"<!doctype html><title>Shop {path}</title>" + PAGES[path]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            path = self.path.split("?")[0]
            form = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            self.posts.append((path, dict(parse_qsl(form))))
            self.send_response(303)
            self.send_header("Location", NEXT[path])
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    return Site


def run_login(env, code, replies, timeout=120):
    """Run `kitsune login code` on a pseudo-terminal of its own, typing each reply when its prompt
    shows: replies is [(prompt, reply)]. Returns (exit status, everything the terminal showed)."""
    import pty

    master, slave = pty.openpty()
    # A new session, so that getpass finds no controlling terminal of the test run and reads this one.
    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; from kitsune.cli import main; sys.exit(main())", "login", code],
        stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True)
    os.close(slave)
    shown, answered, replies = "", 0, list(replies)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.2)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:  # Linux reports the closed terminal as an error
                    chunk = b""
                if not chunk:
                    break
                shown += chunk.decode(errors="replace")
                while replies and replies[0][0] in shown[answered:]:
                    prompt, reply = replies.pop(0)
                    answered = shown.index(prompt, answered) + len(prompt)
                    os.write(master, (reply + "\n").encode())
            elif process.poll() is not None:
                break
        return process.wait(timeout=10), shown
    finally:
        if process.poll() is None:
            process.kill()
        os.close(master)


def _payload(result):
    return json.loads(result.content[0].text)


@unittest.skipIf(os.name == "nt", "the command is run on a POSIX pseudo-terminal")
class RealBrowserTerminalSignInTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site, cls.other = harness.FixtureServer(_site()), harness.FixtureServer(_site())
        cls.addClassCleanup(cls.site.stop)
        cls.addClassCleanup(cls.other.stop)
        super().setUpClass()
        cls.wait_for_extension()

    def setUp(self):
        self.posts(self.site).clear()
        self.posts(self.other).clear()

    @staticmethod
    def posts(site):
        return site.server.RequestHandlerClass.posts

    def as_agent(self, path, body):
        """A bridge request of another client: a tab the harness opened is a user's tab for it."""
        headers = {**self.bridge.auth(), **AGENT, "Content-Type": "application/json"}
        status, _, text = _request(self.bridge.http_port, "POST", path, headers, self.bridge.host, json.dumps(body),
                                   timeout=90)
        self.assertEqual(status, 200, text)
        return json.loads(text)

    def ask(self, tab, call=None):
        """The stop of browser_ask_user(sign_in) on tab, and its code."""
        asked = (call or self.call)("/api/ask-user", {"reason": "sign_in", "message": "Sign in, please.", "tabId": tab})
        self.assertEqual(asked.get("code"), "needs_user", asked)
        self.assertIn("credential", asked["state"], asked)
        return asked, asked["state"]["credential"]["code"]

    def login(self, code, *replies):
        return run_login(dict(self.bridge.env), code, replies)

    def sign_in_state(self, tab, code):
        return self.call("/api/needs-user", {"tabId": tab, "credential": code}).get("credential")

    def page_values(self, url, *selectors):
        debugger = harness.RemoteDebugger(self.browser.rdp_port)
        try:
            script = "[" + ", ".join(f"document.querySelector({json.dumps(s)}).value" for s in selectors) + "]"
            return reads.evaluate_in_tab(debugger, url, script)
        finally:
            debugger.close()

    def assertNotKept(self, *texts):
        """No secret in what an agent read (texts), the audit log, the bridge's log buffer or its log file."""
        kept = json.dumps([texts, self.call("/api/audit", {"limit": 500}), self.call("/api/logs")]) + self.bridge.log()
        for secret in SECRETS:
            self.assertNotIn(secret, kept)

    def test_a_sign_in_typed_in_the_terminal_reaches_the_page_and_never_the_agent(self):
        url = self.site.origin + "/login?mcp"
        seen = []

        async def agent():
            server = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"],
                                           env={**self.bridge.env, "KITSUNE_SCRIPTING": "0"})
            async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
                await session.initialize()

                async def call(name, arguments):
                    result = await session.call_tool(name, arguments)
                    seen.append(result.content[0].text)
                    return _payload(result)

                await call("browser_tabs", {"action": "new", "url": url})
                asked = await call("browser_ask_user", {"reason": "sign_in", "message": "Sign in to the shop."})
                code = asked["state"]["credential"]["code"]
                terminal = asyncio.create_task(asyncio.to_thread(
                    self.login, code, (CONFIRM, "y"), (ID, USER), (PASS, PASSWORD)))
                resumed = await call("browser_resume", {"call": asked["call"], "resume_token": asked["resume_token"],
                                                        "wait": 60})
                status, shown = await terminal
                page = await call("browser_snapshot", {})
                await call("browser_tabs", {"action": "close"})
                return asked, resumed, page, status, shown

        asked, resumed, page, status, shown = asyncio.run(asyncio.wait_for(agent(), 150))
        self.assertEqual(status, 0, shown)
        self.assertEqual(asked["state"]["credential"]["origin"], self.site.origin)
        self.assertIn(f"`kitsune login {asked['state']['credential']['code']}`", asked["hint"])
        self.assertEqual((resumed["answer"], resumed["via"], resumed["reason"]), ("done", "credentials", "sign_in"))
        self.assertIn("Welcome", page["snapshot"])
        # The site got what was typed, once, from the form the page shows.
        self.assertEqual(self.posts(self.site), [("/login", {"id": USER, "pw": PASSWORD})])
        # The terminal shows the site and echoes the ID only.
        self.assertIn(f"  Site    {self.site.origin}\n".replace("\n", "\r\n"), shown)
        self.assertIn("a tab the agent works in", shown)
        self.assertIn(USER, shown)
        self.assertNotIn(PASSWORD, shown)
        self.assertNotKept(*seen)
        fills = [entry for entry in self.call("/api/audit", {"limit": 500})["entries"]
                 if entry["action"] == "fillCredentials" and entry["params"]["tabId"] == resumed["tabId"]]
        self.assertEqual([(entry["ok"], entry["params"]) for entry in fills], [
            (True, {"tabId": resumed["tabId"], "origin": self.site.origin, "fields": ["password", "username"]})])

    def test_one_command_signs_in_through_an_id_a_password_and_a_code_page(self):
        tab = self.open_tab(self.site.origin + "/steps")
        asked, code = self.ask(tab)
        self.assertEqual(asked["state"]["evidence"], {"field": "username"})
        status, shown = self.login(code, (CONFIRM, "y"), (ID, USER), (PASS, PASSWORD), (CODE, OTP))
        self.assertEqual(status, 0, shown)
        self.assertEqual(self.posts(self.site), [("/steps", {"email": USER}), ("/steps/password", {"pw": PASSWORD}),
                                                 ("/steps/code", {"otp": OTP})])
        self.assertIn("The page now asks for: Password.", shown)
        self.assertIn("The page now asks for: Verification code.", shown)
        self.assertIn("The page shows no sign-in form now.", shown)
        self.assertNotIn(PASSWORD, shown)
        self.assertNotIn(OTP, shown)
        info = self.call("/api/page-info", {"tabId": tab})
        self.assertEqual(info["url"], self.site.origin + "/home")
        self.assertEqual(self.sign_in_state(tab, code), {"status": "done", "submitted": True})
        # Used: the code signs in to nothing more.
        self.assertEqual(self.call("/api/credentials", {"op": "describe", "code": code})["code"],
                         "credential_code_invalid")
        self.assertNotKept(json.dumps(info))

    def test_a_tab_that_moved_to_another_site_is_not_filled(self):
        tab = self.open_tab(self.site.origin + "/login?moved")
        asked, code = self.ask(tab)
        # The same form on another origin, as a lookalike or a redirect would show.
        self.assert_ok(self.call("/api/navigate", {"tabId": tab, "url": self.other.origin + "/login"}))
        status, shown = self.login(code, (CONFIRM, "y"), (ID, USER), (PASS, PASSWORD))
        self.assertEqual(status, 1, shown)
        self.assertIn("another site than the one this sign-in was requested on", shown)
        self.assertNotIn(CONFIRM, shown, "nothing was asked for")
        # The page checks its own origin when it fills, whatever the bridge saw before.
        refused = self.call("/api/credentials", {"op": "fill", "code": code,
                                                 "values": {"username": USER, "password": PASSWORD}})
        self.assert_error(refused, "credential_origin_changed", False)
        self.assertEqual((refused["state"]["origin"], refused["state"]["expected"]),
                         (self.other.origin, self.site.origin))
        self.assertEqual(self.page_values(self.other.origin + "/login", "[name=id]", "[name=pw]"), ["", ""])
        self.assertEqual(self.posts(self.site) + self.posts(self.other), [])
        self.assertNotKept(json.dumps(refused))

    def test_a_page_that_ignores_a_filled_value_is_not_submitted_without_the_os_keyboard(self):
        # Headless, the OS keyboard has no window to type into: the fill ends without a submit.
        url = self.site.origin + "/strict"
        tab = self.open_tab(url)
        asked, code = self.ask(tab)
        failed = self.call("/api/credentials", {"op": "fill", "code": code,
                                                "values": {"username": USER, "password": PASSWORD}})
        self.assert_error(failed, "credential_not_filled", False)
        self.assertEqual(self.posts(self.site), [])
        self.assertEqual(self.page_values(url, "[name=id]", "[name=pw]"), ["", ""])
        self.assertNotKept(json.dumps(failed))

    def test_a_page_without_a_form_is_filled_and_its_values_read_as_redacted(self):
        url = self.site.origin + "/app"
        tab = self.open_tab(url)
        asked, code = self.ask(tab)
        status, shown = self.login(code, (CONFIRM, "y"), (ID, USER), (PASS, PASSWORD))
        self.assertEqual(status, 0, shown)
        self.assertIn("the agent presses its sign-in button", shown)
        self.assertEqual(self.page_values(url, "#id", "#pw"), [USER, PASSWORD])
        self.assertEqual(self.sign_in_state(tab, code), {"status": "done", "submitted": False})
        # The ID the user typed is not the agent's to read either.
        reads_of_the_page = [self.call(path, {"tabId": tab, **body}) for path, body in (
            ("/api/snapshot", {}), ("/api/snapshot", {"text": True}), ("/api/forms", {}), ("/api/page-text", {}),
            ("/api/html", {}), ("/api/query", {"selector": "input", "fields": ["value"]}), ("/api/dom", {}))]
        self.assertIn("redacted", json.dumps(self.call("/api/forms", {"tabId": tab})))
        self.assertNotKept(json.dumps(reads_of_the_page))

    def test_the_fields_are_the_ones_the_page_shows_for_a_sign_in(self):
        signup = self.open_tab(self.site.origin + "/signup")
        asked = self.call("/api/ask-user", {"reason": "sign_in", "message": "Sign in, please.", "tabId": signup})
        self.assertEqual(asked["code"], "needs_user")
        self.assertNotIn("credential", asked["state"])
        # A code's boxes are one field: a code of another length is refused, and the right one fills each box.
        digits = self.site.origin + "/digits"
        asked, code = self.ask(self.open_tab(digits))
        self.assertEqual(self.call("/api/credentials", {"op": "describe", "code": code})["fields"], ["password", "otp"])
        short = self.call("/api/credentials", {"op": "fill", "code": code, "values": {"password": PASSWORD, "otp": "7319"}})
        self.assert_error(short, "credential_not_filled", False)
        self.assertEqual([short["state"][key] for key in ("field", "reason", "boxes")], ["otp", "code_length", 6])
        self.assertEqual(self.page_values(digits, "[name=pw]", "[maxlength]"), ["", ""])
        self.assertEqual(self.call("/api/credentials", {"op": "fill", "code": code,
                                                        "values": {"password": PASSWORD, "otp": OTP}}),
                         {"ok": True, "submitted": True})
        self.assertEqual(self.posts(self.site), [("/digits", {"pw": PASSWORD, "code": OTP})])
        self.posts(self.site).clear()
        url = self.site.origin + "/fields"
        asked, code = self.ask(self.open_tab(url))
        described = self.call("/api/credentials", {"op": "describe", "code": code})
        self.assertEqual((described["fields"], described["title"], described["userTab"]),
                         (["username", "password", "otp"], "Shop /fields", False))
        filled = self.call("/api/credentials", {"op": "fill", "code": code,
                                                "values": {"username": USER, "password": PASSWORD, "otp": OTP}})
        self.assertEqual(filled, {"ok": True, "submitted": False}, "its submit control is disabled")
        fields = ("[name=q]", "[name=user]", "[name=pw]", "[name=totpPin]", "[name=hidden_user]")
        self.assertEqual(self.page_values(url, *fields), ["", USER, PASSWORD, OTP, ""])
        self.assertEqual(self.posts(self.site), [])
        snapshot = self.call("/api/snapshot", {"tabId": asked["state"]["tabId"]})
        self.assertNotKept(json.dumps([described, filled, snapshot]))

    def test_the_users_own_tab_is_filled_without_a_handoff_and_stays_the_users(self):
        tab = self.open_tab(self.site.origin + "/login?user")
        typed = self.as_agent("/api/type", {"tabId": tab, "selector": "[name=id]", "text": "agent"})
        self.assert_error(typed, "user_tab_read_only", False)
        asked, code = self.ask(tab, self.as_agent)
        status, shown = self.login(code, (CONFIRM, "y"), (ID, USER), (PASS, PASSWORD))
        self.assertEqual(status, 0, shown)
        self.assertIn("YOUR tab: the agent cannot write to it", shown)
        self.assertEqual(self.posts(self.site), [("/login", {"id": USER, "pw": PASSWORD})])
        # Signed in, the tab is as read-only for the agent as before.
        for path, body in (("/api/type", {"selector": "#q", "text": "agent"}), ("/api/click", {"selector": "#q"}),
                           ("/api/navigate", {"url": self.site.origin + "/login"})):
            self.assert_error(self.as_agent(path, {"tabId": tab, **body}), "user_tab_read_only", False)
        self.assertEqual(self.call("/api/page-info", {"tabId": tab})["url"], self.site.origin + "/home")
        self.assertNotKept()

    def test_answering_no_types_nothing_and_tells_the_agent(self):
        url = self.site.origin + "/login?no"
        tab = self.open_tab(url)
        asked, code = self.ask(tab)
        status, shown = self.login(code, (CONFIRM, "n"))
        self.assertEqual(status, 1, shown)
        self.assertIn("Declined. Nothing was typed into the page.", shown)
        self.assertNotIn(ID, shown)
        self.assertEqual(self.page_values(url, "[name=id]", "[name=pw]"), ["", ""])
        self.assertEqual(self.posts(self.site), [])
        self.assertEqual(self.sign_in_state(tab, code)["status"], "declined")
        self.assertEqual(self.call("/api/credentials", {"op": "fill", "code": code,
                                                        "values": {"password": PASSWORD}})["code"],
                         "credential_code_invalid")

    def parent(self, script):
        debugger = harness.RemoteDebugger(self.browser.rdp_port)
        try:
            return debugger.evaluate_in_parent(script)
        finally:
            debugger.close()

    def popup(self, click=None):
        return self.parent(POPUP % {"extension": json.dumps(harness.EXTENSION_ID),
                                    "frame": json.dumps(SIGN_IN_FRAME), "click": json.dumps(click)})

    def popup_cards(self, wanted, timeout=20):
        """The popup's sign-in cards once wanted(cards) holds: popup.js polls every second."""
        deadline = time.monotonic() + timeout
        while True:
            cards = self.popup()["cards"]
            if wanted(cards):
                return cards
            self.assertLess(time.monotonic(), deadline, cards)
            time.sleep(0.3)

    def test_the_toolbar_popup_shows_a_request_and_declines_it(self):
        self.addCleanup(self.parent, POPUP_CLOSES % json.dumps(harness.EXTENSION_ID))
        url = self.site.origin + "/login?popup"
        tab = self.open_tab(url)
        asked, code = self.ask(tab, self.as_agent)
        command = f"kitsune login {code}"

        def shows(command):
            return lambda cards: any(card["command"] == command for card in cards)

        def badge():
            return self.parent(BADGE % json.dumps(harness.EXTENSION_ID))["text"]

        # Other tests of this class may have left requests pending: the popup lists every one.
        cards = self.popup_cards(shows(command))
        (card,) = [card for card in cards if card["command"] == command]
        self.assertEqual(card, {"site": self.site.origin, "client": AGENT["X-Kitsune-Owner"], "command": command,
                                "buttons": ["Decline"]})
        self.assertEqual(badge(), str(len(cards)))
        # Declined here, the request is over for the agent and for the terminal.
        self.assertTrue(self.popup({"command": command, "button": "Decline"})["clicked"])
        left = self.popup_cards(lambda cards: not shows(command)(cards))
        self.assertEqual(len(left), len(cards) - 1)
        self.assertEqual(badge(), str(len(left)) if left else "")
        self.assertEqual(self.sign_in_state(tab, code)["status"], "declined")
        status, shown = self.login(code, (CONFIRM, "y"))
        self.assertEqual(status, 1, shown)
        self.assertIn("This sign-in code is not valid", shown)
        self.assertEqual(self.page_values(url, "[name=id]", "[name=pw]"), ["", ""])
        # A request that ends in the terminal leaves the popup by itself.
        asked, code = self.ask(tab, self.as_agent)
        self.popup_cards(shows(f"kitsune login {code}"))
        status, shown = self.login(code, (CONFIRM, "y"), (ID, USER), (PASS, PASSWORD))
        self.assertEqual(status, 0, shown)
        self.popup_cards(lambda cards: not shows(f"kitsune login {code}")(cards))

    def test_without_a_terminal_the_command_asks_the_bridge_nothing(self):
        tab = self.open_tab(self.site.origin + "/login?pipe")
        asked, code = self.ask(tab)
        piped = subprocess.run(
            [sys.executable, "-c", "import sys; from kitsune.cli import main; sys.exit(main())", "login", code],
            input=f"y\n{USER}\n{PASSWORD}\n", capture_output=True, text=True, env=dict(self.bridge.env), timeout=60)
        self.assertEqual(piped.returncode, 2, piped)
        self.assertIn("takes none from a pipe or a file", piped.stderr)
        self.assertEqual(self.posts(self.site), [])
        self.assertEqual(self.sign_in_state(tab, code)["status"], "pending")


@unittest.skipUnless(TRUSTED_INPUT and os.environ.get("KITSUNE_E2E_TRUSTED_INPUT") == "1",
                     "sends real OS keys: set KITSUNE_E2E_TRUSTED_INPUT=1 on macOS or Windows")
class RealBrowserTerminalSignInTrustedTests(harness.RealBrowserTestCase):
    HEADED = True

    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_site())
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()
        cls.wait_for_extension()

    def front(self):
        """Bring this suite's browser (by pid) to the front, as a user would show it, and fail before
        any key is sent unless its window is then the front one. AppKit needs no Automation permission,
        which System Events does."""
        if WINDOWS:
            front(self.browser.process.pid)
            return
        import AppKit
        import Quartz

        pid = self.browser.process.pid
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        self.assertIsNotNone(app, "the suite's browser is not a running application")
        app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        deadline = time.monotonic() + 5
        while True:
            windows = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
            owner = next((int(window.get("kCGWindowOwnerPID") or 0) for window in windows  # front to back
                          if not window.get("kCGWindowLayer") and window.get("kCGWindowAlpha", 1)), 0)
            if owner == pid:
                break
            self.assertLess(time.monotonic(), deadline, "the suite's browser did not come to the front")
            time.sleep(0.1)
        time.sleep(0.8)

    def test_a_page_that_ignores_a_filled_value_is_typed_with_the_os_keyboard_and_submitted(self):
        tab = self.open_tab(self.site.origin + "/strict")
        asked = self.call("/api/ask-user", {"reason": "sign_in", "message": "Sign in, please.", "tabId": tab})
        code = asked["state"]["credential"]["code"]
        self.front()
        filled = self.call("/api/credentials", {"op": "fill", "code": code, "focus": False,
                                                "values": {"username": USER, "password": PASSWORD}})
        self.assertEqual(filled, {"ok": True, "submitted": True, "trusted": ["username", "password"]})
        # The page kept what the keyboard typed, and its form was submitted with it.
        self.assertEqual(self.site.server.RequestHandlerClass.posts, [("/strict", {"id": USER, "pw": PASSWORD})])
        self.assertEqual(self.call("/api/page-info", {"tabId": tab})["url"], self.site.origin + "/home")
        self.assertEqual(self.call("/api/needs-user", {"tabId": tab, "credential": code})["credential"],
                         {"status": "done", "submitted": True})
        audit = self.call("/api/audit", {"limit": 500})
        (entry,) = [entry for entry in audit["entries"] if entry["action"] == "fillCredentials"]
        self.assertEqual(entry["params"], {"tabId": tab, "origin": self.site.origin,
                                           "fields": ["password", "username"], "trusted": ["username", "password"]})
        kept = json.dumps([filled, audit, self.call("/api/logs")]) + self.bridge.log()
        for secret in SECRETS:
            self.assertNotIn(secret, kept)


if __name__ == "__main__":
    unittest.main()
