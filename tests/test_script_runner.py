"""Real local Python workers with a mocked host transport; no user's bridge is contacted."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap
import threading
import time
import unittest
from unittest.mock import patch

from kitsune import playwright_tools, script_runner, script_worker, tools


def _wait_until_expired(seconds):
    # Python 3.12 on Windows can wake from sleep before its coarser monotonic
    # clock reaches the deadline. The simulated bridge must time out after it.
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        time.sleep(remaining)


def _exited(pid):
    """Whether no process runs with pid. On Windows os.kill(pid, 0) would terminate it."""
    if os.name == "nt":
        import psutil

        return not psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False

ROOT = Path(__file__).resolve().parent.parent


def docs_block(heading):
    """The first python block after heading in docs/python-api.md, as a script would be given it."""
    section = ROOT.joinpath("docs/python-api.md").read_text(encoding="utf-8").split(heading, 1)[1]
    return textwrap.dedent(re.search(r"```python\n(.*?)```", section, re.S)[1])
# A successful action's reply as the bridge returns it (#575), with fields a script result leaves out.
DELTA = {"ok": True, "tag": "button", "text": "Save", "visibilityState": "hidden", "target_ref": "e6",
         "snapshot": '- button "Save" [ref=e6]\n- text "Saved Ada"\n- button "Undo save" [ref=e24]',
         "snapshot_delta": True}
ABSENT = object()


class Client:
    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}
        self.called = threading.Event()

    def request(self, method, route, **kwargs):
        self.calls.append((method, route, kwargs))
        self.called.set()
        reply = self.replies.get(route, {"ok": True})
        return reply() if callable(reply) else reply


class RefClient(Client):
    """Replies by the request's ref."""

    def request(self, method, route, **kwargs):
        self.calls.append((method, route, kwargs))
        return json.loads(json.dumps(self.replies[kwargs["json"]["ref"]]))


def _stale(ref, same=None, follow=False):
    """The extension's other_document error, with same_element and the script-only follow marker (#572)."""
    state = {"reason": "other_document", "ref": ref, "tabId": 7}
    if same:
        state["same_element"] = {"ref": same, "role": "link", "name": "Bookmarks", **({"follow": True} if follow else {})}
    return {"error": "stale ref, call browser_snapshot again", "code": "stale_ref", "retryable": True,
            "hint": "Take a new browser_snapshot.", "state": state}


