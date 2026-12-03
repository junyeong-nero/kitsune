"""#717: a sign-in the user types into a terminal (`kitsune login <code>`), never through the agent.

browser_ask_user(sign_in) on a tab that shows sign-in fields issues a code; POST /api/credentials,
which the command calls, sends what the user typed to the extension and nowhere else. Uses the
in-process MCP sessions and bridge of test_elicitation_approval with a faked extension, so the
bridge's results, records and audit log are the real ones; tests/test_real_browser_terminal_sign_in.py
fills real pages.
"""
import asyncio
import contextlib
import io
import json
import re
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import anyio
from mcp import types
from websockets.asyncio.client import connect

from test_ask_user import AskUserTestCase, PageExtension, SIGN_IN, answer
from test_bridge_security import Bridge, _request
from test_elicitation_approval import AGENT_TAB

from kitsune import bridge, cli, login, server

ORIGIN = "https://shop.example"
USER, PASSWORD, OTP = "fox@shop.example", "c0rrect-horse-battery", "731904"
SECRETS = (USER, PASSWORD, OTP)
INVALID = "credential_code_invalid"


class SignInExtension(PageExtension):
    """PageExtension whose AGENT_TAB shows a sign-in at `origin`. steps: the fields each page of it asks
    for; a fill of a page with a form submits it and shows the next, and the last leaves no sign-in."""

    def __init__(self):
        super().__init__()
        self.hint = SIGN_IN
        self.origin = ORIGIN
        self.steps = [["username", "password"]]
        self.form = True
        self.user_tab = False
        self.ignores = set()  # fields whose synthetic value the page does not keep
        self.after = None  # set: the needs_user hint the page shows once the sign-in is submitted
        self.typed = {}  # what reached the page
        self.writable = []  # whether user tabs were writable for each fillCredentials
        self.old = False  # an extension from before #717
        self.spinner = 0  # how many reads after a submit show a page that is still loading its next step
        self.loading = 0

    async def __call__(self, action, params=None, timeout=30):
        params = dict(params or {})
        if self.old and action in ("credentialFields", "fillCredentials"):
            return {"error": f"Unknown action: {action}"}
        if action == "checkTabWrite" and self.user_tab:
            return {"error": "Tab 9 is read-only for this client; nothing was done", "code": "user_tab_read_only",
                    "retryable": False}
        if action == "credentialFields":
            self.sent.append((action, params))
            if self.loading:
                self.loading -= 1
                return {"ok": True, "origin": self.origin, "title": "Sign in", "fields": []}
            return {"ok": True, "origin": self.origin, "title": "Sign in",
                    "fields": list(self.steps[0]) if self.steps else [],
                    **({"needs_user": self.hint} if self.hint else {})}
        if action != "fillCredentials":
            return await super().__call__(action, params, timeout)
        self.sent.append((action, params))
        self.writable.append(bridge._user_tabs_writable.get())
        if params["origin"] != self.origin:
            return {"error": "The page is not the site this sign-in was confirmed for; nothing was filled",
                    "code": "credential_origin_changed", "retryable": False,
                    "state": {"origin": self.origin, "expected": params["origin"]}}
        kinds = list(params["values"])
        ignored = [kind for kind in kinds if kind in self.ignores and params.get("write") is not False]
        if ignored:
            return {"ok": True, "filled": [kind for kind in kinds if kind not in ignored], "submitted": False,
                    "rejected": [{"field": kind, "target": f"s1e{index}"} for index, kind in enumerate(ignored)]}
        self.typed.update(params["values"])
        if not self.form:
            return {"ok": True, "filled": kinds, "submitted": False}
        self.steps.pop(0)
        self.loading = self.spinner
        if not self.steps:
            self.hint = self.after
        return {"ok": True, "filled": kinds, "submitted": True}


class Terminal(io.StringIO):
    def isatty(self):
        return True


