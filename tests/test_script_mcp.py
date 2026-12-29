"""Minimal-surface registration and real MCP protocol calls, with only the bridge transport mocked."""
import ast
import inspect
import json
import os
import re
import subprocess
import sys
import unittest

PROBE = '''
import asyncio, json, re
from unittest.mock import patch
from mcp.shared.memory import create_connected_server_and_client_session
from kitsune import server

def request(method, route, **kwargs):
    if route == "/api/tabs":
        return {"tabs": [{"id": 7}]}
    if route == "/api/snapshot":
        return {"snapshot": '- heading "Example"'}
    if route == "/api/click" and kwargs["json"].get("ref") == "e15":
        return {"ok": True, "tag": "button", "target_ref": "e15", "snapshot_delta": True,
                "snapshot": '- text "Saved Ada"'}
    if route == "/api/click":
        return {"error": "Write needs user help", "code": "needs_user", "call": 1,
                "state": {"reason": "user_active", "tabId": 7}}
    return {"ok": True}

async def main():
    with patch.object(server._client, "request", side_effect=request):
        async with create_connected_server_and_client_session(server.mcp) as session:
            listed = await session.list_tools()
            names = [tool.name for tool in listed.tools]
            result = {"tools": names,
                      "definition_chars": sum(len(json.dumps(tool.model_dump(mode="json", exclude_none=True),
                                                             ensure_ascii=False, separators=(",", ":"))) for tool in listed.tools),
                      "instructions_chars": len(server.mcp._mcp_server.instructions),
                      "schemas": {tool.name: tool.inputSchema for tool in listed.tools},
                      # As browser_recover's tool action describes them.
                      "described_schemas": {name: tool.inputSchema for name, tool in (await server.mcp.all_tools()).items()
                                            if name in ("browser_tabs", "browser_take_screenshot")}}
            if "browser_run_python" in names:
                tool = next(tool for tool in listed.tools if tool.name == "browser_run_python")
                result.update(schema=tool.inputSchema, description=tool.description)
                ok = await session.call_tool("browser_run_python", {"code": "result = browser.tabs()"})
                snapshots = await session.call_tool("browser_run_python", {
                    "code": 'result = [browser.tab(t["id"]).snapshot() for t in browser.tabs()]'})
                result["snapshots"] = json.loads(snapshots.content[0].text)
                example = re.search(r"Example: (.+)\\.\\n", tool.description).group(1)
                ran = await session.call_tool("browser_run_python", {"code": "tab = browser.tab(7)\\n" + example})
                result.update(example=example, example_result=json.loads(ran.content[0].text))
                failed = await session.call_tool("browser_run_python", {"code": "browser.tab(7).click('#send')"})
                invalid = await session.call_tool("browser_run_python", {"code": "pass", "timeout": 0})
                too_long = await session.call_tool("browser_run_python", {"code": "pass", "timeout": 121})
                result['over_limit'] = too_long.isError
                described = await session.call_tool("browser_recover", {"action": "tool", "name": "browser_click"})
                recovered = await session.call_tool("browser_recover", {
                    "action": "tool", "name": "browser_click", "arguments": {"target": "#send"}})
                gateway = await session.call_tool("browser_tools_publish", {"names": ["browser_hover"]})
                result["listed_after"] = [tool.name for tool in (await session.list_tools()).tools]
                result.update(ok=json.loads(ok.content[0].text), failed=json.loads(failed.content[0].text),
                              described=json.loads(described.content[0].text),
                              recovered=json.loads(recovered.content[0].text), gateway=json.loads(gateway.content[0].text),
                              statuses=[ok.isError, failed.isError, invalid.isError])
            return result
print(json.dumps(asyncio.run(main())))
'''