class ScriptWorkerStartTests(unittest.TestCase):
    def test_worker_imports_no_bridge_client(self):
        # Every browser_run_python call starts a worker, whose Browser sends through the host: the
        # bridge client and httpx, most of a worker's start time, are not loaded for it.
        loaded = set(subprocess.check_output(
            [sys.executable, "-c", "import sys, kitsune.script_worker; print(' '.join(sys.modules))"],
            text=True).split())
        self.assertIn("kitsune.browser", loaded)
        self.assertEqual(loaded & {"kitsune.bridge_client", "kitsune.version", "httpx"}, set())

    @unittest.skipIf(os.name == "nt", "Windows kills the worker's tree without process groups")
    def test_killing_a_worker_that_already_exited_does_not_raise(self):
        # #756: a worker exits after its result; until it is reaped, macOS answers killpg with EPERM.
        worker = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        self.addCleanup(worker.wait)
        deadline = time.monotonic() + 10
        while os.waitid(os.P_PID, worker.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
            self.assertLess(time.monotonic(), deadline, "the worker did not exit")
            time.sleep(0.01)
        script_runner._kill_tree(worker.pid)  # exited, not reaped
        worker.wait()
        script_runner._kill_tree(worker.pid)  # reaped: no such group


class TabClient(Client):
    """Replies with the text of the tab the request names, after a short delay."""

    def request(self, method, route, **kwargs):
        self.calls.append((method, route, kwargs))
        time.sleep(0.005)
        return {"text": str(kwargs["json"]["tabId"])}


class ScriptRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_threads_each_read_their_own_reply(self):
        # #634: calls from a script's threads share one frame stream; each must get its own reply.
        code = ("import threading\nwrong = []\n"
                "def work(i):\n"
                "    for _ in range(5):\n"
                "        text = browser.tab(i).text()\n"
                "        if text != str(i): wrong.append((i, text))\n"
                "threads = [threading.Thread(target=work, args=(i,)) for i in range(1, 9)]\n"
                "[t.start() for t in threads]; [t.join() for t in threads]\n"
                "result = wrong")
        result = await script_runner.run_python(code, TabClient())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"], [])

    async def test_print_and_selected_structured_results(self):
        result = await script_runner.run_python("print('hello'); result = {'values': [n * 2 for n in range(3)]}", Client())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["output"], "hello\n")
        self.assertEqual(result["result"], {"values": [0, 2, 4]})
        self.assertEqual(result["operations"], [])

    async def test_browser_calls_use_the_supplied_client_and_do_not_echo_intermediate_results(self):
        client = Client({"/api/tabs": {"tabs": [{"id": 7}]}, "/api/page-text": {"text": "private intermediate"}})
        code = "for tab in browser.tabs():\n    text = browser.tab(tab['id']).text()\nresult = len(text)"
        result = await script_runner.run_python(code, client)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"], len("private intermediate"))
        self.assertNotIn("private intermediate", json.dumps(result))
        self.assertEqual([(method, route) for method, route, _ in client.calls],
                         [("GET", "/api/tabs"), ("POST", "/api/page-text")])
        self.assertEqual(client.calls[1][2]["json"], {"full": True, "tabId": 7})
        self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "ok"])

    async def test_selected_tab_uses_the_same_browser_without_an_extra_request(self):
        client = Client()
        result = await script_runner.run_python("result = [tab.id, tab.browser is browser]", client, tab_id=7)
        self.assertEqual(result["result"], [7, True])
        self.assertEqual(client.calls, [])
        self.assertIs((await script_runner.run_python("result = tab is None", client))["result"], True)

    async def test_variables_reset_between_calls(self):
        client = Client()
        self.assertTrue((await script_runner.run_python("secret = 42", client))["ok"])
        result = await script_runner.run_python("result = 'secret' in globals()", client)
        self.assertIs(result["result"], False)

    async def test_timed_actions_example_subtracts_the_first_call_and_never_sleeps_negative(self):
        example = docs_block('**Timing actions from start to start.')
        for elapsed, remaining in [(0.5, 2.5), (3.5, 0)]:
            with self.subTest(elapsed=elapsed):
                client = Client({'/api/click': DELTA})
                # Replace the example's clock, not the worker's real execution deadline.
                clock = (f'ticks = iter([100.0, 100.0 + {elapsed}])\n'
                         'class Clock:\n    monotonic = staticmethod(lambda: next(ticks))\n'
                         '    sleep = staticmethod(print)\ntime = Clock()\n')
                result = await script_runner.run_python(clock + example, client, tab_id=7)
                self.assertTrue(result['ok'], result)
                self.assertEqual(float(result['output']), remaining)
                self.assertEqual([kwargs['json']['selector'] for _, _, kwargs in client.calls], ['#start', '#stop'])

    async def test_time_re_and_json_are_preloaded_and_can_still_be_imported(self):
        # #574: scripts used time.sleep, re and json after earlier operations had been sent.
        client = Client()
        code = ("tab.fill('#city', 'Vancouver'); time.sleep(0.01)\n"
                "result = [re.sub(r'\\d+', '#', 'a1b22'), json.dumps({'a': 1}), json.loads('[1]')]")
        result = await script_runner.run_python(code, client, tab_id=7)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"], ["a#b#", '{"a": 1}', [1]])
        self.assertEqual([route for _, route, _ in client.calls], ["/api/fill"])
        code = "import time, re, json\nimport json as j\nresult = [j is json, time.monotonic() > 0, re.escape('.')]"
        result = await script_runner.run_python(code, client)
        self.assertEqual(result["result"], [True, True, "\\."])

    async def test_errors_and_non_json_results_are_reported(self):
        for code, expected in [("if", "SyntaxError"), ("1 / 0", "ZeroDivisionError"),
                               ("result = b'bytes'", "TypeError"), ("raise SystemExit(2)", "SystemExit")]:
            with self.subTest(code=code):
                result = await script_runner.run_python(code, Client())
                self.assertFalse(result["ok"])
                self.assertEqual(result["code"], "script_error")
                self.assertIn(expected, result["output"])
                self.assertFalse(result["retryable"])
                self.assertEqual(result["operations"], [])
                self.assertEqual(result["hint"], "No browser operation ran. Fix the script and run it again.")

    async def test_name_error_hint_says_variables_do_not_carry_over(self):
        # #668: a name from an earlier script got the hint that earlier operations may have taken effect.
        variables = ("Variables do not carry over between scripts. Get a tab again with browser.tab(id), "
                     "and define values again.")
        result = await script_runner.run_python("print(t3.id)", Client())
        self.assertEqual(result["code"], "script_error")
        self.assertIn("NameError: name 't3' is not defined", result["output"])
        self.assertEqual(result["operations"], [])
        self.assertEqual(result["hint"], variables)
        client = Client()
        result = await script_runner.run_python("tab.fill('#draft', 'keep')\nt2.close()", client, tab_id=7)
        self.assertEqual(result["code"], "script_error")
        self.assertEqual([entry["status"] for entry in result["operations"]], ["ok"])
        self.assertTrue(result["hint"].startswith(variables + " Earlier operations may have taken effect."))
        self.assertIn("do not replay the whole script", result["hint"])
        # A function's own local read before assignment is not a variable of an earlier script.
        result = await script_runner.run_python("def f():\n    x += 1\nf()", Client())
        self.assertIn("UnboundLocalError", result["output"])
        self.assertNotIn("carry over", result["hint"])

    async def test_a_script_error_after_reads_and_navigations_only_says_nothing_was_written(self):
        # #680: wap-140 waited for text and read the page, then used a name from an earlier script.
        variables = ("Variables do not carry over between scripts. Get a tab again with browser.tab(id), "
                     "and define values again.")
        nothing = "Nothing was written: every operation was a read or a navigation. Fix the script and run it again."
        client = Client({"/api/page-text": {"text": "3 results"}})
        code = "tab.wait_for(text='results'); print(len(tab.text())); print(u)"
        result = await script_runner.run_python(code, client, tab_id=7)
        self.assertIn("NameError: name 'u' is not defined", result["output"])
        self.assertEqual([entry["route"] for entry in result["operations"]], ["/api/wait-for-text", "/api/page-text"])
        self.assertEqual(result["hint"], f"{variables} {nothing}")
        # Any other script error after reads and a navigation has nothing to inspect either.
        code = "tab.navigate('https://example.com'); tab.snapshot(); 1 / 0"
        result = await script_runner.run_python(code, Client({"/api/snapshot": {"snapshot": ""}}), tab_id=7)
        self.assertIn("ZeroDivisionError", result["output"])
        self.assertEqual(result["hint"], nothing)
        # After a write, the page is still to be inspected.
        result = await script_runner.run_python("tab.click('#save'); 1 / 0", Client(), tab_id=7)
        self.assertIn("Earlier operations may have taken effect", result["hint"])
        self.assertNotIn("Nothing was written", result["hint"])

    async def test_a_stale_ref_says_which_refs_outlive_a_new_document_in_the_scripts_terms(self):
        # #691: the description no longer explains it; the extension's hint names browser_snapshot
        # and browser_tabs, which a script does not have.
        other = {"error": "stale ref, call browser_snapshot again", "code": "stale_ref", "retryable": True,
                 "hint": "The ref belongs to another document: the tab navigated or a different tab is targeted. "
                         "Take a new browser_snapshot of the intended tab (select it with browser_tabs, or pass tab_id).",
                 "state": {"reason": "other_document", "ref": "e3"}}
        removed = {**other, "hint": "The element was removed from the page; take a new browser_snapshot and use "
                                    "its refs.", "state": {"reason": "element_removed", "ref": "e3"}}
        result = await script_runner.run_python("tab.click('e3')", Client({"/api/click": other}), tab_id=7)
        hint = result["failed_operation"]["hint"]
        self.assertEqual(hint, script_runner.OTHER_DOCUMENT_REF_HINT)
        for guidance in ("Refs die when an action loads a new document", "a link's ref is followed",
                         "a field's to the same field back at the same URL", "Use a selector",
                         "r['snapshot']", "tab.snapshot()"):
            self.assertIn(guidance, hint)
        self.assertNotIn("browser_", hint)
        result = await script_runner.run_python("tab.click('e3')", Client({"/api/click": removed}), tab_id=7)
        self.assertEqual(result["failed_operation"]["hint"],
                         "The element was removed from the page; take a new tab.snapshot() and use its refs.")
        # A read delivers it to the script as its exception, with the same hint.
        code = ("try:\n    tab.snapshot('e3')\nexcept KitsuneError as error:\n"
                "    result = error.hint")
        result = await script_runner.run_python(code, Client({"/api/snapshot": other}), tab_id=7)
        self.assertEqual(result["result"], script_runner.OTHER_DOCUMENT_REF_HINT)

    async def test_a_stale_ref_error_names_the_scripts_snapshot_like_its_hint(self):
        # #783: the hint said tab.snapshot() while the error beside it said to call browser_snapshot.
        direct = "stale ref, call browser_snapshot again"
        root = Path(__file__).parent.parent.joinpath("extension")
        for source in ("content/content.js", "background/background.js"):
            self.assertIn(f"'{direct}'", root.joinpath(source).read_text(encoding="utf-8"),
                          "the extension's stale_ref error is the text the script host rewrites")
        same = {"ref": "e9", "role": "button", "name": "Save"}
        for reason, state in (("other_document", {"same_element": same}), ("element_removed", {}),
                              ("not_in_snapshot", {})):
            with self.subTest(reason=reason):
                stale = {"error": direct, "code": "stale_ref", "retryable": True,
                         "hint": "Take a new browser_snapshot.", "state": {"reason": reason, "ref": "e3", **state}}
                result = await script_runner.run_python("tab.click('e3')", Client({"/api/click": stale}), tab_id=7)
                failure = result["failed_operation"]
                self.assertEqual(failure["error"], "stale ref, call tab.snapshot() again")
                self.assertNotIn("browser_", failure["error"] + failure["hint"])
                # The rest of the error is the extension's: its code, retry safety and replacement candidate.
                self.assertEqual({key: failure[key] for key in ("code", "retryable", "state")},
                                 {key: stale[key] for key in ("code", "retryable", "state")})
                # A read delivers the same text to the script as its exception.
                code = "try:\n    tab.snapshot('e3')\nexcept KitsuneError as error:\n    result = str(error)"
                result = await script_runner.run_python(code, Client({"/api/snapshot": stale}), tab_id=7)
                self.assertTrue(result["result"].startswith("stale ref, call tab.snapshot() again [stale_ref]"), result)
                self.assertNotIn("browser_", result["result"])
        # Another failure's text is not a stale ref's: it stays as the extension worded it.
        other = {"error": "No browser_snapshot yet", "code": "not_found", "retryable": False}
        result = await script_runner.run_python("tab.click('#x')", Client({"/api/click": other}), tab_id=7)
        self.assertEqual(result["failed_operation"]["error"], "No browser_snapshot yet")

    async def test_a_direct_navigate_left_rendering_warns_at_the_scripts_first_read_of_its_tab(self):
        # #682: the rendering state of a direct browser_tabs new or browser_navigate reaches the script.
        loading = {"text": "Loading...", "rendering": True, "placeholder": "Loading..."}
        client = Client({"/api/page-text": loading})
        result = await script_runner.run_python("tab.text(); tab.text()", client, tab_id=7, rendering_tabs=[7])
        self.assertEqual(result["output"].count("UserWarning: The page still shows 'Loading...'"), 1, result)
        self.assertEqual([call[2]["json"].get("renderingCheck") for call in client.calls], [True, None])
        client = Client({"/api/page-text": loading})
        result = await script_runner.run_python("tab.wait_for(text_gone='Loading...'); tab.text()", client,
                                                tab_id=7, rendering_tabs=[7])
        self.assertEqual(result["output"], "", result)
        result = await script_runner.run_python("tab.text()", Client({"/api/page-text": loading}), tab_id=7)
        self.assertEqual(result["output"], "", "no direct call left it rendering")
        # The tabs are handed over when a script starts, not to one refused before it ran.
        tabs = {7}
        refused = await script_runner.run_python(" ", Client(), tab_id=7, rendering_tabs=tabs)
        self.assertEqual((refused["code"], tabs), ("invalid_argument", {7}))
        await script_runner.run_python("pass", Client(), tab_id=7, rendering_tabs=tabs)
        self.assertEqual(tabs, set())

    async def test_direct_tool_keywords_explain_the_python_contract_without_replaying_writes(self):
        cases = [("tab.find(regex='.')", "Tab.find", "description", "query"),
                 ("tab.find(text='원')", "Tab.find", "description", "query"),
                 ("tab.snapshot(boxes=True)", "Tab.snapshot", "tab.bounds(target)", "max_depth"),
                 ("tab.snapshot(depth=2)", "Tab.snapshot", "max_depth", "text")]
        for call, method, guidance, parameter in cases:
            with self.subTest(call=call):
                client = Client()
                code = f"tab.fill('#draft', 'keep')\n{call}\ntab.fill('#draft', 'must not run')"
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_error")
                self.assertFalse(result["retryable"])
                self.assertIn("TypeError", result["output"])
                self.assertIn(f"Python API: {method}(", result["output"])
                self.assertIn(guidance, result["output"])
                self.assertIn(parameter, result["output"])
                self.assertEqual([route for _, route, _ in client.calls], ["/api/fill"])
                self.assertEqual([entry["status"] for entry in result["operations"]], ["ok"])
                self.assertIn("do not replay", result["hint"])

    async def test_script_geometry_help_keeps_full_docs_available(self):
        client = Client()
        for method, guide, detail in [('drag', 'from_offset=(100, 100)', 'Synthetic drags'),
                                      ('query', '[x, y, width, height]', 'shadow/frame'),
                                      ('screenshot', 'preview=True', 'unchanged')]:
            short = await script_runner.run_python(f'help(tab.{method})', client, tab_id=7)
            full = await script_runner.run_python(f'help(tab.{method}, full=True)', client, tab_id=7)
            self.assertIn(f'help(tab.{method}, full=True)', short['output'])
            self.assertIn(guide, short['output'])
            self.assertIn(detail, full['output'])
            self.assertLess(len(short['output']), len(full['output']))
        self.assertEqual(client.calls, [])

    async def test_canvas_help_and_unsupported_click_position_stay_local(self):
        client = Client()
        result = await script_runner.run_python(
            "help(tab.drag); tab.click('#board', button='right', position={'x': 10, 'y': 20})", client, tab_id=7)
        self.assertEqual(result["code"], "script_error")
        self.assertIn("tab.drag('#board', '#board', from_offset=(100, 100), to_offset=(300, 300))", result["output"])
        self.assertIn("does not support position=", result["output"])
        self.assertIn("center", result["output"])
        self.assertEqual(client.calls, [])

    async def test_method_help_is_local_and_unrelated_type_errors_are_not_rewritten(self):
        client = Client()
        result = await script_runner.run_python("help(tab.find); help(tab.snapshot)", client, tab_id=7)
        self.assertTrue(result["ok"], result)
        self.assertIn("description", result["output"])
        self.assertIn("CSS fast path", result["output"])
        self.assertIn("tab.bounds(target)", result["output"])
        self.assertEqual(client.calls, [])
        result = await script_runner.run_python("len(value='wrong')", client)
        self.assertEqual(result["code"], "script_error")
        self.assertIn("TypeError", result["output"])
        self.assertNotIn("Python API:", result["output"])

    async def test_any_tab_or_browser_call_that_does_not_bind_prints_the_real_signature(self):
        # #574: #524's help covered Tab.find and Tab.snapshot only. The first two calls are the run's.
        cases = [("tab.select_option('e1', label='x')", "Tab.select_option(self, target: str, value: str, *, by_text: bool"),
                 ("tab.wait_for('e1')", "Tab.wait_for(self, *, target: str | None"),
                 ("tab.check()", "Tab.check(self, target: str, checked: bool = True"),
                 ("tab.fill('e1', 'a', value='b')", "Tab.fill(self, target: str, value: str"),
                 ("tab.uncheck('e1', label='x')", "Tab.check(self, target: str"),
                 ("tab.back(1)", "Tab.back(self, *, expect"),
                 ("browser.new_tab(link='https://example.com')", "Browser.new_tab(self, url: str = 'about:blank'"),
                 ("browser.tab()", "Browser.tab(self, tab_id: int)")]
        for call, signature in cases:
            with self.subTest(call=call):
                client = Client()
                code = f"tab.fill('#draft', 'keep')\n{call}\ntab.fill('#draft', 'must not run')"
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_error")
                self.assertIn("TypeError: " + signature.split("(")[0] + "() ", result["output"])
                self.assertIn("Python API: " + signature, result["output"])
                self.assertEqual([route for _, route, _ in client.calls], ["/api/fill"])
        output = (await script_runner.run_python("tab.back(1)", Client(), tab_id=7))["output"]
        self.assertTrue(output.endswith("-> dict"), "a method without a docstring prints no 'None'")

    async def test_type_errors_raised_inside_a_method_or_outside_the_api_get_no_signature(self):
        for code in ("tab.click(5)",  # the target is matched as a string inside the call
                     "tab.wait_for(text='x', timeout='5')",
                     "tab._request()",  # not public
                     # The words of a call that did not bind, raised while the method runs.
                     "def refuse(*args, **kwargs):\n"
                     "    raise TypeError(\"Tab.text() got an unexpected keyword argument 'x'\")\n"
                     "browser.client.request = refuse\ntab.text()"):
            with self.subTest(code=code):
                client = Client()
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_error")
                self.assertIn("TypeError", result["output"])
                self.assertNotIn("Python API:", result["output"])
                self.assertEqual(client.calls, [])

    async def test_failed_operation_stops_even_a_catching_script_and_removes_tokens(self):
        failure = {"code": "needs_user", "error": "Approval required", "retryable": False,
                   "state": {"reason": "approval", "confirmToken": "secret-token"}}
        client = Client({"/api/click": failure})
        code = ("browser.tab(7).fill('#name', 'draft')\n"
                "try:\n    browser.tab(7).click('#send')\n"
                "except Exception:\n    browser.tab(7).fill('#other', 'must not run')\n")
        result = await script_runner.run_python(code, client)
        self.assertEqual(result["code"], "script_operation_failed")
        self.assertEqual([route for _, route, _ in client.calls], ["/api/fill", "/api/click"])
        self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
        self.assertEqual(result["failed_operation"]["code"], "needs_user")
        self.assertNotIn("secret-token", json.dumps(result))
        self.assertNotIn("resume_token", result)

    async def test_caught_read_and_wait_failures_raise_the_documented_exceptions_and_continue(self):
        # #568: a read or wait changed nothing, so the script gets its exception as outside scripts.
        unmet = {"ok": False, "error": "Timed out after 2000ms waiting for visible text", "elapsed": 2000}
        stale = {"error": "Ref e99 is no longer valid", "code": "stale_ref", "retryable": False}
        client = Client({"/api/wait-for-text": unmet, "/api/snapshot": stale})
        code = ("seen = []\n"
                "try:\n    tab.wait_for(text='Saved', timeout=2000)\n"
                "except TimedOut as error:\n    seen.append([type(error).__name__, error.result['elapsed']])\n"
                "try:\n    tab.wait_for(text='Saved', timeout=2000)\n"
                "except TimeoutError:\n    seen.append('builtin')\n"
                "try:\n    tab.snapshot(target='e99')\n"
                "except KitsuneError as error:\n    seen.append(error.code)\n"
                "tab.fill('#name', 'after the caught failures')\nresult = seen")
        result = await script_runner.run_python(code, client, tab_id=7)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"], [["TimedOut", 2000], "builtin", "stale_ref"])
        self.assertEqual([route for _, route, _ in client.calls],
                         ["/api/wait-for-text", "/api/wait-for-text", "/api/snapshot", "/api/fill"])
        self.assertEqual([entry["status"] for entry in result["operations"]], ["failed", "failed", "failed", "ok"])
        self.assertNotIn("failed_operation", result)

    async def test_wait_for_help_in_a_script_says_which_unmet_waits_it_can_catch(self):
        result = await script_runner.run_python("help(tab.wait_for)", Client(), tab_id=7)
        self.assertTrue(result["ok"], result)
        shown = " ".join(result["output"].split())
        self.assertIn("else raise TimedOut", shown)
        self.assertIn("text, text_gone: a case-sensitive literal substring", shown)
        self.assertIn("catch TimedOut (or TimeoutError) to go on after an unmet wait", shown)
        self.assertIn("A js wait is the exception", shown)
        # #776: where an agent reads how to click, it reads what to do about a target that may be missing.
        result = await script_runner.run_python("help(tab.click)", Client(), tab_id=7)
        shown = " ".join(result["output"].split())
        self.assertIn("a failed click, like any failed action, stops the script even if it catches", shown)
        self.assertIn("try: tab.wait_for(target=..., timeout=500), then except KitsuneError:", shown)
        # #781: and that the click has waited for the page, so what it changed needs no sleep.
        self.assertIn("The click returns once the page has reacted", shown)
        self.assertIn("no sleep is needed to read that.", shown)
        self.assertIn("A click that loads another page also waits for it, up to 10 s", shown)
        self.assertIn("For what comes later, wait for it: tab.wait_for(text=", shown)

    async def test_every_read_route_delivers_its_failure_and_no_other_route_does(self):
        failure = {"error": "The tab is loading", "code": "navigating", "retryable": True}
        code = ("try:\n    browser.request({route!r}, {{'tabId': 7}})\n"
                "except KitsuneError as error:\n    result = error.code\n")
        self.assertEqual(script_runner.READ_ROUTES, {
            "/api/find", "/api/forms", "/api/page-info", "/api/page-text", "/api/query", "/api/snapshot",
            "/api/wait-for-element", "/api/wait-for-network-idle", "/api/wait-for-text", "/api/wait-for-title",
            "/api/wait-for-url"})
        for route in sorted(script_runner.READ_ROUTES):
            with self.subTest(route=route):
                result = await script_runner.run_python(code.format(route=route), Client({route: failure}))
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["result"], "navigating")
        # Agent JavaScript, a navigation, a view change, a read that scrolls, and spellings the
        # bridge also accepts for a read: none is delivered.
        for route in ("/api/wait-for-result", "/api/js", "/api/navigate", "/api/scroll", "/api/hover",
                      "/api/element-screenshot", "/api/storage", "/api/batch", "/api/pageText",
                      "/api/snapshot?tab=7"):
            with self.subTest(route=route):
                client = Client({route: failure})
                result = await script_runner.run_python(code.format(route=route), client)
                self.assertEqual(result["code"], "script_operation_failed", result)
                self.assertEqual(result["failed_operation"], failure)
                self.assertEqual(len(client.calls), 1)

    async def test_read_routes_are_not_bridge_writes_or_held_actions(self):
        from kitsune import bridge
        actions = {"/api/find": "find", "/api/forms": "getFormFields", "/api/page-info": "getPageInfo",
                   "/api/page-text": "getPageText", "/api/query": "query", "/api/snapshot": "getSnapshot",
                   "/api/wait-for-element": "waitForElement", "/api/wait-for-network-idle": "waitForNetworkIdle",
                   "/api/wait-for-text": "waitForText", "/api/wait-for-title": "waitForTitle",
                   "/api/wait-for-url": "waitForUrl"}
        self.assertEqual(set(actions), script_runner.READ_ROUTES)
        guarded = (bridge.WRITE_ACTIONS | bridge._REPEAT_UNSAFE_ACTIONS | bridge._ASK_JS_ACTIONS
                   | bridge._ASK_COOKIE_ACTIONS | set(bridge._ASK_DATA_ACTIONS) | bridge._ASK_NAVIGATION_ACTIONS
                   | bridge._ASK_TAB_ACTIONS)
        self.assertEqual(set(actions.values()) & guarded, set())

    async def test_a_find_that_loads_more_scrolls_the_page_and_stops_like_a_write(self):
        failure = {"error": "The tab is loading", "code": "navigating", "retryable": True}
        for key in ("loadMore", "load_more"):
            with self.subTest(key=key):
                client = Client({"/api/find": failure})
                code = (f"try:\n    browser.request('/api/find', {{'tabId': 7, 'query': 'row', {key!r}: True}})\n"
                        "except Exception:\n    browser.tab(7).fill('#other', 'must not run')\n")
                result = await script_runner.run_python(code, client)
                self.assertEqual(result["code"], "script_operation_failed", result)
                self.assertEqual([route for _, route, _ in client.calls], ["/api/find"])

    async def test_uncaught_read_failure_ends_the_script_as_a_failed_operation(self):
        unmet = {"ok": False, "found": False, "selector": "#row", "elapsed": 2000,
                 "error": 'Timed out after 2000ms waiting for "#row"', "confirmToken": "secret-token"}
        client = Client({"/api/wait-for-element": unmet})
        code = ("tab.fill('#name', 'draft')\nprint('filled')\n"
                "tab.wait_for(target='#row', timeout=2000)\n"
                "tab.fill('#other', 'must not run')\n")
        result = await script_runner.run_python(code, client, tab_id=7)
        self.assertEqual(result["code"], "script_operation_failed", result)
        self.assertEqual(result["error"], "A browser operation failed; the script was stopped")
        self.assertEqual(result["failed_operation"], {key: value for key, value in unmet.items() if key != "confirmToken"})
        self.assertEqual([route for _, route, _ in client.calls], ["/api/fill", "/api/wait-for-element"])
        self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
        self.assertEqual(result["output"], "filled\n")
        self.assertFalse(result["retryable"])
        self.assertNotIn("secret-token", json.dumps(result))
        # An oversized reply is cut as for a write.
        client = Client({"/api/snapshot": {"error": "failed", "code": "not_found", "snapshot": "x" * 20000}})
        result = await script_runner.run_python("tab.snapshot(target='#gone')", client, tab_id=7)
        self.assertEqual(result["failed_operation"], {"error": "failed", "code": "not_found", "truncated": True})

    async def test_a_caught_failure_raised_again_later_is_an_ordinary_script_error(self):
        unmet = {"ok": False, "error": "Timed out after 100ms waiting for visible text"}
        client = Client({"/api/wait-for-text": unmet, "/api/page-text": {"text": "later read"}})
        code = ("try:\n    tab.wait_for(text='Saved', timeout=100)\n"
                "except TimedOut as error:\n    kept = error\n"
                "tab.text()\nraise kept\n")
        result = await script_runner.run_python(code, client, tab_id=7)
        self.assertEqual(result["code"], "script_error", result)
        self.assertNotIn("failed_operation", result)
        self.assertIn("TimedOut", result["output"])
        self.assertEqual([entry["status"] for entry in result["operations"]], ["failed", "ok"])

    async def test_caught_failed_write_still_stops_the_script_with_earlier_operations_and_output(self):
        cases = [("tab.click('#send')", "/api/click", {"error": "No element matches", "code": "not_found"}),
                 ("tab.navigate('https://example.test/next')", "/api/navigate",
                  {"ok": False, "timedOut": True, "url": "https://example.test/next"}),
                 ("tab.wait_for(js='window.ready', timeout=100)", "/api/wait-for-result",
                  {"ok": False, "error": "Timed out after 100ms"})]
        for call, route, failure in cases:
            with self.subTest(call=call):
                client = Client({route: failure})
                code = ("tab.fill('#name', 'draft')\nprint('collected so far')\n"
                        f"try:\n    {call}\n"
                        "except BaseException:\n    tab.fill('#other', 'must not run')\n"
                        "result = 'must not be returned'\n")
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_operation_failed", result)
                self.assertEqual(result["failed_operation"], failure)
                self.assertEqual([called for _, called, _ in client.calls], ["/api/fill", route])
                self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
                self.assertEqual(result["output"], "collected so far\n")
                self.assertNotIn("result", result)

    async def test_an_action_whose_target_is_missing_or_ambiguous_stops_with_the_preflight_hint(self):
        # #776, #841: the stop is kept; missing targets get the wait recipe, while ambiguous actions
        # get the uniqueness hint rather than a missing-target wait recipe.
        missing = {"error": "Element not found", "code": "not_found", "retryable": True}
        several = {"error": "2 elements match the selector; nothing was dispatched", "code": "ambiguous_target",
                   "retryable": False, "state": {"matches": 2}}
        code = ("rows = ['Row 1']\n"
                "try:\n    tab.click('role=link[name=\"Next\"]')\n"
                "except Exception:\n    tab.fill('#other', 'must not run')\n"
                "print(rows)\n")
        for failure, expected_hint in ((missing, script_runner.TARGET_MISS_HINT),
                                       (several, script_runner.AMBIGUOUS_TARGET_HINT)):
            with self.subTest(code=failure["code"]):
                client = Client({"/api/click": failure})
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_operation_failed", result)
                self.assertEqual(result["failed_operation"]["code"], failure["code"])
                self.assertEqual([route for _, route, _ in client.calls], ["/api/click"])
                self.assertEqual(result["output"], "")
                self.assertEqual(result["hint"], expected_hint)
        self.assertIn("try/except", script_runner.TARGET_MISS_HINT)
        self.assertIn("tab.wait_for(target=..., timeout=500)", script_runner.TARGET_MISS_HINT)
        self.assertIn("except KitsuneError", script_runner.TARGET_MISS_HINT)
        self.assertIn("For a text= or role= target it also raises when several match", script_runner.TARGET_MISS_HINT)
        self.assertIn("do not replay the whole script", script_runner.TARGET_MISS_HINT)
        # Other failed actions keep the conservative hint; uncaught read-only misses get READ_FAILURE_HINT (#839).
        usual = ("Earlier operations may have taken effect. Inspect the page; do not replay the whole script. "
                 "Run the remaining work in a new script.")
        for call, route, failure in (
                ("tab.click('e4')", "/api/click", {"error": "stale ref", "code": "stale_ref"}),
                ("tab.click('#send')", "/api/click", {"error": "Not actionable", "code": "not_actionable"})):
            with self.subTest(call=call):
                result = await script_runner.run_python(call, Client({route: failure}), tab_id=7)
                self.assertEqual(result["failed_operation"]["code"], failure["code"], result)
                self.assertEqual(result["hint"], usual)
        for call, route, failure in (
                ("tab.snapshot(target='#gone')", "/api/snapshot", missing),
                ("tab.wait_for(target='role=link[name=\"Next\"]', timeout=500)", "/api/wait-for-element", several)):
            with self.subTest(call=call):
                result = await script_runner.run_python(call, Client({route: failure}), tab_id=7)
                self.assertEqual(result["failed_operation"]["code"], failure["code"], result)
                self.assertEqual(result["hint"], script_runner.READ_FAILURE_HINT)
        # The user's Pause keeps its own hint.
        paused = {"error": "Paused", "code": "paused_by_user", "retryable": False}
        result = await script_runner.run_python("tab.click('#send')", Client({"/api/click": paused}), tab_id=7)
        self.assertEqual(result["hint"], script_runner.PAUSED_HINT)

    async def test_read_only_snapshot_miss_avoids_prior_side_effect_warning_and_keeps_conservative_guards(self):
        # #839: a single read-only snapshot miss must not falsely warn about earlier operations.
        inner_hint = ('No <missing-tag> element is on the page, but 1 element has role="missing-tag" '
                      '(snapshots list roles, not tags): use [role=missing-tag] in CSS, or role=missing-tag.')
        missing = {"error": "Element not found", "code": "not_found", "retryable": True, "hint": inner_hint}
        client = Client({"/api/snapshot": missing})
        result = await script_runner.run_python('print(tab.snapshot(target="missing-tag"))', client, tab_id=7)
        self.assertEqual(result["code"], "script_operation_failed", result)
        self.assertEqual(result["failed_operation"]["code"], "not_found")
        self.assertEqual(result["failed_operation"]["hint"], inner_hint)
        self.assertEqual(result["operations"], [{"route": "/api/snapshot", "status": "failed", "tab_id": 7}])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(result["hint"], script_runner.READ_FAILURE_HINT)
        self.assertIn("Nothing was written", result["hint"])
        self.assertNotIn("Earlier operations may have taken effect", result["hint"])
        self.assertNotIn("do not replay", result["hint"])

        # Same failure after a write, batch, or unknown dispatch keeps the conservative warning.
        usual = ("Earlier operations may have taken effect. Inspect the page; do not replay the whole script. "
                 "Run the remaining work in a new script.")
        conservative_cases = [
            ("write", "tab.click('#save')\nprint(tab.snapshot(target='missing-tag'))", {"/api/snapshot": missing}),
            ("batch", "browser.request('/api/batch', {'commands': [{'action': 'getPageText', 'tabId': 7}]})\n"
                      "print(tab.snapshot(target='missing-tag'))", {"/api/snapshot": missing}),
            ("unknown_post", "browser.request('/api/custom-op', {'tabId': 7})\n"
                             "print(tab.snapshot(target='missing-tag'))", {"/api/snapshot": missing}),
            ("unknown_get", "browser.request('/api/custom-get')\n"
                            "print(tab.snapshot(target='missing-tag'))", {"/api/snapshot": missing}),
            ("unknown_timeout_read", "try:\n    tab.wait_for(text='x', timeout=100)\nexcept KitsuneError:\n    pass\n"
                                     "print(tab.snapshot(target='missing-tag'))",
             {"/api/wait-for-text": {"error": "Command timed out after 15s", "code": "timeout", "retryable": False},
              "/api/snapshot": missing}),
            ("single_unknown_timeout", "print(tab.snapshot(target='missing-tag'))",
             {"/api/snapshot": {"error": "Command timed out after 15s", "code": "timeout", "retryable": False,
                                "hint": "No reply arrived in time, so the command's effect is unknown."}}),
        ]
        for label, code, replies in conservative_cases:
            with self.subTest(case=label):
                client = Client(replies)
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_operation_failed", result)
                self.assertEqual(result["hint"], usual)
                self.assertIn("Earlier operations may have taken effect", result["hint"])
                self.assertIn("do not replay the whole script", result["hint"])

        # Approval holds and user pause on /api/snapshot are never relaxed and remain uncatchable.
        held = {"error": "Approval required", "code": "needs_user", "retryable": False,
                "state": {"reason": "approval", "detail": "tool_approval", "tool": "browser_snapshot"}}
        paused = {"error": "Paused", "code": "paused_by_user", "retryable": False}
        for failure, expected_sub in ((held, "browser_recover"), (paused, script_runner.PAUSED_HINT)):
            with self.subTest(stop=failure["code"]):
                client = Client({"/api/snapshot": failure})
                code = "try:\n    tab.snapshot(target='missing-tag')\nexcept BaseException:\n    print('must not run')"
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_operation_failed", result)
                self.assertEqual(result["output"], "")
                self.assertIn(expected_sub, result["hint"])
                self.assertNotIn("Nothing was written", result["hint"])

    async def test_ambiguous_actions_get_uniqueness_hint_while_missing_targets_keep_wait_recipe(self):
        # #841: CSS duplicates, text/role duplicates, absent optional target, and ambiguous type after a prior write.
        css_dup = {
            "error": "2 elements match the selector; nothing was dispatched",
            "code": "ambiguous_target",
            "retryable": False,
            "hint": "Act on one element: pass its ref from state.candidates or a new browser_snapshot, or a more "
                    "specific selector. first: true acts on the first match.",
            "state": {"selector": "nav button", "matches": 2, "candidates": [
                {"ref": "e1", "role": "button", "name": "One"},
                {"ref": "e2", "role": "button", "name": "Two"}]},
        }
        role_dup = {**css_dup, "state": {"selector": 'role=button[name="Save"]', "matches": 2, "candidates": [
            {"ref": "e4", "role": "button", "name": "Save"},
            {"ref": "e5", "role": "button", "name": "Save"}]}}
        missing = {"error": "Element not found", "code": "not_found", "retryable": True,
                   "hint": "No element matches; take a new browser_snapshot, or browser_wait_for the element if the "
                           "page is still updating."}

        for label, selector, failure in (
                ("css_duplicates", "nav button", css_dup),
                ("role_duplicates", 'role=button[name="Save"]', role_dup),
                ("text_duplicates", "text=Save", role_dup)):
            with self.subTest(case=label):
                client = Client({"/api/click": failure})
                code = f"try:\n    tab.click({selector!r})\nexcept Exception:\n    tab.click('#never')"
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_operation_failed", result)
                self.assertEqual(result["failed_operation"]["code"], "ambiguous_target")
                self.assertEqual(result["failed_operation"]["state"]["candidates"], failure["state"]["candidates"])
                self.assertEqual([route for _, route, _ in client.calls], ["/api/click"])
                self.assertEqual(result["hint"], script_runner.AMBIGUOUS_TARGET_HINT)
                self.assertIn("try/except cannot catch this failure", result["hint"])
                self.assertIn("candidate ref", result["hint"])
                self.assertIn("narrower selector", result["hint"])
                self.assertIn("checks existence, not uniqueness", result["hint"])
                self.assertIn("Earlier operations may have taken effect", result["hint"])
                self.assertIn("do not replay the whole script", result["hint"])
                self.assertNotIn("first=True", result["hint"])
                self.assertNotIn("timeout=500", result["hint"])

        # Genuinely absent optional target keeps TARGET_MISS_HINT (wait recipe).
        client = Client({"/api/click": missing})
        result = await script_runner.run_python("try:\n    tab.click('.next-page')\nexcept Exception:\n    pass",
                                                client, tab_id=7)
        self.assertEqual(result["code"], "script_operation_failed", result)
        self.assertEqual(result["failed_operation"]["code"], "not_found")
        self.assertEqual(result["hint"], script_runner.TARGET_MISS_HINT)
        self.assertEqual(len(client.calls), 1)

        # Ambiguous type after a prior write (drag or click) keeps prior-operations warning and never retries.
        for prior, prior_route in (("tab.drag('#a', '#b')", "/api/drag"), ("tab.click('#open')", "/api/click")):
            with self.subTest(prior=prior_route):
                client = Client({"/api/type": css_dup})
                code = (f"{prior}\n"
                        "try:\n    tab.type('form input', 'hello')\n"
                        "except Exception:\n    tab.click('#never')")
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result["code"], "script_operation_failed", result)
                self.assertEqual(result["failed_operation"]["code"], "ambiguous_target")
                self.assertEqual([route for _, route, _ in client.calls], [prior_route, "/api/type"])
                self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
                self.assertEqual(result["hint"], script_runner.AMBIGUOUS_TARGET_HINT)
                self.assertIn("Earlier operations may have taken effect", result["hint"])
                self.assertIn("do not replay the whole script", result["hint"])

    async def test_a_script_checks_a_target_that_may_be_missing_with_a_wait_it_can_catch(self):
        # #776: the pattern the hint names. A last page has no Next link: the loop ends, the rows
        # it collected are returned, and no click is sent for the missing link.
        pages = iter([{"ok": True, "found": True}, {"ok": True, "found": True},
                      {"ok": False, "found": False, "error": "Timed out after 500ms waiting for the element"}])
        client = Client({"/api/wait-for-element": lambda: next(pages), "/api/page-text": {"text": "Row"}})
        code = ("rows = []\n"
                "while True:\n"
                "    rows.append(tab.text())\n"
                "    try:\n        tab.wait_for(target='role=link[name=\"Next\"]', timeout=500)\n"
                "    except KitsuneError:\n        break\n"
                "    tab.click('role=link[name=\"Next\"]')\n"
                "result = rows\n")
        result = await script_runner.run_python(code, client, tab_id=7)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["result"], ["Row", "Row", "Row"])
        self.assertEqual([route for _, route, _ in client.calls].count("/api/click"), 2)
        self.assertEqual(result["operations"][-1], {"route": "/api/wait-for-element", "status": "failed", "tab_id": 7})
        # Several matches: the same wait raises ambiguous_target with the candidates, and the script picks one.
        several = {"error": "2 elements match the selector; nothing was dispatched", "code": "ambiguous_target",
                   "retryable": False, "state": {"matches": 2, "candidates": [
                       {"ref": "e2", "role": "link", "name": "Next"}, {"ref": "e3", "role": "link", "name": "Next"}]}}
        client = Client({"/api/wait-for-element": several})
        code = ("try:\n    tab.wait_for(target='role=link[name=\"Next\"]', timeout=500)\n"
                "except KitsuneError as error:\n"
                "    result = [error.code, tab.click(error.result['state']['candidates'][0]['ref'])['ok']]\n")
        result = await script_runner.run_python(code, client, tab_id=7)
        self.assertEqual(result.get("result"), ["ambiguous_target", True], result)
        self.assertEqual(client.calls[-1][2]["json"]["ref"], "e2")

    async def test_user_and_policy_outcomes_on_a_read_route_stop_even_a_catching_script(self):
        approval = {"reason": "approval", "detail": "tool_approval", "tool": "browser_snapshot"}
        failures = [
            {"error": "browser_snapshot needs the user's approval", "code": "needs_user", "retryable": False,
             "state": approval},
            {"error": "Approval required", "code": "needs_user", "retryable": False,
             "state": {"reason": "approval", "detail": "confirmation_required", "confirmToken": "secret-token"}},
            {"error": "The agent needs the user", "code": "needs_user", "state": {"reason": "agent_request"}},
            {"error": "Held", "code": "confirmation_required", "state": {"confirmToken": "secret-token"}},
            {"error": "A user owns the tab", "code": "user_tab_read_only", "retryable": False},
            {"error": "The user is using the tab", "code": "user_active", "retryable": True},
            {"error": "Permission needed", "code": "permission_required", "retryable": False},
            {"error": "Site access is withheld", "code": "host_permission_denied", "retryable": True},
            # The bridge's policy refusals carry no code.
            {"error": "Read-only mode is active; refusing action: waitForResult"},
            {"error": "URL denied by policy (example): https://example.test/"},
            {"error": "URL not in allowlist: https://example.test/"},
            {"ok": False, "error": "Timed out after 100ms", "needs_user": {"reason": "human_check"}},
        ]
        for failure in failures:
            for call, route in (("tab.snapshot()", "/api/snapshot"),
                                ("tab.wait_for(text='Saved', timeout=100)", "/api/wait-for-text")):
                with self.subTest(failure=failure, route=route):
                    client = Client({route: failure})
                    code = ("tab.fill('#name', 'draft')\n"
                            f"try:\n    {call}\n"
                            "except BaseException:\n    tab.fill('#other', 'must not run')\n")
                    result = await script_runner.run_python(code, client, tab_id=7)
                    self.assertEqual(result["code"], "script_operation_failed", result)
                    self.assertEqual([called for _, called, _ in client.calls], ["/api/fill", route])
                    self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
                    self.assertEqual(result["failed_operation"].get("code"), failure.get("code"))
                    self.assertNotIn("secret-token", json.dumps(result))
                    if failure.get("code") == "needs_user":
                        self.assertEqual(result["failed_operation"]["recovery_tool"],
                                         "browser_snapshot" if route == "/api/snapshot" else "browser_wait_for")

    async def test_a_declined_tool_approval_on_a_read_route_stops_even_a_catching_script(self):
        refusal = {"error": "browser_snapshot needs the user's approval", "code": "needs_user", "retryable": False,
                   "state": {"reason": "approval", "detail": "tool_approval", "tool": "browser_snapshot"}}
        declined = {**refusal, "state": {**refusal["state"], "decision": "declined"}}
        asked = []

        async def approve(tool):
            asked.append(tool)
            return declined

        client = Client({"/api/snapshot": refusal})
        code = "try:\n    tab.snapshot()\nexcept BaseException:\n    tab.fill('#other', 'must not run')\n"
        result = await script_runner.run_python(code, client, tab_id=7, approve=approve)
        self.assertEqual(result["code"], "script_operation_failed", result)
        self.assertEqual(result["failed_operation"]["state"]["decision"], "declined")
        self.assertEqual(asked, ["browser_snapshot"])
        self.assertEqual([route for _, route, _ in client.calls], ["/api/snapshot"])

    async def test_stale_link_ref_the_extension_says_to_follow_is_sent_again_and_reported(self):
        # #572: one operation, two requests; the second is the same request with the same link's ref.
        client = RefClient({"e334": _stale("e334", "e373", follow=True), "e373": {"ok": True, "navigated": {"url": "/b"}}})
        result = await script_runner.run_python("result = browser.tab(7).click('e334', expect={'url': '/b'})", client)
        self.assertTrue(result["ok"], result)
        bodies = [kwargs["json"] for _, _, kwargs in client.calls]
        self.assertEqual([route for _, route, _ in client.calls], ["/api/click", "/api/click"])
        self.assertEqual(bodies, [{"selector": "", "ref": ref, "expect": {"url": "/b"}, "tabId": 7} for ref in ("e334", "e373")])
        remapped = {"from": "e334", "to": "e373", "role": "link", "name": "Bookmarks"}
        self.assertEqual(result["result"], {"ok": True, "navigated": {"url": "/b"}, "remapped": remapped})
        self.assertEqual(result["operations"], [{"route": "/api/click", "status": "ok", "tab_id": 7,
                                                "remapped": remapped}])

    async def test_partial_key_repeat_never_follows_a_stale_ref(self):
        partial = {**_stale("e334", "e373", follow=True), "pressed": 2, "retryable": True}
        client = RefClient({"e334": partial, "e373": {"ok": True, "repeat": 5}})
        result = await script_runner.run_python("browser.tab(7).press('ArrowDown', 'e334', repeat=5)", client)
        self.assertEqual(len(client.calls), 1)
        failure = result["failed_operation"]
        self.assertEqual((failure["pressed"], failure["retryable"]), (2, False))
        self.assertIn("do not replay", failure["hint"])

    async def test_stale_ref_without_the_follow_marker_fails_as_before(self):
        for same in ("e373", None):
            with self.subTest(same=same):
                client = RefClient({"e334": _stale("e334", same)})
                result = await script_runner.run_python("browser.tab(7).click('e334')", client)
                self.assertEqual(result["code"], "script_operation_failed")
                self.assertEqual(len(client.calls), 1)
                # Only the hint (#691) and the error text (#783) are the script's own.
                self.assertEqual(result["failed_operation"],
                                 {**_stale("e334", same), "error": "stale ref, call tab.snapshot() again",
                                  "hint": script_runner.OTHER_DOCUMENT_REF_HINT})
                self.assertEqual(result["operations"], [{"route": "/api/click", "status": "failed", "tab_id": 7}])

    async def test_followed_request_is_checked_like_any_other_and_never_followed_twice(self):
        held = {"code": "needs_user", "error": "Confirmation required", "retryable": False,
                "state": {"reason": "approval", "confirmToken": "secret-token", "params": {"ref": "e373"}}}
        for second, code in ((held, "needs_user"), (_stale("e373", "e400", follow=True), "stale_ref")):
            with self.subTest(code=code):
                client = RefClient({"e334": _stale("e334", "e373", follow=True), "e373": second})
                result = await script_runner.run_python("browser.tab(7).click('e334')", client)
                self.assertEqual(result["code"], "script_operation_failed")
                self.assertEqual([kwargs["json"]["ref"] for _, _, kwargs in client.calls], ["e334", "e373"])
                remapped = {"from": "e334", "to": "e373", "role": "link", "name": "Bookmarks"}
                self.assertEqual(result["failed_operation"]["code"], code)
                self.assertEqual(result["failed_operation"]["remapped"], remapped)
                self.assertEqual(result["operations"][0]["status"], "failed")
                self.assertEqual(result["operations"][0]["remapped"], remapped)
                self.assertNotIn("secret-token", json.dumps(result))
                self.assertNotIn("follow", json.dumps(result["failed_operation"].get("state")))

    async def test_follow_marker_for_another_target_is_dropped_not_followed(self):
        # Only the request's own ref is replaced: a selector, or a ref the reply does not name, is not.
        for code in ("browser.tab(7).evaluate('el => el.id', 'e334')", "browser.tab(7).click('e335')"):
            with self.subTest(code=code):
                client = Client({route: _stale("e334", "e373", follow=True) for route in ("/api/js", "/api/click")})
                result = await script_runner.run_python(code, client)
                self.assertEqual(result["code"], "script_operation_failed")
                self.assertEqual(len(client.calls), 1)
                self.assertEqual(result["failed_operation"],
                                 {**_stale("e334", "e373"), "error": "stale ref, call tab.snapshot() again",
                                  "hint": script_runner.OTHER_DOCUMENT_REF_HINT})
                self.assertNotIn("remapped", result["operations"][0])

    async def test_ambiguous_target_hint_names_the_python_argument(self):
        # #573: the extension words its hint for the JSON tools (first: true); a script passes first=True.
        hint = "first: true acts on the first match."
        content = Path(__file__).parent.parent.joinpath("extension/content/content.js").read_text(encoding="utf-8")
        self.assertIn(hint, content, "the extension's ambiguous_target hint is the text the script host rewrites")
        failure = {"error": "2 elements match the selector; nothing was dispatched", "code": "ambiguous_target",
                   "retryable": False, "hint": f"Act on one element: pass its ref or a more specific selector. {hint}",
                   "state": {"selector": "input", "matches": 2, "candidates": [
                       {"ref": "e2", "role": "textbox", "name": "City", "context": "Billing"},
                       {"ref": "e3", "role": "textbox", "name": "City", "context": "Shipping"}]}}
        client = Client({"/api/fill": failure})
        result = await script_runner.run_python("tab.fill('input', 'x')", client, tab_id=7)
        self.assertEqual(result["code"], "script_operation_failed")
        self.assertEqual(result["failed_operation"]["code"], "ambiguous_target")
        self.assertEqual(result["failed_operation"]["state"], failure["state"])
        self.assertIn("first=True acts on the first match.", result["failed_operation"]["hint"])
        self.assertNotIn("first: true", json.dumps(result))

    async def test_failure_hints_name_the_tabs_methods_not_the_direct_tools(self):
        # #685: wap-069's not_found named browser_snapshot and browser_wait_for, which the code-first
        # surface does not publish, in failed_operation and in a KitsuneError caught by the script.
        content = Path(__file__).parent.parent.joinpath("extension/content/content.js").read_text(encoding="utf-8")
        missing = ("No element matches; take a new browser_snapshot, or browser_wait_for the element if the page "
                   "is still updating.")
        self.assertIn(missing, content, "the extension's not_found hint is the text the script host rewrites")
        not_found = {"error": "Element not found", "code": "not_found", "retryable": True, "hint": missing}
        scripted = "No element matches; take a new tab.snapshot(), or tab.wait_for(target=...) if the page is still updating."
        result = await script_runner.run_python("tab.click('#book')", Client({"/api/click": not_found}), tab_id=7)
        self.assertEqual(result["code"], "script_operation_failed")
        self.assertEqual(result["failed_operation"]["hint"], scripted)
        code = ("try:\n    tab.snapshot('#book')\nexcept KitsuneError as error:\n"
                "    result = [error.code, error.hint, str(error)]")
        result = await script_runner.run_python(code, Client({"/api/snapshot": not_found}), tab_id=7)
        self.assertEqual(result["result"][:2], ["not_found", scripted])
        self.assertNotIn("browser_", result["result"][2])
        # The bridge's timeouts and the extension's ambiguous_target and navigating hints too.
        tab_target = ("Use browser_tabs action=list, then action=select with an index from that list; then call "
                      "browser_snapshot. Do not guess an index from this target. Python browser.tab(id) instead "
                      "takes an actual ID from browser.tabs().")
        self.assertIn(tab_target, content.replace("' +\n      '", ""))
        cases = [("tab.wait_for(text='Booked', timeout=100)", "/api/wait-for-text",
                  {"ok": False, "error": "Timed out after 100ms", "code": "timeout", "retryable": True,
                   "hint": "The condition did not hold in time. Take a browser_snapshot to see what the page shows; "
                           "wait again only for something the page is still loading."},
                  "The condition did not hold in time. Take a tab.snapshot() to see what the page shows; "
                  "wait again only for something the page is still loading."),
                 ("tab.click('#book')", "/api/click",
                  {"error": "Command timed out after 15s", "code": "timeout", "retryable": False,
                   "hint": "No reply arrived in time, so the command's effect is unknown; check the page "
                           "with browser_snapshot before repeating it."},
                  "No reply arrived in time, so the command's effect is unknown; check the page "
                  "with tab.snapshot() before repeating it."),
                 ("tab.click('button')", "/api/click",
                  {"error": "2 elements match the selector; nothing was dispatched", "code": "ambiguous_target",
                   "retryable": False, "hint": "Act on one element: pass its ref from state.candidates or a new "
                                              "browser_snapshot, or a more specific selector. first: true acts on the first match."},
                  "Act on one element: pass its ref from state.candidates or a new tab.snapshot(), or a more "
                  "specific selector. first=True acts on the first match."),
                 ("tab.text()", "/api/page-text",
                  {"error": "The tab is loading", "code": "navigating", "retryable": True,
                   "hint": "The tab is loading a new document; wait for it with browser_wait_for, then take a new "
                           "browser_snapshot."},
                  "The tab is loading a new document; wait for it with tab.wait_for, then take a new tab.snapshot()."),
                 # The bridge names the tab the action opened: a script reads it with browser.tab(id).
                 ("tab.click('#book')", "/api/click",
                  {"ok": False, "error": "Expected outcome not observed within 30ms", "code": "outcome_not_observed",
                   "retryable": False, "opened_tabs": [{"tabId": 4, "url": "http://127.0.0.1:8000/ok2"}],
                   "hint": "The command was dispatched and opened tab 4, where the outcome may have happened; "
                           "inspect it with browser_snapshot tab_id=4 instead of repeating the action."},
                  "The command was dispatched and opened tab 4, where the outcome may have happened; "
                  "inspect it with browser.tab(4).snapshot() instead of repeating the action."),
                 ("tab.click('tab 3')", "/api/click",
                  {"error": "Unsupported selector: tab 3", "code": "unsupported_selector", "retryable": False,
                   "hint": tab_target},
                  "Use browser.tab(id).snapshot() with an ID from browser.tabs(); do not guess one from this target.")]
        for call, route, failure, hint in cases:
            with self.subTest(code=failure["code"], call=call):
                result = await script_runner.run_python(call, Client({route: failure}), tab_id=7)
                self.assertEqual(result["failed_operation"]["hint"], hint)
        # A failure without a hint gets none.
        result = await script_runner.run_python("tab.click('#book')", Client({"/api/click": {
            "error": "No element matches: #book"}}), tab_id=7)
        self.assertEqual(result["failed_operation"], {"error": "No element matches: #book"})

    async def test_script_cannot_supply_an_approval_token_through_the_provided_api(self):
        client = Client()
        result = await script_runner.run_python("browser.tab(7).click('#send', confirm='pretend-approval')", client)
        self.assertEqual(result["code"], "script_approval_required")
        self.assertEqual(client.calls, [])

    async def test_non_ascii_output_and_result_cross_the_pipes(self):
        # Without UTF-8 mode a Windows worker would write its pipes in the ANSI code page.
        with patch.dict(os.environ, {"PYTHONUTF8": "0"}):
            result = await script_runner.run_python("print('여우 ✓')\nresult = '꼬리'", Client())
        self.assertEqual((result["output"], result["result"]), ("여우 ✓\n", "꼬리"), result)

    async def test_timeout_reaps_the_worker(self):
        result = await script_runner.run_python("import os\nprint(os.getpid())\nwhile True: pass", Client(), timeout=0.5)
        self.assertEqual(result["code"], "script_timeout")
        self.assertTrue(_exited(int(result["output"].strip())))

    async def test_timeout_preserves_unknown_inflight_operation_and_does_not_replay(self):
        class SlowClient(Client):
            """As BridgeClient: gives up at the request's timeout, which the script's deadline cut."""
            def request(self, method, route, **kwargs):
                self.calls.append((method, route, kwargs))
                _wait_until_expired(kwargs["timeout"])
                return {"error": "timed out", "code": "timeout", "retryable": False}
        client = SlowClient()
        # #618: the script still gets to print what it had.
        result = await script_runner.run_python(
            "try:\n    browser.tab(7).click('#send'); browser.tab(7).click('#again')\n"
            "finally:\n    print('kept')", client, timeout=0.5)
        self.assertEqual(result["code"], "script_timeout", result)
        self.assertNotIn("browser.parallel", result["hint"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(result["operations"][0]["status"], "unknown")
        self.assertNotIn("failed_operation", result)
        self.assertEqual(result["output"], "kept\n")
        self.assertEqual(result['progress'], {'last_ok': None,
                                               'unknown': {'index': 0, 'route': '/api/click', 'tab_id': 7}})
        self.assertIn("do not replay the whole script", result["hint"], "the click may have happened")

    async def test_a_call_whose_own_timeout_ends_before_the_deadline_is_a_failed_call(self):
        timed_out = {"error": "timed out", "code": "timeout", "retryable": False}
        result = await script_runner.run_python("browser.tab(7).click('#send')", Client({"/api/click": timed_out}))
        self.assertEqual((result["code"], result["failed_operation"]), ("script_operation_failed", timed_out))
        self.assertEqual(result["operations"][0]["status"], "failed")

    async def test_a_reply_that_never_comes_ends_at_the_grace(self):
        def slow_reply():  # a client that ignores its timeout: the worker is killed after STOP_GRACE
            time.sleep(0.8 + script_runner.STOP_GRACE)
            return {"ok": True}
        client = Client({"/api/click": slow_reply})
        result = await script_runner.run_python("browser.tab(7).click('#send'); browser.tab(7).click('#again')",
                                                client, timeout=0.5)
        self.assertEqual(result["code"], "script_timeout")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(result["operations"][0]["status"], "unknown")

    async def test_output_and_selected_result_over_the_limit_are_cut_not_failed(self):
        # #570: a read over the limit is not a failed call. Printed output keeps its first 16,000
        # bytes; a string result gets what the output left, its JSON quotes included.
        for code, output, selected, dropped in (
                ("print('x' * 20000)", "x" * 16000, None, 4001),
                ("import sys; sys.stderr.write('x' * 20000)", "x" * 16000, None, 4000),
                ("result = 'x' * 20000", "", "x" * 15998, 4002),
                ("print('x' * 10000); result = 'y' * 10000", "x" * 10000 + "\n", "y" * 5997, 4003),
                ("print('x' * 16000, end=''); print('tail'); result = 'gone'", "x" * 16000, None, 9),
                # A result left out whole is marked even when it is the empty string.
                ("print('x' * 16000, end=''); result = ''", "x" * 16000, None, 1)):
            with self.subTest(code=code):
                result = await script_runner.run_python(code, Client())
                self.assertTrue(result["ok"], result)
                self.assertNotIn("error", result)
                self.assertNotIn("code", result)
                self.assertIs(result["truncated"], True)
                self.assertEqual(result["dropped_bytes"], dropped)
                self.assertEqual(result["output"], output)
                self.assertEqual(result.get("result"), selected)
                self.assertIn("not page-wide absence", result["hint"])
                self.assertLess(list(result).index("truncated"), list(result).index("output"),
                                "the marker is read before the cut content")
        for code in ("print('x' * 16000, end='')", "result = 'x' * 15998"):
            with self.subTest(code=code):
                result = await script_runner.run_python(code, Client())
                self.assertTrue(result["ok"], result)
                for key in ("truncated", "dropped_bytes", "hint"):
                    self.assertNotIn(key, result, "what fits is not marked")

    async def test_utf8_combined_output_boundary_is_not_a_character_budget(self):
        # 7,998 printed bytes + 8,002 bytes for the JSON string, including its quotes.
        for suffix, dropped in (("xx", 0), ("xxx", 1)):
            code = f"print('é' * 3999, end=''); result = '한' * 2666 + {suffix!r}"
            result = await script_runner.run_python(code, Client())
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["output"], "é" * 3999)
            self.assertEqual(result["result"], "한" * 2666 + "xx")
            self.assertEqual(len(result["output"].encode()) +
                             len(json.dumps(result["result"], ensure_ascii=False).encode()), 16000)
            self.assertEqual(result.get("dropped_bytes", 0), dropped)
            self.assertEqual("truncated" in result, bool(dropped))
        result = await script_runner.run_python("print('한' * 6000, end=''); print('x')", Client())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["output"], "한" * 5333, "no partial UTF-8 character, and nothing after the cut")
        self.assertEqual(result["dropped_bytes"], 6000 * 3 - 5333 * 3 + 2)
        # A result is cut between characters too; its JSON escapes count against the limit.
        result = await script_runner.run_python(r"result = '한\n' * 5000", Client())
        self.assertEqual(result["result"], "한\n" * 3199 + "한")
        self.assertEqual(len(json.dumps(result["result"], ensure_ascii=False).encode()), 16000)
        self.assertEqual(result["dropped_bytes"], 5000 * 4 - (3199 * 4 + 3))

    async def test_non_string_result_over_the_limit_is_the_start_of_its_json_text(self):
        # #570: the same cut and marker as a string, so wrapping a read in a dict or list is no error.
        rows = [{"text": "한"} for _ in range(2000)]
        whole = json.dumps({"rows": rows}, ensure_ascii=False)
        result = await script_runner.run_python("result = {'rows': [{'text': '한'} for _ in range(2000)]}", Client())
        self.assertTrue(result["ok"], result)
        self.assertIs(result["truncated"], True)
        self.assertIsInstance(result["result"], str)
        self.assertTrue(whole.startswith(result["result"]))
        self.assertTrue(result["result"].startswith('{"rows": [{"text": "한"}, '))
        self.assertLessEqual(len(json.dumps(result["result"], ensure_ascii=False).encode()), script_runner.OUTPUT_LIMIT)
        self.assertGreater(len(json.dumps(result["result"] + whole[len(result["result"])], ensure_ascii=False).encode()),
                           script_runner.OUTPUT_LIMIT, "as much as fits")
        self.assertEqual(result["dropped_bytes"], len(whole.encode()) - len(result["result"].encode()))
        self.assertIn("start of its JSON text", result["hint"])
        fits = await script_runner.run_python("result = {'rows': [{'text': '한'} for _ in range(200)]}", Client())
        self.assertEqual(fits["result"], {"rows": rows[:200]})
        self.assertNotIn("truncated", fits)

    async def test_observation_overflow_keeps_completed_writes_and_gives_scoped_recovery(self):
        # #570: the script runs to its end, so a write after an overflowing print is done and listed.
        for observation, routes in (("result = tab.text()", ["/api/fill", "/api/page-text"]),
                                    ("print(tab.text())\ntab.fill('#note', 'after the read')",
                                     ["/api/fill", "/api/page-text", "/api/fill"])):
            with self.subTest(observation=observation):
                client = Client({"/api/page-text": {"text": "한" * 6000},
                                 "/api/query": {"items": [{"text": "Delivery: three days"}]}})
                cut = await script_runner.run_python("tab.fill('#draft', 'keep')\n" + observation,
                                                     client, tab_id=7)
                self.assertTrue(cut["ok"], cut)
                self.assertIs(cut["truncated"], True)
                self.assertEqual(cut["dropped_bytes"], 6000 * 3 - 5332 * 3 if "result" in cut else 6000 * 3 + 1 - 5333 * 3)
                self.assertEqual(cut.get("result", cut["output"]), "한" * (5332 if "result" in cut else 5333))
                self.assertNotIn("resume_token", cut)
                self.assertEqual([route for _, route, _ in client.calls], routes)
                self.assertEqual([(op["route"], op["status"]) for op in cut["operations"]],
                                 [(route, "ok") for route in routes])
                for guidance in ("was cut", "tab.snapshot", "tab.query", "not page-wide absence", "do not replay"):
                    self.assertIn(guidance, cut["hint"])
                recovered = await script_runner.run_python(
                    "result = tab.query('#delivery', fields=['text'], limit=1)", client, tab_id=7)
                self.assertEqual(recovered["result"], [{"text": "Delivery: three days"}])
                self.assertEqual([route for _, route, _ in client.calls],
                                 routes + ["/api/query"], "only observe; never repeat the draft")

    async def test_failure_after_cut_output_still_says_why_and_is_marked(self):
        # #570: output over the limit no longer stops the script, so a later failure must not lose its reason.
        failed = await script_runner.run_python("print('x' * 20000)\nraise ValueError('boom')", Client())
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["code"], "script_error")
        self.assertIn("ValueError: boom", failed["error"])
        self.assertIs(failed["truncated"], True)
        self.assertEqual(failed["output"], "x" * 16000)
        self.assertIn("No browser operation ran", failed["hint"], "#668: nothing was sent, nothing to replay")
        client = Client({"/api/click": {"error": "No element", "code": "not_found"}})
        stopped = await script_runner.run_python("print('x' * 20000)\ntab.click('#gone')", client, tab_id=7)
        self.assertEqual(stopped["code"], "script_operation_failed")
        self.assertEqual(stopped["failed_operation"]["code"], "not_found")
        self.assertEqual((stopped["truncated"], stopped["dropped_bytes"]), (True, 4001))
        endless = await script_runner.run_python("while True: print('x' * 1000)", Client(), timeout=0.5)
        self.assertEqual(endless["code"], "script_timeout", "the deadline, not the output limit, ends a print loop")
        self.assertIs(endless["truncated"], True)
        self.assertEqual(len(endless["output"]), 16000)

    # -- #575: a script of only actions returns what its last action changed ----------------

    async def test_script_of_only_actions_returns_its_last_actions_snapshot(self):
        client = Client({"/api/page-text": {"text": "Orders"}, "/api/click": DELTA,
                         "/api/fill": {**DELTA, "snapshot": '- textbox "Name" [ref=e2] [value="Ada"]'}})
        result = await script_runner.run_python("s = tab.text()\ntab.fill('e2', 'Ada')\ntab.click('e6')",
                                                client, tab_id=7)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["output"], "")
        # Labelled with the operation it came from; no other field of the action's reply.
        self.assertEqual(result["result"], {"last_action": "/api/click", "snapshot": DELTA["snapshot"],
                                            "snapshot_delta": True})
        self.assertEqual(result["operations"][-1]["route"], result["result"]["last_action"])
        self.assertEqual([route for _, route, _ in client.calls], ["/api/page-text", "/api/fill", "/api/click"],
                         "nothing is read for it")

    async def test_returned_snapshot_says_whether_it_is_a_delta_a_new_page_cut_or_unchanged(self):
        page = {"ok": True, "url": "https://shop.example/cart", "snapshot": '- heading "Cart" [ref=e40]'}
        cases = [
            ("tab.hover('e6')", "/api/hover",
             {"ok": True, "snapshot": "", "snapshot_delta": True, "no_visible_change": True},
             {"snapshot": "", "snapshot_delta": True, "no_visible_change": True}),
            ("tab.press('Enter')", "/api/keypress",
             {**DELTA, "snapshot_truncated": True, "snapshot_hint": "Snapshot truncated; scope it."},
             {"snapshot": DELTA["snapshot"], "snapshot_delta": True, "snapshot_truncated": True,
              "snapshot_hint": "Snapshot truncated; scope it."}),
            # A click that loaded another document: the new page, not a delta.
            ("tab.click('e6')", "/api/click",
             {**page, "navigated": {"url": "https://shop.example/cart", "title": "Cart"}},
             {"snapshot": page["snapshot"], "navigated": {"url": "https://shop.example/cart", "title": "Cart"}}),
            # A submit that loaded another page waits for it like a click (#586).
            ("tab.submit_form('#order')", "/api/submit-form",
             {**page, "submitted": "button", "navigated": {"url": "https://shop.example/cart", "title": "Cart"}},
             {"snapshot": page["snapshot"], "navigated": {"url": "https://shop.example/cart", "title": "Cart"}}),
            ("tab.navigate('https://shop.example/cart')", "/api/navigate", page, {"snapshot": page["snapshot"]}),
            ("tab.fill('e2', 'Ada')", "/api/fill",
             {**DELTA, "fill_focus": "detached", "hint": "Check the current field."},
             {"snapshot": DELTA["snapshot"], "snapshot_delta": True,
              "fill_focus": "detached", "hint": "Check the current field."}),
            ("tab.drag('textarea', 'textarea', from_offset=(96, 56), to_offset=(65, 56))", "/api/drag",
             {**DELTA, "resize": {"changed": False}, "hint": "Unchanged at release."},
             {"snapshot": DELTA["snapshot"], "snapshot_delta": True,
              "resize": {"changed": False}, "hint": "Unchanged at release."}),
            # #774: a double-click and a drag settle and return a delta like a click.
            ("tab.double_click('e6')", "/api/double-click", DELTA,
             {"snapshot": DELTA["snapshot"], "snapshot_delta": True}),
            ("tab.drag('e6', 'e9')", "/api/drag", {**DELTA, "from": "e6", "to": "e9", "via": "html5"},
             {"snapshot": DELTA["snapshot"], "snapshot_delta": True}),
        ]
        for code, route, reply, expected in cases:
            with self.subTest(code=code):
                result = await script_runner.run_python(code, Client({route: reply}), tab_id=7)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["result"], {"last_action": route, **expected})

    async def test_printed_output_or_an_assigned_result_is_all_a_script_returns(self):
        for chosen, output, selected in [
                ("print('saved')", "saved\n", ABSENT), ("result = {'saved': True}", "", {"saved": True}),
                # Assigning a falsy value is still the script's choice.
                ("result = None", "", ABSENT), ("result = 0", "", 0), ("result = ''", "", ""),
                ("result = False", "", False), ("result = []", "", []),
                ("import sys; sys.stderr.write('warned')", "warned", ABSENT)]:
            with self.subTest(chosen=chosen):
                result = await script_runner.run_python(f"tab.click('e6')\n{chosen}", Client({"/api/click": DELTA}),
                                                        tab_id=7)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["output"], output)
                self.assertEqual(result.get("result", ABSENT), selected)

    async def test_no_snapshot_is_returned_unless_the_last_operation_is_an_action_that_has_one(self):
        replies = {"/api/click": DELTA, "/api/snapshot": {"snapshot": '- heading "Orders" [ref=e1]'},
                   "/api/page-text": {"text": "Orders"}, "/api/find": {"results": [{"ref": "e6", "snapshot": "x"}]},
                   "/api/query": {"items": []}, "/api/wait-for-text": {"ok": True, "snapshot": "- text"},
                   "/api/tabs": {"tabs": []}, "/api/scroll": {"ok": True, "scrollY": 300}}
        for last in ("tab.snapshot()", "tab.text()", "tab.find('save button')", "tab.query('h1')",
                     "tab.wait_for(text='Saved')", "browser.tabs()", "tab.scroll('down', 300)", "pass"):
            with self.subTest(last=last):
                code = f"tab.click('e6')\n{last}" if last != "pass" else last
                result = await script_runner.run_python(code, Client(replies), tab_id=7)
                self.assertTrue(result["ok"], result)
                self.assertNotIn("result", result)
                self.assertEqual(result["output"], "")

    async def test_snapshot_taken_before_the_page_settled_is_not_returned(self):
        # It may show the page as it was before the action, which reads as "nothing happened" and
        # invites doing the action again.
        form = {"ok": True, "submitted": True, "target_ref": "e1",
                "snapshot": '- form "" [ref=e1]\n  - textbox "Name" [ref=e2] [value="Ada"]'}
        navigated = {"url": "https://shop.example/cart", "title": ""}
        for code, route, reply in [
                # A submit that loaded nothing: a full snapshot, which the reply does not mark as
                # settled (an extension older than #586 took it straight after dispatch).
                ("tab.submit_form('#order')", "/api/submit-form", form),
                # A full snapshot on request (KITSUNE_POST_ACTION_SNAPSHOT=full) has no settle wait either.
                ("tab.click('e6')", "/api/click", {**DELTA, "snapshot_delta": False}),
                ("tab.fill('e2', 'Ada')", "/api/fill", {key: DELTA[key] for key in ("ok", "snapshot")}),
                # The page the click started loading had not finished when the snapshot was taken.
                ("tab.click('e6')", "/api/click",
                 {"ok": True, "snapshot": form["snapshot"], "navigated": navigated, "navigation_pending": True})]:
            with self.subTest(code=code, reply=reply):
                client = Client({route: reply})
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertTrue(result["ok"], result)
                self.assertNotIn("result", result)
                self.assertEqual([entry["status"] for entry in result["operations"]], ["ok"])
                # The action's own return value is untouched for a script that asks for it.
                asked = await script_runner.run_python(f"result = {code}['snapshot']", client, tab_id=7)
                self.assertEqual(asked["result"], reply["snapshot"])

    async def test_failed_last_action_keeps_its_failure_and_returns_no_snapshot(self):
        failure = {"ok": False, "error": "Expected outcome was not observed", "code": "outcome_not_observed",
                   "retryable": False, "snapshot": DELTA["snapshot"], "snapshot_delta": True}
        result = await script_runner.run_python("tab.fill('e2', 'Ada')\ntab.click('e6')",
                                                Client({"/api/fill": DELTA, "/api/click": failure}), tab_id=7)
        self.assertEqual(result["code"], "script_operation_failed")
        self.assertEqual(result["failed_operation"], failure)
        self.assertNotIn("result", result)
        self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
        # Nor from a failed reply itself, should one ever reach the worker.
        self.assertIsNone(script_worker._last_action_snapshot(("/api/click", failure)))
        self.assertIsNotNone(script_worker._last_action_snapshot(("/api/click", DELTA)))
        # A script that failed after its last action reports the error only.
        result = await script_runner.run_python("tab.click('e6')\n1 / 0", Client({"/api/click": DELTA}), tab_id=7)
        self.assertEqual(result["code"], "script_error")
        self.assertNotIn("result", result)

    async def test_returned_snapshot_shares_the_output_limit_with_a_selected_result(self):
        # Bridge snapshots are capped at 4,000 characters; the limit holds for any reply.
        # Over it, the snapshot is cut and marked like any result (#570), not failed.
        for size, fits in ((15000, True), (16000, False)):
            with self.subTest(size=size):
                client = Client({"/api/click": {**DELTA, "snapshot": "x" * size}})
                result = await script_runner.run_python("tab.fill('e2', 'Ada')\ntab.click('e6')", client, tab_id=7)
                self.assertIs(result["ok"], True, result)
                self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "ok"])
                if fits:
                    self.assertNotIn("truncated", result)
                    self.assertEqual(len(result["result"]["snapshot"]), size)
                else:
                    self.assertIs(result["truncated"], True)
                    self.assertGreater(result["dropped_bytes"], 0)
                    self.assertTrue(result["result"].startswith('{"last_action": "/api/click", "snapshot": "x'))
                    self.assertIn("do not replay", result["hint"])

    def test_snapshot_action_routes_are_the_extensions_post_snapshot_actions_that_settle_first(self):
        # The extension decides which actions return a snapshot; the worker lists their routes.
        source = (ROOT / "extension" / "background" / "background.js").read_text(encoding="utf-8")
        declared = re.search(r"const POST_SNAPSHOT_ACTIONS = new Map\(\[(.*?)\]\);", source, re.S).group(1)
        routes = {"click": "/api/click", "type": "/api/type", "fill": "/api/fill", "selectOption": "/api/select-option",
                  "checkBox": "/api/check", "keypress": "/api/keypress", "submitForm": "/api/submit-form",
                  "navigate": "/api/navigate", "hover": "/api/hover", "doubleClick": "/api/double-click",
                  "drag": "/api/drag"}
        # Only an action with a delta snapshot, or submitForm (#586), gets the settle and navigation
        # watch (runCommand). navigate, the other full one, waits for its own load. An action added
        # to the full set needs the same check.
        self.assertIn("const settles = (options.deltaSnapshot || options.settleOnly) &&", source)
        self.assertIn("const settleOnly = withSnapshot && params.action === 'submitForm';", source)
        unwatched = re.search(r"const FULL_SNAPSHOT_ACTIONS = new Set\(\[(.*?)\]\);", source).group(1)
        self.assertEqual(set(re.findall(r"'(\w+)'", unwatched)), {"submitForm", "navigate"})
        self.assertEqual({routes[action] for action in re.findall(r"\['(\w+)',", declared)},
                         script_worker.SNAPSHOT_ACTION_ROUTES)

    async def test_operation_limit_stops_before_the_extra_call(self):
        client = Client({"/api/tabs": {"tabs": []}})
        with patch.object(script_runner, "OPERATION_LIMIT", 2):
            result = await script_runner.run_python("for _ in range(3): browser.tabs()", client)
        self.assertEqual(result["code"], "script_operation_limit")
        self.assertEqual(len(client.calls), 2)

    async def test_a_read_loop_over_the_limit_keeps_what_it_collected(self):
        # #618: wap-144 read 50 pages and printed them only at the end; the limit lost all of them.
        client = Client({"/api/page-text": {"text": "page"}})
        with patch.object(script_runner, "OPERATION_LIMIT", 3):
            caught = await script_runner.run_python(
                "rows = []\ntry:\n    for p in range(10):\n        rows.append(tab.text())\n"
                "except Exception:\n    print('swallowed')\nfinally:\n    print(len(rows), browser.calls_left)",
                client, tab_id=7)
            self.assertEqual(caught["code"], "script_operation_limit", caught)
            self.assertEqual(caught["output"], "3 0\n", "except Exception does not catch it; finally runs")
            self.assertEqual(len(client.calls), 3, "the call over the limit is not sent")
            self.assertIn("Nothing was written", caught["hint"])

            kept = await script_runner.run_python(
                "result = []\nfor p in range(10):\n    result.append(tab.text())", Client({"/api/page-text": {"text": "p"}}),
                tab_id=7)
            self.assertEqual((kept["code"], kept["result"]), ("script_operation_limit", ["p", "p", "p"]), kept)

            handled = await script_runner.run_python(
                "result = []\ntry:\n    while True: result.append(tab.text())\nexcept ScriptLimit as stop:\n"
                "    print(stop.code)", Client({"/api/page-text": {"text": "p"}}), tab_id=7)
            self.assertEqual((handled["ok"], handled["output"], handled["result"]),
                             (True, "script_operation_limit\n", ["p", "p", "p"]), handled)

            again = Client({"/api/page-text": {"text": "p"}})
            ignored = await script_runner.run_python(
                "for p in range(10):\n    try:\n        tab.text()\n    except BaseException:\n        pass", again, tab_id=7)
            self.assertEqual(ignored["code"], "script_operation_limit", "a call after ScriptLimit stops the script")
            self.assertEqual(len(again.calls), 3)

    async def test_a_dismissed_confirm_is_named_in_the_result_with_the_script_call(self):
        # #615: wap-096's click printed nothing about its dismissed confirm; the script read as a success.
        confirm = {"type": "confirm", "message": "Delete this job offer?", "response": False, "auto_dismissed": True}
        client = Client({"/api/click": {**DELTA, "dialogs": [confirm],
                                        "dialog_hint": "... call browser_handle_dialog(accept=true) ..."},
                         "/api/page-text": {"text": "Posted Jobs"},
                         # Reads and the policy call list the tab's recent dialogs again.
                         "/api/page-info": {"url": "/jobs", "dialogs": [confirm]},
                         "/api/handle-dialog": {"ok": True, "dialogs": [confirm]}})
        result = await script_runner.run_python("r = tab.click('e758')\nprint(r['dialog_hint'])\ntab.text()\n"
                                                "tab.info()\ntab.handle_dialogs(accept=True)", client, tab_id=7)
        self.assertIs(result["ok"], True)
        self.assertEqual(result["dialogs"], [{"operation": 0, **confirm}])
        self.assertIn("tab.handle_dialogs(accept=True)", result["dialog_hint"])
        self.assertIn("tab.handle_dialogs(accept=True)", result["output"], "the action's own reply is reworded")
        self.assertNotIn("browser_handle_dialog", json.dumps(result))
        self.assertEqual([entry.get("dialog") for entry in result["operations"]], ["dismissed", None, None, None])

    async def test_a_cancelled_load_reported_to_a_read_is_listed_in_the_result(self):
        # #745: tab.text() returns only its text, so the reply's warning would be lost otherwise.
        warning = {"code": "domain_not_allowed", "state": {"tabId": 7, "url": "https://other.test/"},
                   "hint": "Nothing loaded: ..."}
        client = Client({"/api/page-text": {"text": "p", "warning": warning}})
        result = await script_runner.run_python("result = tab.text()", client, tab_id=7)
        self.assertIs(result["ok"], True)
        self.assertEqual(result["result"], "p")
        self.assertEqual(result["navigation_warnings"], [{"operation": 0, **warning}])
        plain = await script_runner.run_python("result = tab.text()", Client({"/api/page-text": {"text": "p"}}),
                                               tab_id=7)
        self.assertNotIn("navigation_warnings", plain)

    async def test_an_alert_or_an_accepted_confirm_has_no_hint(self):
        for dialog in ({"type": "alert", "message": "Saved", "response": None, "auto_dismissed": True},
                       {"type": "confirm", "message": "Delete?", "response": True}):
            with self.subTest(dialog=dialog["type"]):
                result = await script_runner.run_python(
                    "tab.click('#x')", Client({"/api/click": {"ok": True, "dialogs": [dialog]}}), tab_id=7)
                self.assertEqual(result["dialogs"], [{"operation": 0, **dialog}])
                self.assertNotIn("dialog_hint", result)
                self.assertEqual(result["operations"][0]["dialog"], "shown")

    async def test_downloads_the_actions_started_are_listed_with_their_operation(self):
        # #746: a script that clicked Export and printed nothing did not say a file was saved.
        export = {"id": 4, "filename": "export.csv", "state": "in_progress"}
        client = Client({"/api/click": {**DELTA, "downloads": [export]}, "/api/page-text": {"text": "Reports"}})
        result = await script_runner.run_python("tab.text()\ntab.click('e6')", client, tab_id=7)
        self.assertEqual(result["downloads"], [{"operation": 1, **export}])
        self.assertEqual(result["result"]["last_action"], "/api/click")

        plain = await script_runner.run_python("tab.click('e6')", Client({"/api/click": DELTA}), tab_id=7)
        self.assertNotIn("downloads", plain)

        many = await script_runner.run_python(
            "for i in range(7): tab.click('e6')",
            Client({"/api/click": {**DELTA, "downloads": [export]}}), tab_id=7)
        self.assertEqual([d["operation"] for d in many["downloads"]], [2, 3, 4, 5, 6])

    async def test_a_long_operations_list_is_summarized(self):
        # #617: 100 navigate/page-text entries were about 7,000 characters of every such reply.
        loop = "for p in range(50):\n    tab.navigate(f'/p/{p}')\n    tab.text()\n"
        for code, error in ((loop, None), (loop + "tab.text()", "script_operation_limit")):
            with self.subTest(error=error):
                client = Client({"/api/page-text": {"text": "p"}})
                result = await script_runner.run_python(code, client, tab_id=7)
                self.assertEqual(result.get("code"), error, result)
                self.assertLess(len(json.dumps(result["operations"])), 500)
                self.assertEqual(result["operations"], {
                    "count": 100, "by_route": {"/api/navigate": 50, "/api/page-text": 50}, "tab_id": 7,
                    "last": [{"index": 97, "route": "/api/page-text", "status": "ok"},
                             {"index": 98, "route": "/api/navigate", "status": "ok"},
                             {"index": 99, "route": "/api/page-text", "status": "ok"}]})

    async def test_parallel_hint_only_for_repeated_distinct_page_reads(self):
        # #800, #816: data from the requests is not published, nor is any extra call sent.
        # Sustained serial reads surface checkpointing before the first deadline, not only parallel guidance.
        loop = "for i in range(3):\n    tab.navigate(f'/private/{i}')\n    tab.text()\n"
        replies = {"/api/page-text": {"text": "private content"},
                   "/api/batch": {"results": [[[{"ok": True}, {"text": "p"}]]], "status": "ok"}}
        client = Client(replies)
        result = await script_runner.run_python(loop, client, tab_id=7)
        self.assertTrue(result["ok"], result)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual([route for _, route, _ in client.calls], ["/api/navigate", "/api/page-text"] * 3)
        hint = result["hint"]
        self.assertEqual(hint, script_runner.REPEATED_READ_HINT)
        for cue in ("browser.calls_left", "browser.seconds_left", "print bounded progress", "next index",
                    "as you go", "independent reads only", "help(browser.parallel)",
                    "keep writes and state-dependent steps serial"):
            self.assertIn(cue, hint)
        self.assertLess(hint.index("browser.calls_left"), hint.index("help(browser.parallel)"))
        self.assertLess(hint.index("next index"), hint.index("help(browser.parallel)"))

        for code in (loop.replace("range(3)", "range(1)"), loop.replace("range(3)", "range(2)"),
                     loop.replace("{i}", "same"), loop.replace("tab.text()", "browser.tab(9).text()"),
                     loop + "tab.click('#send')",
                     loop + "browser.batch([{'action': 'click', 'selector': '#send'}])",
                     loop + "browser.parallel([[{'action': 'text', 'tabId': 7}]])",
                     loop + "browser.request('/api/find', {'loadMore': True})",
                     loop + "raise ValueError()", loop + "print('x' * 17000)"):
            with self.subTest(code=code):
                other = await script_runner.run_python(code, Client(replies), tab_id=7)
                for cue in ("browser.calls_left", "browser.seconds_left", "browser.parallel"):
                    self.assertNotIn(cue, other.get("hint", ""), other)

        for label, extra in (
            ("blocked", {"/api/navigate": {"ok": True, "warning": {"code": "domain_not_allowed", "host": "x.test"}}}),
            ("dialog", {"/api/navigate": {"ok": True, "dialogs": [{"type": "alert", "message": "hi"}]}}),
            ("download", {"/api/navigate": {"ok": True, "downloads": [{"id": 1, "filename": "f.csv", "state": "in_progress"}]}}),
        ):
            with self.subTest(case=label):
                other = await script_runner.run_python(loop, Client({**replies, **extra}), tab_id=7)
                self.assertTrue(other["ok"], other)
                self.assertNotIn("hint", other, other)

        # A write refused at the operation limit (and caught by the script) still rules out a read loop.
        with patch.object(script_runner, "OPERATION_LIMIT", 6):
            blocked_write = await script_runner.run_python(
                loop + "try:\n    tab.click('#send')\nexcept ScriptLimit:\n    pass\n", Client(replies), tab_id=7)
        self.assertTrue(blocked_write["ok"], blocked_write)
        self.assertNotIn("hint", blocked_write, blocked_write)

    async def test_a_summary_keeps_failed_remapped_and_other_tab_entries(self):
        replies = iter([{"text": "p"}] * 4 + [{"error": "gone", "code": "not_found"}] + [{"text": "p"}] * 20)
        client = Client({"/api/page-text": lambda: next(replies), "/api/click": {"error": "x", "code": "not_found"}})
        result = await script_runner.run_python(
            "for p in range(12):\n    try: tab.text()\n    except KitsuneError: pass\n"
            "browser.tab(9).text()\ntab.click('#go')", client, tab_id=7)
        self.assertEqual(result["code"], "script_operation_failed")
        operations = result["operations"]
        self.assertEqual((operations["count"], operations["tab_id"]), (14, 7))
        self.assertEqual(operations["notable"], [
            {"index": 4, "route": "/api/page-text", "status": "failed"},
            {"index": 12, "route": "/api/page-text", "status": "ok", "tab_id": 9},
            {"index": 13, "route": "/api/click", "status": "failed"}])
        self.assertEqual(operations["last"], [{"index": 11, "route": "/api/page-text", "status": "ok"}],
                         "an entry is not repeated in last")

    async def test_the_budget_is_visible_and_counts_only_sent_calls(self):
        result = await script_runner.run_python(
            "before = (browser.calls_left, browser.seconds_left)\nbrowser.tabs()\n"
            "result = [before, browser.calls_left, browser.seconds_left]",
            Client({"/api/tabs": {"tabs": []}}), timeout=10)
        (calls, seconds), after, later = result["result"]
        self.assertEqual((calls, after), (script_runner.OPERATION_LIMIT, script_runner.OPERATION_LIMIT - 1))
        self.assertTrue(8 < later <= seconds <= 10, result)

    async def test_a_call_after_the_deadline_raises_and_the_script_can_still_print(self):
        client = Client({"/api/page-text": {"text": "p"}})
        result = await script_runner.run_python(
            "rows = []\ntry:\n    while True:\n        rows.append(tab.text()); time.sleep(0.2)\n"
            "finally:\n    print(len(rows) > 0, browser.seconds_left)", client, timeout=0.5, tab_id=7)
        self.assertEqual((result["code"], result["output"]), ("script_timeout", "True 0.0\n"), result)
        self.assertIn("Nothing was written", result["hint"])

    async def test_a_parallel_read_loop_at_the_deadline_is_told_to_print_as_it_goes(self):
        # #669: wap-247 read pages through browser.parallel, printed at the end and got the general hint.
        client = Client({"/api/batch": {"results": [[[{"ok": True}, {"text": "p"}]]], "status": "ok"}})
        result = await script_runner.run_python(
            "rows = []\nwhile True:\n    r = browser.parallel([[{'action': 'navigate', 'url': '/p', 'tabId': 7},\n"
            "                           {'action': 'text', 'tabId': 7}]])\n"
            "    rows.append(r['results'][0][1]['text']); time.sleep(0.2)", client, timeout=0.5, tab_id=7)
        self.assertEqual(result["code"], "script_timeout", result)
        self.assertIn("print or set result as you go", result["hint"])
        self.assertIn("do not replay the whole script", result["hint"])
        self.assertNotIn("Nothing was written", result["hint"], "a batch step may have written")
        self.assertNotIn("help(browser.parallel)", result["hint"])

        mixed = await script_runner.run_python(
            "tab.click('#a')\nwhile True:\n    browser.parallel([[{'action': 'text', 'tabId': 7}]]); time.sleep(0.2)",
            client, timeout=0.5, tab_id=7)
        self.assertEqual(mixed["code"], "script_timeout", mixed)
        self.assertNotIn("as you go", mixed["hint"], "a direct write keeps the general hint")

    async def test_skill_read_loop_reserves_a_whole_page_and_resumes_without_revisits(self):
        # #798: the previous skill said to print as you go. With one setup call, that still
        # leaves the last navigation without its read. Compare the packaged example as written.
        skill = ROOT.joinpath("src/kitsune/skill/SKILL.md").read_text(encoding="utf-8")
        loop = skill.split("## Scripts\n", 1)[1].split("```python\n", 1)[1].split("```", 1)[0]
        unguarded = "\n".join(line for line in loop.splitlines() if "browser.calls_left" not in line)
        urls = [f"/private/{i}" for i in range(80)]
        for script in (unguarded, loop):
            with self.subTest(guarded=script == loop):
                client = Client({"/api/query": {"items": []}, "/api/page-text": {"text": "🦊" * 500}})
                start = 0
                for end in (49, 80):
                    code = f"tab.query('a')\nurls = {urls!r}\nstart = {start}\n" + script
                    result = await script_runner.run_python(code, client, tab_id=7)
                    if script == unguarded and not start:
                        self.assertEqual(result["code"], "script_operation_limit", result)
                    else:
                        self.assertTrue(result["ok"], result)
                    self.assertNotIn("private", json.dumps(result))
                    self.assertNotIn("truncated", result)
                    rows = [json.loads(line) for line in result["output"].splitlines()]
                    self.assertEqual(rows, [[i + 1, "🦊" * 20] for i in range(start, end)])
                    start = rows[-1][0]
                visits = [args["json"]["url"] for _, route, args in client.calls if route == "/api/navigate"]
                self.assertEqual(visits, urls if script == loop else urls[:50] + urls[49:])
        # Not enough time to start even one page despite the full call budget.
        short = await script_runner.run_python("start, urls = 0, ['/p']\n" + loop, Client(), timeout=3, tab_id=7)
        self.assertEqual((short["ok"], short["operations"]), (True, []))

    async def test_skill_look_example_uses_compact_display_and_documents_default_ref_parsing(self):
        # #854: display-only compact=True example with explicit default-format guidance for [ref=...].
        skill = ROOT.joinpath("src/kitsune/skill/SKILL.md").read_text(encoding="utf-8")
        section = skill.split("\n## Look, act, verify\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("omit `compact`", section)
        self.assertIn("[ref=...]", section)
        look = section.split("```python\n", 1)[1].split("```", 1)[0]
        source = '- main "" [ref=e0]\n  - button "Save" [ref=e12]'
        client = Client({"/api/snapshot": {"snapshot": source}})
        display = await script_runner.run_python(look, client, tab_id=7)
        self.assertTrue(display["ok"], display)
        self.assertEqual(display["result"], 'e0 main ""\n  e12 button "Save"')
        default = await script_runner.run_python('result = tab.snapshot("main")', client, tab_id=7)
        self.assertTrue(default["ok"], default)
        self.assertEqual(default["result"], source)

    async def test_the_documented_batch_loop_ends_before_a_limit_and_the_next_script_goes_on_from_it(self):
        # #782: the loop of docs/python-api.md, run as it is written there. It stops itself, so the
        # script ends ok with its rows and where the next script goes on; no call is refused.
        loop = docs_block("**Bounded batches:**")

        class Site(Client):
            """A listing of 200 links; a detail page has none, and takes `pause` seconds to read."""
            url, text, pause = None, "page", 0

            def request(self, method, route, **kwargs):
                self.calls.append((method, route, kwargs))
                if route == "/api/navigate":
                    self.url = kwargs["json"]["url"]
                    return {"ok": True}
                if route == "/api/query":
                    listed = self.url == "https://example.com/listings"
                    return {"items": [{"href": "/p%d" % n} for n in range(200)] if listed else []}
                time.sleep(self.pause)
                return {"text": self.text}

        # A whole script: the two opening calls, then 49 pages at two calls each.
        site = Site()
        first = await script_runner.run_python(loop, site, tab_id=7)
        self.assertTrue(first.get("ok"), first)
        self.assertEqual((first["result"]["next"], first["result"]["of"], first["result"]["rows"]), (49, 200, ["page"] * 49))
        self.assertEqual(len(site.calls), 100)
        # The next script starts on the last page the first one read: it returns to the listing.
        second = await script_runner.run_python(loop.replace("start = 0", "start = 49"), site, tab_id=7)
        self.assertTrue(second.get("ok"), second)
        self.assertEqual((second["result"]["next"], second["result"]["of"], len(second["result"]["rows"])), (98, 200, 49))
        self.assertEqual(site.calls[102][2]["json"]["url"], "/p49")
        # A call limit that is nearer: no page is navigated to and then not read.
        site = Site()
        with patch.object(script_runner, "OPERATION_LIMIT", 7):
            calls = await script_runner.run_python(loop, site, tab_id=7)
        self.assertEqual((calls.get("ok"), calls["result"]), (True, {"next": 2, "of": 200, "rows": ["page"] * 2}))
        self.assertEqual(len(site.calls), 6)
        # A deadline that is nearer.
        site = Site()
        site.pause = 0.5
        seconds = await script_runner.run_python(loop, site, timeout=8, tab_id=7)
        self.assertTrue(seconds.get("ok"), seconds)
        self.assertEqual(seconds["result"]["next"], len(seconds["result"]["rows"]))
        self.assertTrue(0 < seconds["result"]["next"] < 49, seconds)
        # Rows that would fill the reply: the loop stops while the result is whole, so "next" is in it.
        for text in ("Home\n" * 100, "\u30da\u30fc\u30b8" * 200):
            site = Site()
            site.text = text
            full = await script_runner.run_python(loop, site, tab_id=7)
            self.assertEqual((full.get("ok"), "truncated" in full), (True, False), full)
            self.assertEqual(full["result"]["next"], len(full["result"]["rows"]))
            self.assertTrue(0 < full["result"]["next"] < 49, full["result"]["next"])

    async def scan_editor(self, *windows, timeout=30):
        # #799: run the documented loop. Each poll gets one frame; the last stays mounted.
        frames = iter(windows)
        client = Client({"/api/bounds": {"height": 200}, "/api/scroll": {"scrolled_by": 180},
                         "/api/markdown": lambda: next(frames, windows[-1])})
        code = "time.sleep = lambda seconds: None\n" + docs_block("**Collecting a numbered file.")
        ran = await script_runner.run_python(code, client, timeout=timeout, tab_id=7)
        self.assertTrue(ran.get("ok"), ran)
        self.assertNotIn("truncated", ran)
        return ran["result"], [route for _, route, _ in client.calls]

    async def test_documented_editor_scan_waits_for_new_numbers_and_reports_internal_gaps(self):
        # A pinned last line means below and the last number never change. The old viewport
        # persists for a poll after each scroll, even on the way back to the top.
        top = {"markdown": "  a\n\n  a\n", "editor": {"lines": 4, "partial": True, "runs": [[1, 3], [7, 1]]}}
        middle = {"markdown": "  a\n  a\n\n", "editor": {"lines": 4, "partial": True, "runs": [[3, 3], [7, 1]]}}
        bottom = {"markdown": "\n  a\n", "editor": {"lines": 3, "partial": True, "runs": [[5, 3]], "above": 4}}
        result, calls = await self.scan_editor(bottom, top, top, middle, middle, bottom)
        self.assertEqual(result, {"complete": True, "stop": "covered", "gaps": [],
                                  "lines": {"1": "  a", "2": "", "3": "  a", "4": "  a", "5": "", "6": "  a", "7": ""}})
        self.assertEqual((calls.count("/api/scroll"), calls.count("/api/markdown")), (3, 6))
        # Real CodeMirror can move three screens before the next line mounts (#799).
        buffered, _ = await self.scan_editor(*([top] * 7), middle, bottom)
        self.assertEqual(buffered, result)
        stalled, calls = await self.scan_editor(top, bottom)
        self.assertEqual((stalled["complete"], stalled["stop"], stalled["gaps"]), (False, "no progress", [[4, 4]]))
        self.assertEqual((calls.count("/api/scroll"), calls.count("/api/markdown")), (7, 12))

    async def test_documented_editor_scan_rejects_changes_uncertain_reads_and_budget_overruns(self):
        top = {"markdown": "abc\ndef", "editor": {"lines": 2, "partial": True, "runs": [[1, 2]], "below": 2}}
        for stop, frame in (
            ("changed", {**top, "markdown": "abc\nnew"}),  # same numbers: check before retrying
            ("changed", {"markdown": "new\nghi\njkl", "editor": {"lines": 3, "partial": True, "runs": [[2, 3]], "above": 1}}),
            ("changed", {"markdown": "abc\ndef\nghi", "editor": {"lines": 3}}),
            ("estimated", {**top, "editor": {**top["editor"], "estimated": True}}),
            ("truncated", {"markdown": "abc\ndef\nghi\njkl", "editor": {"lines": 4}, "truncated": True}),
            ("output budget", {"markdown": "abc\ndef\nghi\n" + "큰" * 6000, "editor": {"lines": 4}}),
        ):
            with self.subTest(stop=stop):
                result, calls = await self.scan_editor(top, frame)
                self.assertEqual(result, {"complete": False, "stop": stop, "gaps": [[3, 4]], "lines": {"1": "abc", "2": "def"}})
                self.assertEqual(len(calls), 5)
        with patch.object(script_runner, "OPERATION_LIMIT", 5):
            result, calls = await self.scan_editor(top)
        self.assertEqual((result["stop"], result["gaps"], len(calls)), ("budget", [[3, 4]], 5))
        result, calls = await self.scan_editor(top, timeout=1)
        self.assertEqual((result, calls), ({"complete": False, "stop": "budget", "gaps": None, "lines": {}}, []))

    async def test_what_a_limit_keeps_is_the_output_and_the_result_not_other_variables(self):
        # #782: what docs/python-api.md says is recoverable, at both limits.
        collect = ("rows = []\n{keep}"
                   "for page in range(10):\n"
                   "    rows.append(tab.text()){progress}\n"
                   "print('done', rows)")
        for limit, run in (("script_operation_limit", {}), ("script_timeout", {"timeout": 2})):
            pause = "; time.sleep(0.3)" if limit == "script_timeout" else ""
            with self.subTest(limit=limit), patch.object(script_runner, "OPERATION_LIMIT",
                                                         3 if limit == "script_operation_limit" else 100):
                def script(**parts):
                    return script_runner.run_python(collect.format(**parts), Client({"/api/page-text": {"text": "p"}}),
                                                    tab_id=7, **run)
                # Only printed after the loop: the rows are lost, and the hint says what to do.
                lost = await script(keep="", progress=pause)
                self.assertEqual((lost["code"], lost["output"]), (limit, ""), lost)
                self.assertNotIn("result", lost)
                self.assertIn("print or set result as you go", lost["hint"])
                self.assertIn("browser.calls_left and browser.seconds_left", lost["hint"])
                self.assertEqual(lost["hint"].count("browser.calls_left"), 1)
                self.assertIn("navigate + text costs 2 calls", lost["hint"])
                self.assertIn("next index", lost["hint"])
                self.assertIn("help(browser.parallel)", lost["hint"])
                # Printed as it goes: every row read is in the output.
                printed = await script(keep="", progress="; print(page)" + pause)
                self.assertEqual(printed["code"], limit, printed)
                self.assertTrue(printed["output"].startswith("0\n1\n"), printed)
                self.assertNotIn("done", printed["output"])
                # Publish the rows and advance only after a read completes (#798).
                kept = await script(keep="secret = 'unpublished'\nresult = {'next': 0, 'rows': rows}\n",
                                    progress="; result['next'] = page + 1" + pause)
                self.assertEqual(kept["code"], limit, kept)
                count = len(kept["operations"])
                self.assertGreater(count, 0)
                self.assertEqual(kept["result"], {"next": count, "rows": ["p"] * count})
                self.assertNotIn("unpublished", json.dumps(kept))
                self.assertEqual(kept["output"], "")
        # A deadline that passes while the script sleeps or computes reaches no browser call: the
        # worker is stopped, with what it printed and without its result.
        asleep = await script_runner.run_python(
            "result = ['kept?']\nprint('printed')\ntime.sleep(30)", Client(), timeout=0.3, tab_id=7)
        self.assertEqual((asleep["code"], asleep["output"]), ("script_timeout", "printed\n"), asleep)
        self.assertNotIn("result", asleep)
        # Asleep past the deadline and done within the 2 s before the worker is stopped: it ends ok.
        awake = await script_runner.run_python("result = [1]\ntab.text()\ntime.sleep(1)",
                                               Client({"/api/page-text": {"text": "p"}}), timeout=0.5, tab_id=7)
        self.assertEqual((awake.get("ok"), awake.get("result")), (True, [1]), awake)
        with patch.object(script_runner, "OPERATION_LIMIT", 3):
            # A browser call after the limit, here in finally: that call stops the script, without result.
            cleanup = await script_runner.run_python(
                "result = []\ntry:\n    for page in range(10):\n        result.append(tab.text())\n        print(page)\n"
                "finally:\n    tab.close()", Client({"/api/page-text": {"text": "p"}}), tab_id=7)
            self.assertEqual((cleanup["code"], cleanup["output"]), ("script_operation_limit", "0\n1\n2\n"), cleanup)
            self.assertNotIn("result", cleanup)
            # A result that is not JSON is dropped without a word.
            a_set = await script_runner.run_python("result = set()\nfor page in range(10):\n    result.add(tab.text())",
                                                   Client({"/api/page-text": {"text": "p"}}), tab_id=7)
            self.assertEqual((a_set["code"], a_set["error"]), ("script_operation_limit", "Script reached its 3 browser operations"))
            self.assertNotIn("result", a_set)
        # A stop that is not a limit, here a failed navigation: what was printed, and not result.
        pages = iter([{"ok": True}, {"ok": True}, {"error": "failed", "code": "navigation_failed"}])
        failed = await script_runner.run_python(
            "result = []\nfor page in range(5):\n    tab.navigate('/p%d' % page)\n    result.append(tab.text())\n    print(page)",
            Client({"/api/navigate": lambda: next(pages), "/api/page-text": {"text": "p"}}), tab_id=7)
        self.assertEqual((failed["code"], failed["output"]), ("script_operation_failed", "0\n1\n"), failed)
        self.assertNotIn("result", failed)

    async def test_write_limit_distinguishes_acknowledgement_from_unknown_without_replaying(self):
        class Delayed(Client):
            def request(self, method, route, **kwargs):
                reply = super().request(method, route, **kwargs)
                if route == '/api/click':
                    _wait_until_expired(kwargs['timeout'])
                    return {'error': 'timed out', 'code': 'timeout'}
                return reply

        client = Delayed()
        code = "tab.fill('#note', 'private text')\nprint('checkpoint')\ntab.click('#move')\ntab.click('#again')"
        result = await script_runner.run_python(code, client, tab_id=7, timeout=0.6)
        self.assertEqual(result['code'], 'script_timeout', result)
        self.assertEqual(result['progress'], {'last_ok': {'index': 0, 'route': '/api/fill', 'tab_id': 7},
                                              'unknown': {'index': 1, 'route': '/api/click', 'tab_id': 7}})
        self.assertEqual(result['output'], 'checkpoint\n')
        self.assertNotIn('private text', json.dumps(result))
        self.assertEqual([route for _, route, _ in client.calls], ['/api/fill', '/api/click'])

    async def test_documented_write_loop_reserves_the_verification_call(self):
        replies = iter([{'items': [{'tag': 'li'}]}, {'items': []}])
        client = Client({'/api/query': lambda: next(replies)})
        with patch.object(script_runner, 'OPERATION_LIMIT', 5):
            result = await script_runner.run_python(docs_block('**Checkpoint writes.'), client, tab_id=7)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['output'], 'removed from view: 17\n')
        self.assertEqual([route for _, route, _ in client.calls], ['/api/query', '/api/click', '/api/query'])
        self.assertNotIn('progress', result)

    async def test_a_limit_after_a_write_keeps_the_replay_warning(self):
        for write in ("tab.click('#a')", "browser.request('/api/find', {'load_more': True})"):
            with self.subTest(write=write), patch.object(script_runner, "OPERATION_LIMIT", 2):
                client = Client({"/api/page-text": {"text": "p"}})
                result = await script_runner.run_python(f"{write}\ntab.text()\ntab.click('#b')", client, tab_id=7)
                self.assertEqual(result["code"], "script_operation_limit")
                self.assertEqual(len(client.calls), 2)
                self.assertEqual(result['progress'], {'last_ok': {'index': 1, 'route': '/api/page-text', 'tab_id': 7},
                                                      'unknown': None})
                self.assertIn('browser.seconds_left', result['hint'])
                self.assertIn("do not replay the whole script", result["hint"])
                self.assertNotIn("browser.parallel", result["hint"])

        # A write stopped before dispatch was never sent, but this is not a read loop either.
        with patch.object(script_runner, "OPERATION_LIMIT", 1):
            client = Client({"/api/page-text": {"text": "p"}})
            result = await script_runner.run_python("tab.text(); tab.click('#send')", client, tab_id=7)
            self.assertEqual([route for _, route, _ in client.calls], ["/api/page-text"])
            self.assertIn("Nothing was written", result["hint"])
            self.assertNotIn("browser.parallel", result["hint"])

    async def test_large_internal_response_is_not_echoed_to_the_model(self):
        client = Client({"/api/page-text": {"text": "x" * script_runner.FRAME_LIMIT}})
        result = await script_runner.run_python("browser.tab(7).text()", client)
        self.assertEqual(result["code"], "script_response_limit")
        self.assertEqual(result["operations"][0]["status"], "ok")
        self.assertLess(len(json.dumps(result)), 2000)

    async def test_large_failed_operation_is_explicitly_truncated(self):
        client = Client({"/api/click": {"error": "failed", "code": "unknown_outcome", "snapshot": "x" * 20000}})
        result = await script_runner.run_python("browser.tab(7).click('#send')", client)
        self.assertEqual(result["code"], "script_operation_failed")
        self.assertEqual(result["failed_operation"], {"error": "failed", "code": "unknown_outcome", "truncated": True})
        self.assertLess(len(json.dumps(result)), 2000)

    async def test_cancellation_reaps_the_worker(self):
        client = Client({"/api/tabs": {"tabs": []}})
        spawn = asyncio.create_subprocess_exec
        processes = []

        async def record_process(*args, **kwargs):
            process = await spawn(*args, **kwargs)
            processes.append(process)
            return process

        with patch.object(script_runner.asyncio, "create_subprocess_exec", side_effect=record_process):
            task = asyncio.create_task(script_runner.run_python("browser.tabs()\nwhile True: pass", client))
            try:
                self.assertTrue(await asyncio.to_thread(client.called.wait, 5))
            finally:
                task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNotNone(processes[0].returncode)
        self.assertTrue(_exited(processes[0].pid))

    async def test_a_cancelled_script_sends_nothing_more_and_leaves_what_it_had_sent(self):
        # #775: the MCP client stopped waiting while a write was in flight.
        release = threading.Event()

        class SlowWrite(Client):
            def request(self, method, route, **kwargs):
                reply = super().request(method, route, **kwargs)
                if kwargs.get("json", {}).get("selector") == "#save":
                    release.wait(5)  # the page takes its time over this one
                return reply
        client = SlowWrite({"/api/click": {"ok": True}})
        records = []
        task = asyncio.create_task(script_runner.run_python(
            "print('draft filled')\ntab.fill('#name', 'Ada')\ntab.click('#save')\ntab.click('#delete')\nprint('done')",
            client, tab_id=7, timeout=30, on_abandon=records.append))
        for _ in range(100):  # until the slow write is in flight
            if len(client.calls) == 2:
                break
            await asyncio.sleep(0.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(records), 1)
        sent = records[0]["operations"]
        # What was sent, with the write in flight unknown; the output so far; nothing unsent is listed.
        self.assertEqual([(entry["route"], entry["status"]) for entry in sent], [("/api/fill", "ok"), ("/api/click", "unknown")])
        self.assertEqual(bytes(records[0]["output"]), b"draft filled\n")
        # The bridge answers the write later: its entry says so, and the script's next call was never sent.
        release.set()
        for _ in range(100):
            if sent[1]["status"] != "unknown":
                break
            await asyncio.sleep(0.05)
        self.assertEqual([entry["status"] for entry in sent], ["ok", "ok"])
        self.assertEqual([call[2]["json"]["selector"] for call in client.calls], ["#name", "#save"])
        # A write the bridge fails after the cancellation is failed, not unknown.
        release.clear()
        client = SlowWrite({"/api/click": {"error": "The tab closed", "code": "tab_closed"}})
        records.clear()
        task = asyncio.create_task(script_runner.run_python("tab.click('#save')", client, tab_id=7, on_abandon=records.append))
        for _ in range(100):
            if client.calls:
                break
            await asyncio.sleep(0.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        release.set()
        for _ in range(100):
            if records[0]["operations"][0]["status"] != "unknown":
                break
            await asyncio.sleep(0.05)
        self.assertEqual(records[0]["operations"][0]["status"], "failed")

    async def test_a_cancelled_script_does_not_call_a_write_failed_or_in_flight_when_it_cannot_know(self):
        # #775, from the review of #794. A script cancelled just before its own deadline: the wait
        # for the write in flight ends at that deadline, which is not the bridge's answer.
        release = threading.Event()

        class TimedOut(Client):
            def request(self, method, route, **kwargs):
                self.calls.append((method, route, kwargs))
                release.wait(5)
                return {"error": "timed out", "code": "timeout", "retryable": False}  # as BridgeClient.request does

        async def cancelled(code, client, **kwargs):
            records = []
            task = asyncio.create_task(script_runner.run_python(code, client, tab_id=7, on_abandon=records.append, **kwargs))
            for _ in range(100):
                if client.calls:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            release.set()
            await asyncio.sleep(0.3)
            return records[0]["operations"]

        self.assertEqual([entry["status"] for entry in await cancelled("tab.click('#save')", TimedOut())], ["unknown"])

        # A call the bridge refused until the user allows its tool, cancelled while the user is
        # asked: it was not sent again, so it is not in flight.
        async def approve(tool):
            await asyncio.sleep(30)

        refused = Client({"/api/click": {"error": "browser_click needs your approval", "code": "needs_user",
                                        "state": {"detail": "tool_approval", "tool": "browser_click"}}})
        sent = await cancelled("tab.click('#save')", refused, approve=approve)
        self.assertEqual(([entry["status"] for entry in sent], len(refused.calls)), (["failed"], 1))

    async def test_a_script_reads_the_previous_scripts_reply(self):
        # #775: for a reply that never arrived at a client that stopped waiting.
        first = await script_runner.run_python("result = browser.last_script", Client())
        self.assertEqual((first["ok"], "result" in first), (True, False), "None when there was no script before")
        previous = {"ok": True, "result": ["row 1"], "output": "", "operations": [{"route": "/api/click", "status": "ok"}],
                    "seconds_ago": 12}
        second = await script_runner.run_python("result = browser.last_script", Client(), last_script=previous)
        self.assertEqual(second["result"], previous)
        shown = await script_runner.run_python("help(type(browser).last_script)", Client())
        self.assertIn("For a call whose reply never arrived, because the MCP client stopped waiting",
                      " ".join(shown["output"].split()))

    async def test_raw_stdout_is_a_protocol_error_not_a_fake_success(self):
        result = await script_runner.run_python("import os; os.write(1, b'not-json\\n')", Client())
        self.assertEqual(result["code"], "script_protocol_error")

    async def test_invalid_inputs_do_not_start_a_worker(self):
        with patch.object(script_runner.asyncio, "create_subprocess_exec") as spawn:
            for code, timeout in [("", 30), (" " * 4, 30), ("x" * 64001, 30), ("pass", 0),
                                  ("pass", float("nan")), ("pass", 121), ("pass", True)]:
                with self.subTest(timeout=timeout):
                    self.assertEqual((await script_runner.run_python(code, Client(), timeout=timeout))["code"],
                                     "invalid_argument")
        spawn.assert_not_called()


class DirectRenderingTests(unittest.TestCase):
    """#682: the MCP host notes which tabs a direct navigate or new tab left rendering."""

    def setUp(self):
        tools.rendering_tabs.clear()
        self.addCleanup(tools.rendering_tabs.clear)

    def test_navigate_and_new_tab_note_it_and_a_direct_wait_drops_it(self):
        rendering = {"ok": True, "rendering": True, "placeholder": "Loading..."}
        with patch.object(tools, "_post", return_value=rendering):
            tools.browser_navigate("https://a.test/", tab_id=7)
        self.assertEqual(tools.rendering_tabs, {7})
        with patch.object(tools, "_post", return_value={"ok": True}):
            tools.browser_navigate("https://a.test/", tab_id=7)
        self.assertEqual(tools.rendering_tabs, set(), "a rendered page drops it")
        with patch.object(tools, "_post", return_value={**rendering, "tabId": 9}), \
             patch.object(tools, "_get", return_value={"tabs": []}), \
             patch.object(playwright_tools, "_current_tab", None):
            playwright_tools.browser_tabs("new", url="https://a.test/")
            self.assertEqual(tools.rendering_tabs, {9})
            tools.rendering_tabs.clear()
            tools.browser_tabs("new", url="https://b.test/", wait=True)
        self.assertEqual(tools.rendering_tabs, {9})
        with patch.object(tools, "_post", return_value={"ok": True}):
            tools.browser_wait_for(time=0, tab_id=9)
            self.assertEqual(tools.rendering_tabs, {9}, "a sleep is not a wait for the page")
            tools.browser_wait_for(content=True, tab_id=9)
        self.assertEqual(tools.rendering_tabs, set())


if __name__ == "__main__":
    unittest.main()