class TerminalSignInTestCase(AskUserTestCase):
    def setUp(self):
        super().setUp()
        self.extension = SignInExtension()
        self.seen = []  # every result an agent read, and everything the terminal printed
        # A finished sign-in is not waited on here; SpinnerTests waits.
        for patcher in (patch.dict(bridge._credential_requests, clear=True),
                        patch.object(bridge, "CREDENTIAL_NEXT_SECONDS", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, *args, **kwargs):
        result, payload = super().call(*args, **kwargs)
        self.seen.append(self.text)
        return result, payload

    def ask_sign_in(self, answer_with=None, **arguments):
        return self.ask(answer_with, reason="sign_in", message="Sign in to the shop, please.", **arguments)

    def credentials(self, op, code, **body):
        """One request of `kitsune login`: it sends no MCP headers."""
        result = self.bridge_http("POST", "http://bridge/api/credentials", json={"op": op, "code": code, **body}).json()
        self.seen.append(json.dumps(result))
        return result

    def login(self, code, typed, confirm="y"):
        """Run `kitsune login code` at a terminal: confirm answers the site question, typed is what the
        user types for each field it asks for. Returns (exit status, output, prompts)."""
        asked = []

        def read(prompt):
            asked.append(prompt)
            if prompt.startswith("Sign in to"):
                return confirm
            return next(typed)

        typed = iter(typed)
        out = Terminal()
        with (patch("sys.stdin", Terminal()), patch("sys.stdout", out), contextlib.redirect_stderr(out),
              patch("builtins.input", side_effect=read), patch("getpass.getpass", side_effect=read)):
            status = cli.main(["login", code])
        self.seen.append(out.getvalue())
        return status, out.getvalue(), asked

    def fills(self):
        return self.extension.actions("fillCredentials")

    def assertSecretsStayedOnThePage(self):
        """What the user typed reached the page, and nothing an agent reads or the bridge keeps has it."""
        kept = json.dumps([self.seen, bridge._audit_log, bridge._log_buffer, bridge._credential_requests,
                           [request for request in self.requests if request["path"] != "/api/credentials"]])
        kept += repr(server._direct_checkpoints)
        for secret in SECRETS:
            self.assertNotIn(secret, kept)
        self.assertTrue(self.extension.typed, "nothing was typed into the page")


class CodeTests(TerminalSignInTestCase):
    def test_a_sign_in_the_tab_shows_gets_a_code_for_the_terminal(self):
        result, payload = self.ask_sign_in()
        credential = payload["state"]["credential"]
        self.assertEqual(credential, {"code": credential["code"], "origin": ORIGIN,
                                      "expiresInSeconds": bridge.CREDENTIAL_TTL})
        self.assertRegex(credential["code"], r"^[a-hj-km-np-z2-9]{4}-[a-hj-km-np-z2-9]{4}$")
        self.assertIn(f"`kitsune login {credential['code']}`", payload["hint"])
        self.assertIn("Never ask for a password", payload["hint"])
        self.assertIn("resume_token", payload)
        self.assertEqual(self.fills(), [], "asking fills nothing")
        # Asked again for the same tab and site, the client keeps its code.
        result, again = self.ask_sign_in()
        self.assertEqual(again["state"]["credential"]["code"], credential["code"])
        self.assertEqual(len(bridge._credential_requests), 1)

    def test_no_code_without_a_field_to_fill(self):
        captcha = {"reason": "human_check", "evidence": {"widget": "recaptcha"}}
        for case, reason, page in (("another reason", "human_check", {"hint": captcha}),
                                   ("a passkey-only sign-in", "sign_in", {"steps": []}),
                                   ("not a web page", "sign_in", {"origin": "null"}),
                                   ("an extension from before #717", "sign_in", {"old": True})):
            with self.subTest(case=case):
                self.extension = SignInExtension()
                vars(self.extension).update(page)
                result, payload = self.ask(reason=reason)
                self.assertEqual(payload["code"], "needs_user")
                self.assertNotIn("credential", payload["state"])
                self.assertNotIn("kitsune login", payload["hint"])
                self.assertEqual(bridge._credential_requests, {})

    def test_an_unknown_expired_or_used_code_is_one_error_and_fills_nothing(self):
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        unknown = self.credentials("describe", "zzzz-zzzz")
        self.assertEqual((unknown["code"], unknown["retryable"]), (INVALID, False))
        with patch.object(bridge.time, "monotonic", return_value=time.monotonic() + bridge.CREDENTIAL_TTL + 1):
            expired = self.credentials("fill", code, values={"password": PASSWORD})
        self.assertEqual(expired, unknown)
        self.assertEqual(self.fills(), [])
        # However the user types it.
        self.assertEqual(self.credentials("describe", f"  {code.upper().replace('-', ' ')} ")["origin"], ORIGIN)
        self.assertIs(self.credentials("fill", code, values={"username": USER, "password": PASSWORD})["ok"], True)
        for op in ("describe", "fill", "decline"):
            self.assertEqual(self.credentials(op, code, values={"password": PASSWORD}), unknown, op)
        self.assertEqual(len(self.fills()), 1)
        self.assertSecretsStayedOnThePage()

    def test_the_request_is_checked_before_anything_is_sent(self):
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        for body in ({"op": "type"}, {"op": "fill"}, {"op": "fill", "values": {}},
                     {"op": "fill", "values": {"pin": "1"}}, {"op": "fill", "values": {"password": ""}}, {"op": "fill", "values": {"password": 7}},
                     {"op": "fill", "values": {"password": "x" * (bridge.CREDENTIAL_VALUE_CHARS + 1)}}):
            with self.subTest(body=body):
                result = self.credentials(body.pop("op"), code, **body)
                self.assertEqual(result["code"], "invalid_argument")
        bridge._policy["readonly"] = True
        refused = self.credentials("fill", code, values={"password": PASSWORD})
        self.assertIn("Read-only mode", refused["error"])
        self.assertEqual(self.fills(), [])


class FillTests(TerminalSignInTestCase):
    def test_what_the_user_types_goes_to_the_page_and_the_agent_learns_it_is_done(self):
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        described = self.credentials("describe", code)
        self.assertEqual(described, {"ok": True, "tabId": AGENT_TAB, "origin": ORIGIN, "title": "Sign in",
                                     "fields": ["username", "password"], "userTab": False,
                                     "client": server._client.owner_id,
                                     "expiresInSeconds": described["expiresInSeconds"]})
        filled = self.credentials("fill", code, values={"username": USER, "password": PASSWORD})
        self.assertEqual(filled, {"ok": True, "submitted": True})
        (sent,) = self.fills()
        self.assertEqual(sent, {"tabId": AGENT_TAB, "origin": ORIGIN, "submit": True,
                                "values": {"username": USER, "password": PASSWORD}})
        result, done = self.resume(asked)
        self.assertFalse(result.isError)
        self.assertEqual(done, {"ok": True, "answer": "done", "via": "credentials", "reason": "sign_in",
                                "tabId": AGENT_TAB, "hint": "Check the page (browser_snapshot) before going on."})
        # The audit log names the fields, under no agent call.
        (entry,) = [entry for entry in bridge._audit_log if entry["action"] == "fillCredentials"]
        self.assertEqual((entry["params"], entry["ok"]),
                         ({"tabId": AGENT_TAB, "origin": ORIGIN, "fields": ["password", "username"]}, True))
        self.assertSecretsStayedOnThePage()

    def test_one_code_covers_the_pages_of_a_sign_in(self):
        self.extension.steps = [["username"], ["password"], ["otp"]]
        self.extension.hint = {"reason": "sign_in", "evidence": {"field": "username"}}
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        self.assertEqual(self.credentials("describe", code)["fields"], ["username"])
        self.assertEqual(self.credentials("fill", code, values={"username": USER}),
                         {"ok": True, "submitted": True, "next": ["password"]})
        # Not done yet: the agent's resume still waits, also while the page between two steps shows
        # no sign-in field.
        hint, self.extension.hint = self.extension.hint, None
        result, waiting = self.resume(asked, wait=0.2)
        self.extension.hint = hint
        self.assertEqual(waiting["code"], "needs_user")
        self.assertEqual(self.credentials("fill", code, values={"password": PASSWORD}),
                         {"ok": True, "submitted": True, "next": ["otp"]})
        self.assertEqual(self.credentials("fill", code, values={"otp": OTP}), {"ok": True, "submitted": True})
        self.assertEqual(self.extension.typed, {"username": USER, "password": PASSWORD, "otp": OTP})
        self.assertEqual(self.resume(waiting)[1]["via"], "credentials")
        self.assertEqual(self.credentials("fill", code, values={"otp": OTP})["code"], INVALID)
        self.assertSecretsStayedOnThePage()

    def test_a_sign_in_that_keeps_asking_uses_the_code_up(self):
        self.extension.steps = [["password"]] * 20  # a wrong password, again and again
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        results = [self.credentials("fill", code, values={"password": PASSWORD})
                   for _ in range(bridge.CREDENTIAL_MAX_FILLS)]
        self.assertTrue(all(result.get("next") == ["password"] for result in results[:-1]), results)
        self.assertEqual(results[-1], {"ok": True, "submitted": True})
        self.assertEqual(self.credentials("fill", code, values={"password": PASSWORD})["code"], INVALID)
        self.assertEqual(len(self.fills()), bridge.CREDENTIAL_MAX_FILLS)

    def test_a_page_without_a_form_is_filled_and_left_for_the_agent_to_submit(self):
        self.extension.form = False
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        self.assertEqual(self.credentials("fill", code, values={"username": USER, "password": PASSWORD}),
                         {"ok": True, "submitted": False})
        result, done = self.resume(asked)
        self.assertEqual((done["via"], done["submitted"]), ("credentials", False))
        self.assertIn("press the page's sign-in button", done["hint"])
        self.assertSecretsStayedOnThePage()

    def test_a_captcha_or_another_site_after_the_submit_ends_the_code(self):
        for case, expected in (("captcha", {"human_check": True}), ("moved", {"moved": "https://idp.example"})):
            with self.subTest(case=case):
                extension = self.extension = SignInExtension()
                extension.steps = [["username"], ["password"]]
                if case == "captcha":
                    extension.after = {"reason": "human_check", "evidence": {"widget": "recaptcha"}}
                    extension.steps = [["password"]]
                code = self.ask_sign_in()[1]["state"]["credential"]["code"]
                values = {"password": PASSWORD} if case == "captcha" else {"username": USER}

                async def submit(action, params=None, timeout=30, real=extension.__call__):
                    result = await real(action, params, timeout)
                    if action == "fillCredentials" and case == "moved":
                        extension.origin = "https://idp.example"
                    return result

                with patch.object(bridge, "_send_to_extension_raw", new=submit):
                    self.assertEqual(self.credentials("fill", code, values=values),
                                     {"ok": True, "submitted": True, **expected})
                    self.assertEqual(self.credentials("describe", code)["code"], INVALID)

    def test_another_site_in_the_tab_is_refused_and_nothing_is_filled(self):
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        self.extension.origin = "https://sh0p.example"
        described = self.credentials("describe", code)
        self.assertEqual((described["code"], described["retryable"], described["state"]),
                         ("credential_origin_changed", False, {"origin": "https://sh0p.example", "expected": ORIGIN}))
        self.assertEqual(self.fills(), [])
        # The page checks it again when it fills: the tab can move between the two.
        refused = self.credentials("fill", code, values={"username": USER, "password": PASSWORD})
        self.assertEqual(refused["code"], "credential_origin_changed")
        self.assertEqual(self.extension.typed, {})
        (entry,) = [entry for entry in bridge._audit_log if entry["action"] == "fillCredentials"]
        self.assertEqual((entry["ok"], entry["params"]["origin"]), (False, ORIGIN))
        # The request is still the first site's, and works there.
        self.extension.origin = ORIGIN
        self.assertIs(self.credentials("fill", code, values={"username": USER, "password": PASSWORD})["ok"], True)
        self.assertSecretsStayedOnThePage()

    def test_the_users_own_tab_is_written_for_this_fill_only(self):
        self.extension.user_tab = True
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        self.assertIs(self.credentials("describe", code)["userTab"], True)
        self.assertIs(self.credentials("fill", code, values={"username": USER, "password": PASSWORD})["ok"], True)
        self.assertEqual(self.extension.writable, [True])
        self.assertIs(bridge._user_tabs_writable.get(), False)

    def test_declining_in_the_terminal_is_the_users_answer(self):
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        self.assertEqual(self.credentials("decline", code), {"ok": True})
        result, declined = self.resume(asked)
        self.assertTrue(result.isError)
        self.assertEqual((declined["code"], declined["state"]["decision"], declined["hint"]),
                         ("needs_user", "declined", server.REQUEST_HINTS["declined"]))
        self.assertNotIn("resume_token", declined)
        self.assertEqual(self.fills(), [])
        self.assertEqual(self.credentials("fill", code, values={"password": PASSWORD})["code"], INVALID)


class VerificationCodeTests(TerminalSignInTestCase):
    """A code from an authenticator app, a text message or an email is typed in the terminal too."""

    def test_a_page_that_asks_for_a_code_alone_gets_a_code_for_the_terminal(self):
        self.extension.hint = {"reason": "sign_in", "evidence": {"field": "one-time-code"}}
        self.extension.steps = [["otp"]]
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        self.assertIn("verification code", asked["hint"])
        self.assertEqual(self.credentials("describe", code)["fields"], ["otp"])
        self.assertEqual(self.credentials("fill", code, values={"otp": OTP}), {"ok": True, "submitted": True})
        self.assertEqual(self.resume(asked)[1]["via"], "credentials")
        self.assertEqual(bridge._needs_user_message("sign_in", {"field": "one-time-code"}),
                         "Enter the verification code this page asks for.")
        self.assertSecretsStayedOnThePage()

    def test_each_page_of_the_sign_in_gives_the_code_its_time_again(self):
        # The password is typed near the end of the code's five minutes; the text message takes a while.
        self.extension.steps = [["username", "password"], ["otp"]]
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        issued = time.monotonic()
        with patch.object(bridge.time, "monotonic", return_value=issued + bridge.CREDENTIAL_TTL - 20):
            self.assertEqual(self.credentials("fill", code, values={"username": USER, "password": PASSWORD})["next"],
                             ["otp"])
        with patch.object(bridge.time, "monotonic", return_value=issued + bridge.CREDENTIAL_TTL + 200):
            self.assertEqual(self.credentials("fill", code, values={"otp": OTP}), {"ok": True, "submitted": True})
        self.assertEqual(self.extension.typed["otp"], OTP)

    def test_boxes_that_ignore_a_filled_code_are_not_typed_into_with_the_os_keyboard(self):
        self.extension.steps = [["otp"]]
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]

        async def boxes(action, params=None, timeout=30, real=self.extension.__call__):
            if action == "fillCredentials":  # a code's boxes come back without a ref to type into
                return {"ok": True, "filled": [], "submitted": False, "rejected": [{"field": "otp"}]}
            return await real(action, params, timeout)

        typed = AsyncMock()
        with patch.object(bridge, "_send_to_extension_raw", new=boxes), patch.object(bridge, "trusted_type", new=typed):
            failed = self.credentials("fill", code, values={"otp": OTP})
        self.assertEqual((failed["code"], failed["state"]), ("credential_not_filled", {"field": "otp", "reason": "code_boxes"}))
        typed.assert_not_awaited()


