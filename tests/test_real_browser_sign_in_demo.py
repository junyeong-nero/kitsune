"""`kitsune login` against the demo shop of scripts/sign_in_demo.py (#717), in a real browser.

Opt-in and built on tests/real_browser_harness.py, which documents how to run it. The demo's pages
behave as real sign-ins do, and its server checks what they send: a form that comes back with an
error after a wrong password, and a single-page sign-in whose fields are controlled like a
framework's, with a disabled button, a spinner between its steps and a session cookie at the end.
The command runs on a pseudo-terminal as in test_real_browser_terminal_sign_in.
"""
import asyncio
import json
import os
from pathlib import Path
import sys
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import real_browser_harness as harness
from test_real_browser_terminal_sign_in import CODE, CONFIRM, ID, PASS, run_login

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import sign_in_demo  # noqa: E402

ACCOUNT, ORDER = sign_in_demo.ACCOUNT, sign_in_demo.ORDER
WRONG_PASSWORD, WRONG_CODE = "not-the-Passw0rd", "135791"
TYPED = (ACCOUNT["id"], ACCOUNT["password"], ACCOUNT["otp"], WRONG_PASSWORD, WRONG_CODE)


@unittest.skipIf(os.name == "nt", "the command is run on a POSIX pseudo-terminal")
class RealBrowserSignInDemoTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = sign_in_demo.site()
        cls.site = harness.FixtureServer(cls.demo)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()
        cls.wait_for_extension()

    def setUp(self):
        self.demo.attempts.clear()
        self.demo.sessions.clear()
        # The browser may still hold an earlier test's session cookie; the server no longer knows it.

    def ask(self, tab):
        asked = self.call("/api/ask-user", {"reason": "sign_in", "message": "Sign in to the shop.", "tabId": tab})
        self.assertIn("credential", asked.get("state", {}), asked)
        return asked["state"]["credential"]["code"]

    def login(self, code, *replies):
        return run_login(dict(self.bridge.env), code, replies)

    def assertNotKept(self, *texts):
        """Nothing typed in the terminal is in what an agent read (texts), the audit log or the bridge's logs."""
        kept = json.dumps([texts, self.call("/api/audit", {"limit": 500}), self.call("/api/logs")]) + self.bridge.log()
        for typed in TYPED:
            self.assertNotIn(typed, kept)

    def test_an_agent_gets_to_the_account_through_the_form_after_a_wrong_password(self):
        seen = []

        async def agent():
            server = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"],
                                           env={**self.bridge.env, "KITSUNE_SCRIPTING": "0"})
            async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
                await session.initialize()

                async def call(name, arguments):
                    result = await session.call_tool(name, arguments)
                    seen.append(result.content[0].text)
                    return json.loads(result.content[0].text)

                # The task: the account page, which is behind the sign-in.
                opened = await call("browser_tabs", {"action": "new", "url": self.site.origin + "/account"})
                asked = await call("browser_ask_user", {"reason": "sign_in", "message": "Sign in to the shop."})
                terminal = asyncio.create_task(asyncio.to_thread(
                    self.login, asked["state"]["credential"]["code"], (CONFIRM, "y"),
                    (ID, ACCOUNT["id"]), (PASS, WRONG_PASSWORD), (ID, ACCOUNT["id"]), (PASS, ACCOUNT["password"])))
                resumed = await call("browser_resume", {"call": asked["call"], "resume_token": asked["resume_token"],
                                                        "wait": 90})
                status, shown = await terminal
                account = await call("browser_snapshot", {})
                await call("browser_tabs", {"action": "close"})
                return opened, asked, resumed, account, status, shown

        opened, asked, resumed, account, status, shown = asyncio.run(asyncio.wait_for(agent(), 180))
        self.assertEqual(status, 0, shown)
        self.assertEqual(opened["needs_user"]["reason"], "sign_in", "the account page sent the agent to the sign-in")
        self.assertEqual(asked["state"]["url"], self.site.origin + "/classic")
        # The first attempt came back with the form, so the command asked again; the agent waited for the end.
        self.assertIn("Submitted. The page now asks for: ID, Password.", shown)
        self.assertEqual((resumed["answer"], resumed["via"]), ("done", "credentials"), resumed)
        self.assertEqual(self.demo.attempts, [
            ("/classic", {"id": ACCOUNT["id"], "pw": WRONG_PASSWORD}, False),
            ("/classic", {"id": ACCOUNT["id"], "pw": ACCOUNT["password"]}, True)])
        # Signed in, the agent reads what the task was about.
        self.assertIn(f"#{ORDER}", account["snapshot"])
        self.assertNotIn(ACCOUNT["password"], shown)
        self.assertNotIn(WRONG_PASSWORD, shown)
        self.assertNotKept(*seen)

    def test_the_single_page_sign_in_takes_an_id_a_password_and_a_code(self):
        # Each step's spinner stays 2.5 s: the command waits for the field after it instead of ending.
        tab = self.open_tab(self.site.origin + "/app?wait=2500")
        code = self.ask(tab)
        status, shown = self.login(code, (CONFIRM, "y"), (ID, ACCOUNT["id"]), (PASS, ACCOUNT["password"]),
                                   (CODE, WRONG_CODE), (CODE, ACCOUNT["otp"]))
        self.assertEqual(status, 0, shown)
        # The page sent its own state, which only input it accepted updates, and each step's button was enabled by it.
        self.assertEqual(self.demo.attempts, [
            ("/api/id", ACCOUNT["id"], True), ("/api/password", ACCOUNT["password"], True),
            ("/api/otp", WRONG_CODE, False), ("/api/otp", ACCOUNT["otp"], True)])
        self.assertEqual(shown.count("The page now asks for: Verification code."), 2, shown)
        self.assertIn("The page shows no sign-in form now.", shown)
        signed_in = self.call("/api/snapshot", {"tabId": tab, "text": True})
        self.assertIn("Welcome back, Fox", signed_in["snapshot"])
        # The session the sign-in set opens the account page.
        self.assert_ok(self.call("/api/navigate", {"tabId": tab, "url": self.site.origin + "/account"}))
        account = self.call("/api/snapshot", {"tabId": tab, "text": True})
        self.assertIn(f"#{ORDER}", account["snapshot"])
        self.assertEqual(self.call("/api/needs-user", {"tabId": tab, "credential": code})["credential"],
                         {"status": "done", "submitted": True})
        self.assertNotKept(json.dumps([signed_in, account]))

    def test_a_code_typed_a_digit_a_box_is_filled_and_the_page_submits_it_itself(self):
        tab = self.open_tab(self.site.origin + "/app?boxes")
        code = self.ask(tab)
        status, shown = self.login(code, (CONFIRM, "y"), (ID, ACCOUNT["id"]), (PASS, ACCOUNT["password"]),
                                   (CODE, ACCOUNT["otp"]))
        self.assertEqual(status, 0, shown)
        # Six boxes and no button: the page took each digit into its state and sent the code once.
        self.assertEqual(self.demo.attempts, [
            ("/api/id", ACCOUNT["id"], True), ("/api/password", ACCOUNT["password"], True),
            ("/api/otp", ACCOUNT["otp"], True)])
        signed_in = self.call("/api/snapshot", {"tabId": tab, "text": True})
        self.assertIn("Welcome back, Fox", signed_in["snapshot"])
        self.assertNotKept(json.dumps(signed_in))

    def test_a_verification_code_alone_is_typed_in_the_terminal(self):
        # A page that asks for the second factor only, as a site does on a new device.
        tab = self.open_tab(self.site.origin + "/verify")
        hint = self.call("/api/page-info", {"tabId": tab})["needs_user"]
        self.assertEqual((hint["reason"], hint["evidence"], hint["message"]),
                         ("sign_in", {"field": "one-time-code"}, "Enter the verification code this page asks for."))
        code = self.ask(tab)
        self.assertEqual(self.call("/api/credentials", {"op": "describe", "code": code})["fields"], ["otp"])
        status, shown = self.login(code, (CONFIRM, "y"), (CODE, WRONG_CODE), (CODE, ACCOUNT["otp"]))
        self.assertEqual(status, 0, shown)
        self.assertNotIn(ID, shown, "only the code was asked for")
        self.assertEqual(self.demo.attempts, [("/verify", WRONG_CODE, False), ("/verify", ACCOUNT["otp"], True)])
        self.assertEqual(self.call("/api/page-info", {"tabId": tab})["url"], self.site.origin + "/account")
        self.assertNotIn(ACCOUNT["otp"], shown)
        self.assertNotKept()


if __name__ == "__main__":
    unittest.main()