class ScriptMcpTests(unittest.TestCase):
    def probe(self, enabled, *, compact=None):
        """enabled None leaves KITSUNE_SCRIPTING unset; compact None leaves KITSUNE_COMPACT_OPERATIONS unset."""
        # #743: KITSUNE_HELPERS=0, so results do not depend on the developer's ~/.kitsune/helpers.
        env = {**{key: value for key, value in os.environ.items()
                  if key not in ("KITSUNE_SCRIPTING", "KITSUNE_COMPACT_OPERATIONS")},
               "KITSUNE_HELPERS": "0"}
        if compact is not None:
            env["KITSUNE_COMPACT_OPERATIONS"] = ("1" if compact else "0") if isinstance(compact, bool) else compact
        if enabled is not None:
            env["KITSUNE_SCRIPTING"] = "1" if enabled else "0"
        reply = subprocess.run([sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        return json.loads(reply.stdout)

    def test_minimal_surface_is_the_default_and_zero_keeps_the_legacy_list(self):
        # #525: unset selects the minimal surface; KITSUNE_SCRIPTING=0 is the legacy opt-out.
        self.assertEqual(set(self.probe(None)["tools"]), set(self.probe(True)["tools"]))
        legacy = self.probe(False)["tools"]
        self.assertNotIn("browser_run_python", legacy)
        self.assertIn("browser_hover", legacy)

    def test_other_values_are_refused_at_startup(self):
        for value in ("true", "yes", "2"):
            with self.subTest(value=value):
                env = {**os.environ, "KITSUNE_SCRIPTING": value}
                reply = subprocess.run([sys.executable, "-c", "import kitsune.server"], env=env,
                                       capture_output=True, text=True, timeout=30)
                self.assertNotEqual(reply.returncode, 0)
                self.assertIn("KITSUNE_SCRIPTING must be 0 or 1", reply.stderr)

    def test_code_first_list_has_two_tools_with_direct_recovery_but_no_publication(self):
        # #698: browser_resume, browser_ask_user and browser_tools_call are browser_recover's actions, and
        # browser_recover is listed once the script's needs_user stop needs it; it answered before. Scripts
        # take screenshots, so browser_take_screenshot is not listed.
        expected = {"browser_tabs", "browser_run_python"}
        result = self.probe(True)
        self.assertEqual(set(result["tools"]), expected)
        self.assertEqual(set(result["listed_after"]), expected | {"browser_recover"})
        self.assertEqual(result["described"]["name"], "browser_click")
        self.assertIn("target", result["described"]["inputSchema"]["properties"])
        self.assertNotIn("inputSchema", result["recovered"])
        self.assertEqual(result["gateway"]["code"], "tool_moved_to_python")

    def test_minimal_definitions_and_instructions_are_smaller_with_the_script_guide_included(self):
        legacy, minimal = self.probe(False), self.probe(True)
        self.assertLess(minimal["definition_chars"] + minimal["instructions_chars"],
                        legacy["definition_chars"] + legacy["instructions_chars"])

    def test_scripting_shortens_only_core_parameter_descriptions(self):
        from kitsune import playwright_tools

        def structure(schema):
            if isinstance(schema, dict):
                return {keyword: structure(value) for keyword, value in schema.items()
                        if keyword not in ("description", "$schema")}
            return schema

        # #698: neither core tool is listed as it is on the legacy surface any more; browser_recover's
        # tool action describes both with the shorter descriptions.
        legacy, minimal = self.probe(False)["schemas"], self.probe(True)["described_schemas"]
        shared = set(minimal) & set(playwright_tools.SCHEMAS)
        self.assertEqual(len(shared), 2)
        for name in shared:
            with self.subTest(tool=name):
                self.assertEqual(legacy[name], playwright_tools.SCHEMAS[name]["inputSchema"], "legacy stays verbatim")
                self.assertEqual(structure(minimal[name]), structure(legacy[name]))
                self.assertLess(len(json.dumps(minimal[name])), len(json.dumps(legacy[name])))

    def test_tabs_new_says_it_returns_the_snapshot(self):
        # #701: 3 of 7 attempts took the same snapshot again in their first script.
        self.assertEqual(self.probe(True)["described_schemas"]["browser_tabs"]["properties"]["url"]["description"],
                         "new: URL; returns its snapshot.")

    def test_screenshot_takes_a_tab_id_and_says_its_default(self):
        # #700: a screenshot after browser.new_tab() in a script showed the viewed tab.
        self.assertEqual(self.probe(True)["described_schemas"]["browser_take_screenshot"]["properties"]["tab_id"],
                         {"type": "integer", "description": "Default: current tab."})

    def test_code_first_lists_browser_tabs_with_the_handoff_request_only(self):
        # #698: a script lists, opens, reads and closes tabs; only the handoff request needs browser_tabs.
        result = self.probe(True)
        listed = result["schemas"]["browser_tabs"]
        self.assertEqual(listed["properties"]["action"]["enum"], ["request"])
        self.assertEqual(set(listed["properties"]), {"action", "tab_id", "reason", "confirm_token"})
        self.assertEqual(listed["required"], ["action", "tab_id"])
        # Every action still answers, and browser_recover's tool action describes them all.
        self.assertEqual(result["described_schemas"]["browser_tabs"]["properties"]["action"]["enum"],
                         ["list", "new", "close", "select", "request"])
        # The legacy surface lists it verbatim.
        legacy = self.probe(False)["schemas"]["browser_tabs"]
        self.assertEqual(legacy["properties"]["action"]["enum"], ["list", "new", "close", "select", "request"])

    def test_removed_settings_are_refused_at_startup(self):
        # #525: a configuration that still sets one expects a limit the server no longer applies.
        for name, value in (("KITSUNE_CAPS", "core"), ("KITSUNE_PUBLISH", "core"), ("KITSUNE_MODE", "read")):
            with self.subTest(name=name):
                env = {**os.environ, name: value}
                reply = subprocess.run([sys.executable, "-c", "import kitsune.server"], env=env,
                                       capture_output=True, text=True, timeout=30)
                self.assertNotEqual(reply.returncode, 0)
                self.assertIn(f"Remove {name} from the MCP server environment", reply.stderr)

    def test_python_guide_is_a_signature_sheet_with_return_types(self):
        # #691: one line per method group, with return types (#686: snapshot() is a str), and no
        # blank line, so clients that send only a description's first paragraph send all of it.
        raw = self.probe(True)["description"]
        self.assertNotIn("\n\n", raw)
        description = " ".join(raw.split())
        for signature in ("browser.tabs() -> list[dict] (id, url, title, owned)", 'browser.tab(t["id"]) -> Tab',
                          "browser.new_tab(url) -> Tab", "back(); close();",
                          # #698: scripts return the screenshot browser_take_screenshot returned.
                          "or an image: result = tab.screenshot(preview=True)",
                          "tab.snapshot(target=None, max_depth=None, text=False, compact=False) -> str",
                          'use compact=True for display (e12 button "Save"); omit compact to parse [ref=...]',
                          "text() -> str",
                          "forms() -> list[dict]", "info() -> dict", "find(query: a description) -> list[dict]",
                          "query(selector: CSS, fields=None, limit=None: 50) -> list[dict]", "fill(target, value) replaces",
                          "type(target, text) appends", "select_option(target, value, by_text=False)",
                          "press(key, target=None: use focus, repeat=1)", "scroll('down', 500, target=None)",
                          "click(target, expect=None)", "drag(source, destination)",
                          "wait_for(text= | text_gone= | target= | url=, timeout=10000)",
                          "raises TimedOut", "NOT a sandbox", "time/re/json are preloaded", "16 KB",
                          "filter in Python", "coverage", "help(tab.query)", "Max 100 calls", "KitsuneError",
                          # Kept after the local fixtures (#691): without them agents acted on tab after
                          # browser.new_tab, and clicked before handle_dialogs, each costing a call.
                          "tab never changes, so later scripts use browser.tab(tab_id)",
                          # #698: the instructions no longer say it, and without a current tab a
                          # script's tab is the one the user views.
                          "tab is the current, else the viewed tab",
                          "handle_dialogs(accept=True) before a confirm to accept (else dismissed)"):
            self.assertIn(signature, description)

    def test_signature_sheet_names_and_defaults_are_the_real_ones(self):
        # #691: a sheet name that is not the parameter's (find(description) for query) made a keyword
        # call a TypeError, and a literal that is not the default (scroll's 700) read as one.
        from kitsune.server import browser_run_python

        calls = re.findall(r"\b([a-z_]+)\(([^()]*)\)", " ".join(browser_run_python.__doc__.split()))
        self.assertGreater(len(calls), 20)
        for name, args in calls:
            # result = tab.screenshot(preview=True) is an example call, not the default (#698).
            if name != "help" and (name, args) != ("screenshot", "preview=True"):
                with self.subTest(f"{name}({args})"):
                    self.assert_sheet_call_is_real(name, args)

    def test_signature_sheet_says_which_actions_return_no_snapshot(self):
        # #774: the sheet gave every action r['snapshot']. A script that read it after a scroll,
        # fill_form or back got a KeyError, and after a double_click or drag it slept and read the page.
        from kitsune import script_worker
        from kitsune.server import browser_run_python

        sheet = " ".join(browser_run_python.__doc__.split())
        actions = sheet[sheet.index("Actions -> dict"):sheet.index("wait_for(")]
        self.assertEqual(actions.count(" No snapshot: "), 1, actions)
        listed, plain = (re.findall(r"\b(double_click|hover|[a-z_]+(?=\())", part)
                         for part in actions.split(" No snapshot: "))
        routes = {"click": "/api/click", "double_click": "/api/double-click", "hover": "/api/hover",
                  "drag": "/api/drag", "fill": "/api/fill", "type": "/api/type", "check": "/api/check",
                  "select_option": "/api/select-option", "press": "/api/keypress", "navigate": "/api/navigate",
                  "select_text": "/api/select-text",
                  "fill_form": "/api/form-fill", "scroll": "/api/scroll", "back": "/api/back",
                  "close": "/api/close-tab", "handle_dialogs": "/api/handle-dialog"}
        self.assertEqual(sorted(listed + plain), sorted(routes), "every action of the sheet is in one group")
        self.assertEqual({name for name in listed if routes[name] not in script_worker.SNAPSHOT_ACTION_ROUTES}, set())
        self.assertEqual({name for name in plain if routes[name] in script_worker.SNAPSHOT_ACTION_ROUTES}, set())
        self.assertEqual(set(plain), {"fill_form", "select_text", "scroll", "back", "close", "handle_dialogs"})

    def assert_sheet_call_is_real(self, name, args):
        """name(args) as the sheet writes it: a parameter name is the method's, a keyword's value and a
        positional literal for a parameter with a default are that default. A literal for a required
        parameter (tab.click('e15')) or an expression (t["id"]) is an example."""
        from kitsune.browser import Browser, Tab

        method = getattr(Tab, name, None) or getattr(Browser, name, None)
        self.assertIsNotNone(method, f"{name}(...) is no Tab or Browser method")
        parameters = inspect.signature(method).parameters
        positional = [p for p in list(parameters.values())[1:] if p.kind is p.POSITIONAL_OR_KEYWORD]
        # Commas outside {...}; wait_for(text= | url=) lists alternatives.
        parts = [part.strip() for arg in re.split(r",(?![^{]*})", args) for part in arg.split("|") if part.strip()]
        index = 0
        for part in parts:
            keyword, equals, value = part.partition("=")
            if equals and keyword.isidentifier():
                self.assertIn(keyword, parameters)
                value = value.split(":")[0].strip()  # press(key, target=None: use focus, repeat=1)
                if value:
                    self.assertEqual(ast.literal_eval(value), parameters[keyword].default, part)
                continue
            self.assertLess(index, len(positional), f"too many positional arguments: {args}")
            parameter = positional[index]
            index += 1
            named = part.split(":")[0].strip()  # find(query: a description)
            if named.isidentifier() and named not in ("True", "False", "None"):
                self.assertEqual(named, parameter.name)
                continue
            try:
                literal = ast.literal_eval(part)
            except (ValueError, SyntaxError):
                continue
            if parameter.default is not parameter.empty:
                self.assertEqual(literal, parameter.default, f"{part} reads as {parameter.name}'s default")

    def test_caveats_left_out_of_the_guide_are_in_help_or_the_error(self):
        # #691: what the description no longer says is where the mistake happens: a method's help
        # (docstring) or the error a script gets (tests/test_script_runner.py, tests/*.cjs).
        from kitsune.browser import Tab

        def doc(method):
            return " ".join(method.__doc__.split())

        self.assertIn("no text/regex arguments", doc(Tab.find))
        self.assertIn("no shadow/frame traversal, snapshot refs or Playwright forms", doc(Tab.query))
        self.assertIn("href and src are absolute URLs", doc(Tab.query))
        self.assertIn("several matches raise ambiguous_target unless first=True", doc(Tab.wait_for))
        self.assertIn("Python uses max_depth, not depth, and has no boxes/filename arguments", doc(Tab.snapshot))
        self.assertIn("insert at the caret", doc(Tab.type))
        self.assertIn("not the last target", doc(Tab.press))
        self.assertIn("relative one ('/deals/48')", doc(Tab.navigate))

    def test_python_guide_explains_tab_dicts_and_the_snapshot_example_works(self):
        result = self.probe(True)
        self.assertIn("list[dict]", result["description"])
        self.assertIn("id, url, title", result["description"])
        self.assertIn('browser.tab(t["id"])', result["description"])
        self.assertTrue(result["snapshots"]["ok"], result["snapshots"])
        self.assertEqual(result["snapshots"]["result"], ['- heading "Example"'])
        self.assertEqual(result["ok"]["result"], [{"id": 7}], "tabs() must keep returning JSON-compatible dicts")

    def test_python_guide_example_returns_what_the_action_changed_not_a_page_read(self):
        # #575: agents copied an example that ended in a whole-page read after every action.
        result = self.probe(True)
        self.assertEqual(result["example"], "tab.fill('e12', 'Ada'); r = tab.click('e15'); result = r['snapshot']")
        self.assertTrue(result["example_result"]["ok"], result["example_result"])
        self.assertEqual(result["example_result"]["result"], '- text "Saved Ada"')
        self.assertEqual(result["example_result"]["operations"],
                         {"status": "ok", "tab_id": 7, "routes": ["/api/fill", "/api/click"]})
        description = " ".join(result["description"].split())
        for guidance in ("r['snapshot'] holds what changed, with refs", "the new page after navigating",
                         "prints nothing and sets no result returns its last action's snapshot"):
            self.assertIn(guidance, description)

    def test_compact_trace_is_default_and_zero_opts_out(self):
        # #862: compact operations are on by default (unset/empty/1); KITSUNE_COMPACT_OPERATIONS=0 opts out.
        expected_compact = {'status': 'ok', 'tab_id': 7, 'routes': ['/api/fill', '/api/click']}
        for compact in (None, '', True):
            with self.subTest(compact=compact):
                result = self.probe(True, compact=compact)
                self.assertEqual(result['example_result']['operations'], expected_compact)
                self.assertIsInstance(result['failed']['operations'], list)
        opted_out = self.probe(True, compact=False)
        self.assertEqual(opted_out['example_result']['operations'], [
            {'route': '/api/fill', 'status': 'ok', 'tab_id': 7},
            {'route': '/api/click', 'status': 'ok', 'tab_id': 7}])
        self.assertIsInstance(opted_out['failed']['operations'], list)

    def test_compact_operations_env_parsing_and_startup_validation(self):
        from kitsune import server

        for value in (None, "", "   ", "1", " 1 "):
            with self.subTest(enabled=value):
                self.assertTrue(server._compact_operations(value))
        for value in ("0", " 0 "):
            with self.subTest(disabled=value):
                self.assertFalse(server._compact_operations(value))
        for value in ("true", "false", "yes", "2"):
            with self.subTest(invalid=value):
                with self.assertRaisesRegex(ValueError, "KITSUNE_COMPACT_OPERATIONS must be 0 or 1"):
                    server._compact_operations(value)
                env = {**os.environ, "KITSUNE_COMPACT_OPERATIONS": value}
                reply = subprocess.run([sys.executable, "-c", "import kitsune.server"], env=env,
                                       capture_output=True, text=True, timeout=30)
                self.assertNotEqual(reply.returncode, 0)
                self.assertIn("KITSUNE_COMPACT_OPERATIONS must be 0 or 1", reply.stderr)

    def test_compact_trace_preserves_special_entries_and_recovery(self):
        from kitsune.server import _compact_success_trace
        op = {'route': '/api/click', 'tab_id': 7, 'status': 'ok'}
        for extra in ({'tab_id': 8}, {'method': 'GET'}, {'status': 'failed'}, {'status': 'unknown'},
                      {'remapped': True}, {'dialog': {}}, {'future_field': 1}):
            payload = {'ok': True, 'operations': [op, {**op, **extra}]}
            self.assertIs(_compact_success_trace(payload), payload)
        for payload in ({'ok': False, 'operations': [op, op]}, {'ok': True, 'operations': [op]},
                        {'ok': True, 'operations': {'count': 20}}):
            self.assertIs(_compact_success_trace(payload), payload)
        payload = {'ok': True, 'operations': [op, op], 'previous_script': {'operations': [op, op]}}
        reply = _compact_success_trace(payload)
        self.assertEqual(reply['operations']['routes'], ['/api/click', '/api/click'])
        self.assertEqual(reply['previous_script']['operations'], [op, op])
        self.assertEqual(payload['operations'], [op, op])

    def test_mcp_reports_results_errors_and_never_checkpoints_the_whole_script(self):
        result = self.probe(True)
        self.assertEqual(result["statuses"], [False, True, True])
        self.assertEqual(result["ok"]["result"], [{"id": 7}])
        self.assertEqual(result["failed"]["code"], "script_operation_failed")
        self.assertNotIn("resume_token", result["failed"])
        self.assertTrue(result['over_limit'])
        self.assertIn('120', result['schema']['properties']['timeout']['description'])
        self.assertEqual(set(result["schema"]["properties"]), {"code", "timeout"})


if __name__ == "__main__":
    unittest.main()