class PopupTests(TerminalSignInTestCase):
    def test_a_decline_in_the_popup_during_a_fill_stays_the_answer(self):
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]

        async def declined_meanwhile(action, params=None, timeout=30, real=self.extension.__call__):
            if action == "fillCredentials":
                await bridge._decline_credentials(bridge._credential_requests[code])
            return await real(action, params, timeout)

        with patch.object(bridge, "_send_to_extension_raw", new=declined_meanwhile):
            self.credentials("fill", code, values={"username": USER, "password": PASSWORD})
        self.assertEqual(bridge._credential_status(code)["status"], "declined")
        self.assertEqual(self.resume(asked)[1]["state"]["decision"], "declined")


class PopupWireTests(unittest.IsolatedAsyncioTestCase):
    """The pending sign-ins a real bridge lists for the toolbar popup, over the extension's WebSocket."""

    async def asyncSetUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.bridge = Bridge(self.home.name)
        await asyncio.to_thread(self.bridge.start)
        self.addAsyncCleanup(asyncio.to_thread, self.bridge.stop)
        self.pushes = []

    def socket(self):
        return connect(f"ws://127.0.0.1:{self.bridge.ws_port}", origin="moz-extension://sign-in-popup-test")

    async def extension(self, socket):
        """Answer the bridge as an extension whose tab 9 shows a sign-in, and keep what it lists."""
        page = {"ok": True, "origin": ORIGIN, "title": "Sign in", "fields": ["username", "password"],
                "url": ORIGIN + "/login", "needs_user": SIGN_IN}
        async for raw in socket:
            message = json.loads(raw)
            if message.get("type") == "signIns":
                self.pushes.append(message["requests"])
            elif "action" in message:
                result = page if message["action"] in ("getPageInfo", "credentialFields") else {"ok": True}
                await socket.send(json.dumps({"id": message["id"], "result": result}))

    async def post(self, path, body):
        headers = {**self.bridge.auth(), "Content-Type": "application/json"}
        status, _, text = await asyncio.to_thread(_request, self.bridge.http_port, "POST", path, headers,
                                                  self.bridge.host, json.dumps(body), 30)
        self.assertEqual(status, 200, text)
        return json.loads(text)

    async def listed(self, count):
        """The requests of the count-th list the bridge sent."""
        deadline = time.monotonic() + 5
        while len(self.pushes) < count:
            self.assertLess(time.monotonic(), deadline, self.pushes)
            await asyncio.sleep(0.02)
        return self.pushes[count - 1]

    async def test_the_bridge_lists_a_request_until_it_ends_and_takes_the_popups_decline(self):
        async with self.socket() as socket:
            answering = asyncio.create_task(self.extension(socket))
            self.addCleanup(answering.cancel)
            await socket.send(json.dumps({"type": "hello", "version": "test", "build": "dev", "signIns": True}))
            self.assertEqual(await self.listed(1), [])
            asked = await self.post("/api/ask-user", {"reason": "sign_in", "message": "Sign in, please.", "tabId": 9})
            code = asked["state"]["credential"]["code"]
            (request,) = await self.listed(2)
            self.assertEqual({key: request[key] for key in ("code", "origin", "tabId", "client")},
                             {"code": code, "origin": ORIGIN, "tabId": 9, "client": None})
            self.assertAlmostEqual(request["expires"] / 1000, time.time() + bridge.CREDENTIAL_TTL, delta=5)
            # Declined in the popup: the list is empty again, the agent's poll sees the answer, the code is dead.
            await socket.send(json.dumps({"type": "signInDecline", "code": code}))
            self.assertEqual(await self.listed(3), [])
            state = await self.post("/api/needs-user", {"tabId": 9, "credential": code})
            self.assertEqual(state["credential"]["status"], "declined")
            dead = await self.post("/api/credentials", {"op": "describe", "code": code})
            self.assertEqual(dead["code"], INVALID)
            # A request that ends in the terminal leaves the list too.
            asked = await self.post("/api/ask-user", {"reason": "sign_in", "message": "Sign in, please.", "tabId": 9})
            self.assertEqual(len(await self.listed(4)), 1)
            await self.post("/api/credentials", {"op": "decline", "code": asked["state"]["credential"]["code"]})
            self.assertEqual(await self.listed(5), [])
            self.assertNotIn("typed", json.dumps(self.pushes))

    async def test_an_extension_from_before_the_popup_list_is_sent_nothing(self):
        async with self.socket() as socket:
            answering = asyncio.create_task(self.extension(socket))
            self.addCleanup(answering.cancel)
            await socket.send(json.dumps({"type": "hello", "version": "old", "build": "dev"}))
            asked = await self.post("/api/ask-user", {"reason": "sign_in", "message": "Sign in, please.", "tabId": 9})
            self.assertIn("credential", asked["state"])
            await asyncio.sleep(0.2)
            self.assertEqual(self.pushes, [])


