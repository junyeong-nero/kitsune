"""Code-first scripts stop safely; browser_recover's tool action runs just the held operation, and its
resume and ask actions are browser_resume and browser_ask_user (#698)."""
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

import anyio
from mcp.shared.memory import create_connected_server_and_client_session

from kitsune import bridge, script_runner, server
from test_elicitation_approval import ElicitationTestCase, answer_with

OLD_CALLS = re.compile(r"browser_(resume|ask_user|tools_call)")


def recover(name, arguments=None):
    """browser_recover's tool action: name alone describes the tool, with arguments it runs."""
    return {"action": "tool", "name": name, **({} if arguments is None else {"arguments": arguments})}


class CodeFirstRecoveryTests(ElicitationTestCase):
    ask = True

    def setUp(self):
        super().setUp()
        patcher = patch.dict(server._direct_checkpoints, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assertNothingSent(self):
        """No bridge request but the call statistics, and nothing to the extension."""
        self.assertEqual({request["path"] for request in self.requests} - {"/api/mcp-activity"}, set())
        self.assertEqual(self.extension.sent, [])

    def test_the_surface_lists_one_recovery_tool_with_the_annotations_of_what_it_can_run(self):
        async def listed():
            async with create_connected_server_and_client_session(server.mcp) as session:
                return {tool.name: tool for tool in (await session.list_tools()).tools}
        tools = anyio.run(listed)
        self.assertEqual(set(tools), {"browser_tabs", "browser_take_screenshot", "browser_run_python",
                                      "browser_recover"})
        tool = tools["browser_recover"]
        self.assertEqual(tool.inputSchema["required"], ["action"])
        self.assertEqual(tool.inputSchema["properties"]["action"]["enum"], ["resume", "ask", "tool"])
        self.assertEqual(set(tool.inputSchema["properties"]) - {"action"},
                         {parameter for _, accepted in server.RECOVER_ACTIONS.values() for parameter in accepted})
        # Its tool action runs tools up to destructive ones, so it is not read-only as browser_ask_user was.
        self.assertEqual((tool.annotations.readOnlyHint, tool.annotations.destructiveHint), (False, True))
        self.assertNotIn("\n\n", tool.description, "truncating clients send only the first paragraph")

    def test_a_parameter_of_another_action_is_refused_and_nothing_is_sent(self):
        for arguments, unknown in (
                ({"action": "resume", "call": 1, "resume_token": "t" * 32, "reason": "other"}, ["reason"]),
                ({"action": "ask", "reason": "other", "message": "Pick a seat", "name": "browser_click"}, ["name"]),
                ({"action": "tool", "name": "browser_click", "arguments": {"target": "#send"}, "call": 1,
                  "message": "x"}, ["call", "message"])):
            with self.subTest(action=arguments["action"]):
                result, payload = self.call("browser_recover", arguments)
                self.assertTrue(result.isError)
                self.assertEqual(payload["code"], "invalid_argument")
                self.assertEqual(payload["error"],
                                 f"browser_recover action={arguments['action']} does not take {', '.join(unknown)}")
                self.assertEqual(payload["state"], {
                    "action": arguments["action"], "unknown": unknown,
                    "arguments": list(server.RECOVER_ACTIONS[arguments["action"]][1])})
        self.assertNothingSent()

    def test_a_missing_or_invalid_parameter_names_the_action_and_nothing_is_sent(self):
        for arguments, error, state in (
                ({"action": "resume", "call": 1}, "browser_recover action=resume: resume_token is required",
                 {"missing": ["resume_token"], "arguments": ["call", "resume_token", "observed", "wait"]}),
                ({"action": "ask", "reason": "sign_in"}, "browser_recover action=ask: message is required",
                 {"missing": ["message"], "arguments": ["reason", "message", "tab_id"]}),
                ({"action": "tool"}, "browser_recover action=tool: name is required",
                 {"missing": ["name"], "arguments": ["name", "arguments"]})):
            with self.subTest(action=arguments["action"]):
                result, payload = self.call("browser_recover", arguments)
                self.assertTrue(result.isError)
                self.assertEqual((payload["code"], payload["error"], payload["state"]),
                                 ("invalid_argument", error, state))
                self.assertNotRegex(payload["hint"], OLD_CALLS)
        for arguments, argument in (({"action": "undo"}, "action"),
                                    ({"action": "ask", "reason": "bored", "message": "x"}, "reason"),
                                    ({"action": "resume", "call": "seven", "resume_token": "t"}, "call")):
            with self.subTest(invalid=argument):
                result, payload = self.call("browser_recover", arguments)
                self.assertTrue(result.isError)
                self.assertEqual(payload["code"], "invalid_argument")
                self.assertEqual([item["argument"] for item in payload["state"]["invalid"]], [argument])
                self.assertTrue(payload["error"].startswith("browser_recover: "), payload["error"])
                self.assertNotRegex(payload["hint"], OLD_CALLS)
        self.assertNothingSent()

    def test_a_script_stop_is_recovered_then_resumed_with_calls_the_surface_lists(self):
        # #698 acceptance: a needs_user stop can still be resumed, by the one tool tools/list has for it.
        self.extension.url = "https://example.test/form"
        result, stopped = self.call("browser_run_python", {"code": "tab.fill('#name', 'Ada'); tab.click('#send')"})
        self.assertEqual(stopped["failed_operation"]["recovery_tool"], "browser_click")
        self.assertIn('browser_recover(action="tool", name=recovery_tool)', stopped["failed_operation"]["hint"])
        self.assertIn("browser_recover action=tool", stopped["hint"])
        self.assertNotRegex(json.dumps(stopped), OLD_CALLS)
        result, held = self.call("browser_recover", recover("browser_click", {"target": "#send"}))
        self.assertTrue(result.isError)
        self.assertEqual((held["code"], held["state"]["reason"]), ("needs_user", "approval"))
        self.assertIn('browser_recover(action="resume", call, resume_token) checks the hold again', held["hint"])
        self.assertNotRegex(held["hint"], OLD_CALLS)
        self.assertEqual(server._direct_checkpoints[held["call"]]["tool"], "browser_click")
        self.assertEqual(self.extension.actions("click"), [])
        with patch.dict(bridge._policy, {"ask": False}):  # the user turned ask-before-act off
            result, done = self.call("browser_recover", {"action": "resume", "call": held["call"],
                                                         "resume_token": held["resume_token"]})
        self.assertFalse(result.isError, done)
        self.assertEqual(len(self.extension.actions("click")), 1)
        self.assertEqual(len(self.extension.actions("fill")), 1, "the script's fill is not sent again")
        self.assertEqual(server._direct_checkpoints, {})

    def test_each_action_reaches_the_bridge_as_the_tool_behind_it(self):
        # Per-tool approvals and the audit log see browser_ask_user and browser_click, not browser_recover.
        from kitsune.task_modes import GATEWAY_TOOL_HEADER, TOOL_HEADER
        self.call("browser_recover", {"action": "ask", "reason": "other", "message": "Pick a seat"})
        asked = [request["headers"] for request in self.requests if request["path"] == "/api/ask-user"]
        self.assertEqual([(headers[TOOL_HEADER], headers.get(GATEWAY_TOOL_HEADER)) for headers in asked],
                         [("browser_ask_user", None)])
        self.call("browser_recover", recover("browser_click", {"target": "#send"}))
        self.assertEqual({(request["headers"][TOOL_HEADER], request["headers"].get(GATEWAY_TOOL_HEADER))
                          for request in self.clicks()}, {("browser_click", "browser_click")})

    def test_describe_does_not_execute_and_does_not_publish(self):
        for name in ("browser_click", "browser_scroll", "browser_cookies"):
            with self.subTest(name=name):
                result, payload = self.call("browser_recover", recover(name))
                self.assertFalse(result.isError, payload)
                self.assertEqual(payload["name"], name)
                self.assertIn("inputSchema", payload)
        self.assertEqual(self.extension.sent, [])
        self.assertFalse(set(server.MINIMAL_TOOLS) & {"browser_click", "browser_scroll", "browser_cookies"})

    def test_script_then_direct_approval_never_replays_the_previous_fill(self):
        self.extension.url = "https://example.test/form"
        result, stopped = self.call("browser_run_python", {
            "code": "tab.fill('#name', 'Ada'); tab.click('#send'); tab.fill('#after', 'not yet')"})
        self.assertTrue(result.isError)
        self.assertEqual(stopped["code"], "script_operation_failed")
        self.assertEqual(stopped["failed_operation"]["recovery_tool"], "browser_click")
        self.assertEqual(len(self.extension.actions("fill")), 1)
        self.assertEqual(self.extension.actions("click"), [])
        self.assertNotIn("resume_token", stopped, "a whole script must never be checkpointed")
        self.assertNoToken()
        result, recovered = self.call("browser_recover", recover("browser_click", {"target": "#send"}),
                                      answer_with("accept", "Approve"))
        self.assertFalse(result.isError, recovered)
        self.assertEqual(len(self.extension.actions("click")), 1)
        self.assertEqual(len(self.extension.actions("fill")), 1)
        self.assertEqual(len(self.prompts), 1)
        self.assertIn("Tool: browser_click", self.prompts[0].message)
        self.assertNoToken()
        result, completed = self.call("browser_run_python", {"code": "tab.fill('#after', 'remaining')"})
        self.assertFalse(result.isError, completed)
        self.assertEqual([item["value"] for item in self.extension.actions("fill")], ["Ada", "remaining"])

    def test_empty_accept_or_decline_never_runs_the_recovery_action(self):
        for answer in (answer_with("accept"), answer_with("accept", "Decline"), answer_with("decline")):
            result, payload = self.call("browser_recover", recover("browser_click", {"target": "#send"}), answer)
            self.assertTrue(result.isError, payload)
            self.assertIn(payload["state"]["decision"], ("declined", "cancelled"))
            self.assertEqual(self.extension.actions("click"), [])
            self.assertNoToken()

    def test_non_eliciting_recovery_keeps_the_existing_explicit_token_flow(self):
        result, held = self.call("browser_recover", recover("browser_click", {"target": "#send"}))
        self.assertTrue(result.isError)
        token = held["state"]["confirmToken"]
        self.assertIn(token, bridge._confirm_tokens)
        self.assertEqual(self.extension.actions("click"), [])
        result, done = self.call("browser_recover", recover("browser_click", {"target": "#send",
                                                                              "confirm_token": token}))
        self.assertFalse(result.isError, done)
        self.assertEqual(len(self.extension.actions("click")), 1)

    def test_recovery_rejects_recursive_calls_and_validates_arguments(self):
        for name, arguments in (("browser_run_python", {"code": "pass"}),
                                ("browser_recover", {"action": "tool", "name": "browser_click"}),
                                ("browser_tools_call", {"name": "browser_click"}),
                                ("browser_tools_publish", {"names": ["browse"]}),
                                ("browser_click", {"not_an_argument": "#send"})):
            with self.subTest(name=name):
                result, payload = self.call("browser_recover", recover(name, arguments))
                self.assertTrue(result.isError)
                self.assertNotRegex(payload["hint"], OLD_CALLS)
        self.assertEqual(self.extension.actions("click"), [])

    def test_the_old_names_still_answer_a_direct_call(self):
        # Listing is discovery, not authorization: a client that kept the list of before #698 still works.
        result, payload = self.call("browser_tools_call", {"name": "browser_click"})
        self.assertEqual((result.isError, payload["name"]), (False, "browser_click"))
        result, payload = self.call("browser_ask_user", {"reason": "other", "message": "Pick a seat"})
        self.assertEqual(payload["code"], "needs_user")
        result, payload = self.call("browser_resume", {"call": 987654, "resume_token": "x" * 32})
        self.assertEqual(payload["code"], "checkpoint_not_found")


class SurfaceHintTests(unittest.TestCase):
    """#698: a hint names the recovery call of the surface the session uses."""

    def test_legacy_calls_become_browser_recover_actions(self):
        for legacy, code_first in (
                ("browser_resume(call, resume_token) asks", 'browser_recover(action="resume", call, resume_token) asks'),
                ("ask them: browser_ask_user(reason, message).", 'ask them: browser_recover(action="ask", reason, message).'),
                ('browser_tools_call(name="browser_click") without', 'browser_recover(action="tool", name="browser_click") without'),
                ("ask them (browser_ask_user) to", "ask them (browser_recover action=ask) to"),
                ("browser_resume asked nothing", "browser_recover action=resume asked nothing"),
                ("browser_tabs action=select, then browser_snapshot", "browser_tabs action=select, then browser_snapshot")):
            self.assertEqual(server._surface_hint(legacy), code_first)

    def test_only_hints_of_a_bridge_reply_change(self):
        reply = {"error": "browser_ask_user was refused", "hint": "Call browser_ask_user(reason, message).",
                 "state": {"tool": "browser_ask_user"}, "text": "docs: browser_resume(call, resume_token)",
                 "needs_user": {"hint": "ask them: browser_ask_user(reason, message)."},
                 "results": [{"hint": "Ask (browser_ask_user)."}, "browser_resume", None]}
        self.assertIs(server._surface_hints(reply), reply)
        self.assertEqual(reply, {
            "error": "browser_ask_user was refused", "hint": 'Call browser_recover(action="ask", reason, message).',
            "state": {"tool": "browser_ask_user"}, "text": "docs: browser_resume(call, resume_token)",
            "needs_user": {"hint": 'ask them: browser_recover(action="ask", reason, message).'},
            "results": [{"hint": "Ask (browser_recover action=ask)."}, "browser_resume", None]})
        for reply in ("text", None, 3, []):
            self.assertEqual(server._surface_hints(reply), reply)

    def test_every_hint_that_names_a_recovery_call_names_one_the_surface_lists(self):
        root = Path(server.__file__).resolve().parents[2]
        background = (root / "extension" / "background" / "background.js").read_text(encoding="utf-8")
        with patch.object(bridge, "_mac_accessibility_trusted", return_value=False), \
                patch.object(bridge, "_mac_accessibility_prompt"), \
                patch.object(bridge, "_mac_responsible_app", return_value=None):
            accessibility = bridge._mac_accessibility_refusal("trustedClick", "nothing was clicked")["hint"]
        self.assertIn("browser_ask_user", accessibility)
        hints = [bridge.NEEDS_USER_HINT, accessibility,
                 *re.findall(r"'[^'\n]*browser_ask_user[^'\n]*'", background),
                 *server.RESUME_HINTS.values(), server.UNASKED_REQUEST_HINT, server.UNASKED_APPROVAL_HINT]
        self.assertTrue(any("browser_ask_user" in hint for hint in hints[2:3]), "the extension's dialog_open hint")
        for hint in hints:
            self.assertNotRegex(server._surface_hint(hint), OLD_CALLS)
        # The bridge's replies reach the tools and the scripts through this client.
        self.assertIsInstance(server._client, server._SurfaceClient)
        with patch.object(server.BridgeClient, "request", return_value={"needs_user": {"hint": bridge.NEEDS_USER_HINT}}):
            self.assertNotRegex(server._client.request("POST", "/api/click")["needs_user"]["hint"], OLD_CALLS)
        # A script's own hints are written for this surface: only it runs scripts.
        source = Path(script_runner.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(source, OLD_CALLS)
        self.assertNotRegex(server.mcp._mcp_server.instructions, OLD_CALLS)
        self.assertIn("browser_recover action=ask", server.mcp._mcp_server.instructions)

    def test_only_known_strings_name_a_recovery_call_outside_the_mcp_server(self):
        # A string that tells the model to call one of the three tools must reach it as a "hint" of a
        # bridge reply (_surface_hints) or be written in server.py with _surface_hint. A new one here
        # fails until it is checked and counted.
        package = Path(server.__file__).parent

        def naming(module):
            tree = ast.parse((package / module).read_text(encoding="utf-8"))
            documented = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            docstrings = {id(node.body[0].value) for node in ast.walk(tree) if isinstance(node, documented)
                          and node.body and isinstance(node.body[0], ast.Expr)}
            return [node.value for node in ast.walk(tree)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
                    and OLD_CALLS.search(node.value) and not OLD_CALLS.fullmatch(node.value)]

        for module in ("tools.py", "playwright_tools.py", "browser.py", "script_runner.py", "script_worker.py",
                       "bridge_client.py", "errors.py"):
            self.assertEqual(naming(module), [], module)
        self.assertEqual(len(naming("bridge.py")), 2, "NEEDS_USER_HINT and the Accessibility hint")
        extension = package.parents[1] / "extension"
        lines = [line for path in extension.rglob("*.js") if path.name != "tool-approvals.js"
                 for line in path.read_text(encoding="utf-8").splitlines()
                 if OLD_CALLS.search(line) and not line.lstrip().startswith("//")]
        self.assertEqual(len(lines), 1, "dialogOpenError's hint")

    def test_the_readme_and_the_landing_page_count_the_tools_the_surface_lists(self):
        root = Path(server.__file__).resolve().parents[2]
        count = {4: "Four"}[len(server.MINIMAL_TOOLS)]
        self.assertIn(f"**A small tool surface.** {count} tools:", (root / "README.md").read_text(encoding="utf-8"))
        self.assertIn(f"<dt>Tools</dt><dd>{count}: ",
                      (root / "landing" / "index.html").read_text(encoding="utf-8"))

    def test_the_legacy_surface_keeps_its_tools_and_its_wording(self):
        probe = ("import asyncio, json; from kitsune import server; print(json.dumps({"
                 "'tools': [t.name for t in asyncio.run(server.mcp.list_tools())], "
                 "'registered': 'browser_recover' in server.TOOL_GROUPS or "
                 "server.mcp._tool_manager.get_tool('browser_recover') is not None, "
                 "'token': server.RESUME_HINTS['token'], "
                 "'reply': server._client.__class__.__mro__[1].__name__, "
                 "'hint': server._surface_hints({'hint': 'browser_ask_user(reason, message)'})['hint'], "
                 "'instructions': server.mcp._mcp_server.instructions}))")
        legacy = json.loads(subprocess.run([sys.executable, "-c", probe], env={**os.environ, "KITSUNE_SCRIPTING": "0"},
                                           capture_output=True, text=True, check=True).stdout)
        self.assertTrue({"browser_resume", "browser_ask_user", "browser_tools_call"} <= set(legacy["tools"]))
        self.assertNotIn("browser_recover", legacy["tools"])
        self.assertFalse(legacy["registered"])
        self.assertTrue(legacy["token"].startswith("browser_resume(call, resume_token) checks the hold again"))
        self.assertEqual(legacy["hint"], "browser_ask_user(reason, message)")
        self.assertIn("else browser_ask_user, to hand a step to the user", legacy["instructions"])


if __name__ == "__main__":
    unittest.main()