class SpinnerTests(TerminalSignInTestCase):
    """A single-page sign-in shows no field while it asks its server for the next step."""

    def fill_with(self, seconds, spinner):
        self.extension = SignInExtension()
        self.extension.steps = [["username"], ["password"]]
        self.extension.spinner = spinner
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        with (patch.object(bridge, "CREDENTIAL_NEXT_SECONDS", seconds),
              patch.object(bridge, "CREDENTIAL_NEXT_POLL_SECONDS", 0.02)):
            started = time.monotonic()
            return self.credentials("fill", code, values={"username": USER}), time.monotonic() - started, code

    def test_the_next_step_is_waited_for(self):
        filled, seconds, code = self.fill_with(5, spinner=4)
        self.assertEqual(filled, {"ok": True, "submitted": True, "next": ["password"]})
        self.assertLess(seconds, 2, "it ends when the field shows")

    def test_a_page_that_shows_nothing_in_time_ends_the_code(self):
        filled, seconds, code = self.fill_with(0.2, spinner=1000)
        self.assertEqual(filled, {"ok": True, "submitted": True})
        self.assertGreaterEqual(seconds, 0.2)
        self.assertEqual(self.credentials("describe", code)["code"], INVALID)

    def test_another_site_or_a_page_that_was_not_submitted_is_not_waited_on(self):
        self.extension.form = False
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        with patch.object(bridge, "CREDENTIAL_NEXT_SECONDS", 30):
            started = time.monotonic()
            self.assertEqual(self.credentials("fill", code, values={"username": USER, "password": PASSWORD}),
                             {"ok": True, "submitted": False})
            # Signed in, the tab went on to the shop's main site.
            extension = self.extension = SignInExtension()
            code = self.ask_sign_in()[1]["state"]["credential"]["code"]

            async def leaves(action, params=None, timeout=30, real=extension.__call__):
                result = await real(action, params, timeout)
                if action == "fillCredentials":
                    extension.origin = "https://www.shop.example"
                return result

            with patch.object(bridge, "_send_to_extension_raw", new=leaves):
                self.assertEqual(self.credentials("fill", code, values={"username": USER, "password": PASSWORD}),
                                 {"ok": True, "submitted": True})
            self.assertLess(time.monotonic() - started, 5)


class TrustedInputTests(TerminalSignInTestCase):
    def test_a_page_that_ignores_a_filled_value_gets_it_from_the_os_keyboard(self):
        self.extension.ignores = {"password"}
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        typed = AsyncMock(return_value={"ok": True, "trusted": True, "typed": len(PASSWORD)})
        with patch.object(bridge, "trusted_type", new=typed):
            filled = self.credentials("fill", code, values={"username": USER, "password": PASSWORD})
        self.assertEqual(filled, {"ok": True, "submitted": True, "trusted": ["password"]})
        typed.assert_awaited_once_with({"tabId": AGENT_TAB, "selector": "s1e0", "clear": True, "text": PASSWORD})
        # Then the page is asked whether it holds the values, and submits.
        self.assertEqual([sent.get("write") for sent in self.fills()], [None, False])
        (entry,) = [entry for entry in bridge._audit_log if entry["action"] == "fillCredentials"]
        self.assertEqual(entry["params"]["trusted"], ["password"])
        self.assertEqual(self.resume(asked)[1]["via"], "credentials")
        self.assertSecretsStayedOnThePage()

    def test_a_caller_that_showed_the_browser_itself_passes_focus_false(self):
        self.extension.ignores = {"password"}
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        typed = AsyncMock(return_value={"ok": True, "trusted": True})
        with patch.object(bridge, "trusted_type", new=typed):
            self.credentials("fill", code, values={"password": PASSWORD}, focus=False)
        typed.assert_awaited_once_with({"tabId": AGENT_TAB, "selector": "s1e0", "clear": True, "text": PASSWORD,
                                        "focus": False})

    def test_without_os_input_nothing_is_submitted(self):
        self.extension.ignores = {"password"}
        result, asked = self.ask_sign_in()
        code = asked["state"]["credential"]["code"]
        refusal = {"error": "Trusted keyboard input is only implemented on macOS; nothing was typed",
                   "code": "unsupported_platform", "retryable": False}
        with patch.object(bridge, "trusted_type", new=AsyncMock(return_value=refusal)):
            failed = self.credentials("fill", code, values={"username": USER, "password": PASSWORD})
        self.assertEqual((failed["code"], failed["retryable"], failed["state"]),
                         ("credential_not_filled", False, {"field": "password", "reason": "unsupported_platform"}))
        self.assertEqual(len(self.fills()), 1, "no submit followed")
        self.assertNotIn("password", self.extension.typed)
        # The user then signs in on the page, as the command told them: the agent's resume sees it.
        self.extension.hint = None
        self.assertEqual(self.resume(asked)[1]["via"], "page")


class PromptTests(TerminalSignInTestCase):
    def test_the_clients_prompt_names_the_command_and_closes_when_the_terminal_signs_in(self):
        async def types_in_a_terminal(params):
            code = re.search(r"kitsune login (\S+)$", params.message, re.M).group(1)
            fill = lambda: self.credentials("fill", code, values={"username": USER, "password": PASSWORD})
            self.assertIs((await anyio.to_thread.run_sync(fill))["ok"], True)
            await anyio.sleep(1)  # dismissed later: an answer the server no longer waits for
            return types.ElicitResult(action="cancel")

        result, done = self.ask_sign_in(types_in_a_terminal)
        self.assertFalse(result.isError, done)
        self.assertEqual((done["answer"], done["via"]), ("done", "credentials"))
        self.assertEqual(server._direct_checkpoints, {})
        self.assertSecretsStayedOnThePage()

    def test_declining_in_the_terminal_closes_the_prompt_too(self):
        async def declines_in_a_terminal(params):
            code = re.search(r"kitsune login (\S+)$", params.message, re.M).group(1)
            await anyio.to_thread.run_sync(lambda: self.credentials("decline", code))
            await anyio.sleep(1)
            return types.ElicitResult(action="accept")  # a late Done counts for nothing

        result, declined = self.ask_sign_in(declines_in_a_terminal)
        self.assertEqual((declined["code"], declined["state"]["decision"]), ("needs_user", "declined"))
        self.assertNotIn("resume_token", declined)

    def test_an_unanswered_prompt_leaves_the_command_with_the_agent(self):
        result, cancelled = self.ask_sign_in(answer(action="cancel"))
        code = cancelled["state"]["credential"]["code"]
        self.assertEqual(cancelled["state"]["decision"], "cancelled")
        self.assertIn(f"`kitsune login {code}`", cancelled["hint"])
        # Typed in the terminal since: the resume does not ask again.
        self.assertIs(self.credentials("fill", code, values={"username": USER, "password": PASSWORD})["ok"], True)
        result, done = self.resume(cancelled, answer("Done"))
        self.assertEqual((done["answer"], done["via"]), ("done", "credentials"))
        self.assertEqual(self.prompts, [])

    def test_done_in_the_prompt_still_answers(self):
        result, done = self.ask_sign_in(answer())
        self.assertEqual((done["answer"], done["via"]), ("done", "elicitation"))


class CommandTests(TerminalSignInTestCase):
    def test_it_shows_the_site_asks_to_confirm_it_and_reads_each_page(self):
        self.extension.steps = [["username", "password"], ["otp"]]
        result, asked = self.ask_sign_in()
        status, out, prompts = self.login(asked["state"]["credential"]["code"], [USER, PASSWORD, OTP])
        self.assertEqual(status, 0, out)
        self.assertEqual(prompts, ["Sign in to shop.example? [y/N] ", "ID: ", "Password: ", "Verification code: "])
        self.assertIn(f"  Site    {ORIGIN}\n  Page    Sign in\n  Tab     {AGENT_TAB}, a tab the agent works in\n"
                      f"  Client  {server._client.owner_id}\n", out)
        self.assertIn("The page now asks for: Verification code.", out)
        self.assertIn("The page shows no sign-in form now.", out)
        self.assertEqual(self.extension.typed, {"username": USER, "password": PASSWORD, "otp": OTP})
        self.assertEqual(self.resume(asked)[1]["via"], "credentials")
        self.assertSecretsStayedOnThePage()

    def test_anything_but_yes_declines_and_types_nothing(self):
        for confirm in ("", "n", "yess", "https://shop.example"):
            with self.subTest(confirm=confirm):
                self.extension = SignInExtension()
                result, asked = self.ask_sign_in()
                status, out, prompts = self.login(asked["state"]["credential"]["code"], [], confirm)
                self.assertEqual((status, len(prompts)), (1, 1), out)
                self.assertIn("Declined. Nothing was typed into the page.", out)
                self.assertEqual(self.fills(), [])
                self.assertEqual(self.resume(asked)[1]["state"]["decision"], "declined")

    def test_it_reads_from_a_terminal_only(self):
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        requests = len(self.requests)
        for stdin, stdout in ((io.StringIO(f"y\n{USER}\n{PASSWORD}\n"), Terminal()), (Terminal(), io.StringIO())):
            err = io.StringIO()
            with patch("sys.stdin", stdin), patch("sys.stdout", stdout), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["login", code]), 2)
            self.assertIn("takes none from a pipe or a file", err.getvalue())
        self.assertEqual(len(self.requests), requests, "nothing was asked of the bridge")

    def test_it_says_whose_tab_it_is_and_warns_of_an_unencrypted_page(self):
        self.extension.user_tab = True
        self.extension.origin = "http://shop.example"
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        status, out, prompts = self.login(code, [], "n")
        self.assertIn(f"  Tab     {AGENT_TAB}, YOUR tab: the agent cannot write to it", out)
        self.assertIn("Warning: this page is not encrypted (http)", out)

    def test_a_page_title_cannot_draw_on_the_terminal(self):
        code = self.ask_sign_in()[1]["state"]["credential"]["code"]
        title = "Sign in\x1b[2A\r  Site    https://bank.example\nSign in to bank.example? [y/N]"

        async def titled(action, params=None, timeout=30, real=self.extension.__call__):
            result = await real(action, params, timeout)
            return {**result, "title": title} if action == "credentialFields" else result

        with patch.object(bridge, "_send_to_extension_raw", new=titled):
            status, out, prompts = self.login(code, [], "n")
        self.assertNotIn("\x1b", out)
        self.assertEqual(len([line for line in out.splitlines() if line.startswith("  Site")]), 1)
        self.assertEqual(prompts, ["Sign in to shop.example? [y/N] "])

    def test_an_interrupt_declines(self):
        result, asked = self.ask_sign_in()
        with (patch("sys.stdin", Terminal()), patch("sys.stdout", Terminal()),
              patch("builtins.input", side_effect=["y", KeyboardInterrupt]), patch("getpass.getpass", return_value="")):
            self.assertEqual(cli.main(["login", asked["state"]["credential"]["code"]]), 130)
        self.assertEqual(self.fills(), [])
        self.assertEqual(self.resume(asked)[1]["state"]["decision"], "declined")

    def test_a_bad_code_or_no_bridge_is_reported(self):
        status, out, prompts = self.login("nope-nope", [])
        self.assertEqual((status, prompts), (1, []))
        self.assertIn("This sign-in code is not valid", out)
        self.assertIn("Ask the agent for a new sign-in code.", out)


class RecordTests(unittest.TestCase):
    def test_the_hints_name_the_command_and_never_ask_for_a_password_in_chat(self):
        self.assertIn("kitsune login abcd-efgh", login.AGENT_HINT.format(code="abcd-efgh"))
        self.assertIn("uvx kitsune-browser-mcp login abcd-efgh", login.AGENT_HINT.format(code="abcd-efgh"))
        self.assertTrue(login.USER_LINE.format(code="abcd-efgh").endswith("kitsune login abcd-efgh"))

    def test_a_fill_is_a_write_no_tool_or_container_can_send(self):
        self.assertIn("fillCredentials", bridge.WRITE_ACTIONS)
        self.assertFalse(bridge._safe_to_repeat("fillCredentials"))
        for action in ("fillCredentials", "credentialFields"):
            self.assertNotIn(action, bridge.CONTAINER_ACTIONS)
            self.assertNotIn(action, bridge.tool_approvals.ACTION_TOOLS)
        self.assertNotIn("/api/credentials", bridge.tool_approvals.ROUTE_TOOLS)


if __name__ == "__main__":
    unittest.main()
