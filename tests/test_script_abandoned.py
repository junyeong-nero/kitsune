"""Issue #775 over real MCP protocol calls, with only the bridge transport mocked: a client that
stops waiting for browser_run_python before the script's deadline.

A client's request timeout is its own. One that cancels the call when it times out (the TypeScript
SDK does) stops the script: nothing more is sent, and the next script's reply says what had been.
One that only stops waiting (the Python SDK does) lets the script run to its end and drops the
reply: a script that starts meanwhile is told that it is still running, and one that starts after
it has ended reads its reply as browser.last_script. A client that asks for progress is sent it
while a script runs.
"""
import json
import os
import subprocess
import sys
import unittest

PROBE = '''
import asyncio, json, threading
from datetime import timedelta
from unittest.mock import patch
import mcp.types as types
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_connected_server_and_client_session
from kitsune import server

server.ELICITATION_PROGRESS_SECONDS = 0.2
release = {"#save": threading.Event(), "#publish": threading.Event()}
sent = []

def request(method, route, **kwargs):
    selector = (kwargs.get("json") or {}).get("selector")
    sent.append(selector or route)
    if route == "/api/tabs":
        return {"tabs": [{"id": 7}]}
    if selector in release:
        release[selector].wait(10)  # the page takes longer over this write than the client waits
    return {"ok": True}

async def run(session, code, **kwargs):
    reply = await session.call_tool("browser_run_python", {"code": "tab = browser.tab(7)\\n" + code}, **kwargs)
    return json.loads(reply.content[0].text)

async def lost(session, code, seconds=1, cancel=True):
    """A call the client stops waiting for; with cancel, as the TypeScript SDK does when a request times out."""
    try:
        await run(session, code, read_timeout_seconds=timedelta(seconds=seconds))
    except McpError as error:
        message = error.error.message
    if cancel:
        await session.send_notification(types.ClientNotification(types.CancelledNotification(
            params=types.CancelledNotificationParams(requestId=session._request_id - 1, reason="Request timed out"))))
        await asyncio.sleep(0.5)
    return message

async def main():
    out = {}
    loop = asyncio.get_running_loop()
    with patch.object(server._client, "request", side_effect=request):
        async with create_connected_server_and_client_session(server.mcp) as session:
            out["first_last_script"] = await run(session, "result = browser.last_script")
            out["client_error"] = await lost(
                session, "print('filled')\\ntab.fill('#name', 'Ada')\\ntab.click('#save')\\ntab.click('#delete')\\nprint('done')")
            out["sent_when_cancelled"] = list(sent)
            # The next script starts while the write is in flight; the page answers it while this one runs.
            loop.call_later(0.5, release["#save"].set)
            out["while_in_flight"] = await run(session, "result = browser.last_script\\ntime.sleep(1.5)")
            out["after"] = await run(session, "result = browser.last_script")
            out["sent"] = list(sent)

            # A client that stops waiting and does not cancel: the script runs to its end.
            out["silent_error"] = await lost(
                session, "tab.click('#next')\\ntime.sleep(2)\\nprint('collected rows')\\nresult = ['row 1']", 0.5, cancel=False)
            out["while_running"] = await run(session, "result = browser.last_script")
            out["waited"] = await run(session, "time.sleep(3)")  # how an agent waits; it ends after the lost one
            out["after_silent"] = await run(session, "result = browser.last_script")
            out["then"] = await run(session, "result = browser.last_script")

            # Two cancelled in a row, as when the agent runs the lost script again.
            await lost(session, "print('A')\\ntab.fill('#title', 'Draft')\\ntab.click('#publish')")
            await lost(session, "print('B')\\ntab.click('#publish')")
            release["#publish"].set()
            await asyncio.sleep(0.3)
            out["after_two"] = await run(session, "pass")

            # A client that asks for progress is sent it while a script runs.
            progress = []
            async def note(done, total, message):
                progress.append((done, message))
            await run(session, "time.sleep(1)", progress_callback=note)
            out["progress"] = progress
            quick = []
            async def note_quick(done, total, message):
                quick.append(message)
            await run(session, "pass", progress_callback=note_quick)
            out["quick_progress"] = quick
            out["sent_at_the_end"] = list(sent)

            # A script that could not be started at all.
            with patch("asyncio.create_subprocess_exec", side_effect=OSError(24, "Too many open files")):
                failed = await session.call_tool("browser_run_python", {"code": "result = 1"}, progress_callback=note_quick)
            out["start_error"] = [failed.isError, failed.content[0].text]
            out["after_start_error"] = await run(session, "result = browser.last_script")
    return out
print(json.dumps(asyncio.run(main())))
'''

HINT = ("The client stopped waiting for your previous browser_run_python call (its MCP request timed out or was "
        "cancelled), so that script was stopped and its reply never arrived. operations lists every call it had sent; "
        "nothing after them was sent.{unknown}{earlier} Do not replay that script: check the page, then run only what is "
        "left. Keep a script's timeout below the client's own request timeout.")
UNKNOWN = " The one marked unknown was in flight and may have taken effect."


class AbandonedScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = {**os.environ, "KITSUNE_SCRIPTING": "1", "KITSUNE_HELPERS": "0"}
        reply = subprocess.run([sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, timeout=120)
        assert reply.returncode == 0, reply.stderr[-3000:]
        cls.out = json.loads(reply.stdout.splitlines()[-1])

    def test_a_cancelled_script_sends_nothing_more_and_the_next_reply_says_what_it_had_sent(self):
        out = self.out
        self.assertIn("Timed out", out["client_error"])
        # The write in flight was sent; the one after it never is, also once the page answers.
        self.assertEqual(out["sent_when_cancelled"][-2:], ["#name", "#save"])
        self.assertNotIn("#delete", out["sent"])
        # What the script that started while the write was in flight read at its start.
        read = out["while_in_flight"]["result"]
        self.assertEqual((read["ok"], read["code"]), (False, "client_cancelled"))
        self.assertEqual(read["operations"], [{"route": "/api/fill", "status": "ok", "tab_id": 7},
                                              {"route": "/api/click", "status": "unknown", "tab_id": 7}])
        self.assertEqual(read["output"], "filled\n")
        self.assertLess(read["seconds_ago"], 30)
        self.assertEqual(read["hint"], HINT.format(unknown=UNKNOWN, earlier=""))
        # Its reply carries the record as it is when the script ends: the page has answered the write.
        previous = out["while_in_flight"]["previous_script"]
        self.assertEqual([entry["status"] for entry in previous["operations"]], ["ok", "ok"])
        self.assertEqual(previous["hint"], HINT.format(unknown="", earlier=""))
        self.assertEqual({**previous, "operations": 0, "hint": 0, "seconds_ago": 0},
                         {**read, "operations": 0, "hint": 0, "seconds_ago": 0})
        self.assertTrue(out["while_in_flight"]["ok"])

    def test_the_record_is_given_once_and_then_the_previous_reply_is_the_last_script(self):
        out = self.out
        self.assertNotIn("previous_script", out["first_last_script"])
        self.assertNotIn("result", out["first_last_script"], "None before any script")
        self.assertNotIn("previous_script", out["after"])
        last = out["after"]["result"]
        # The reply of the script before, which had read the cancelled one's record.
        self.assertEqual((last["ok"], last["result"]["code"], "previous_script" in last), (True, "client_cancelled", False))
        self.assertIn("seconds_ago", last)

    def test_a_script_whose_client_only_stopped_waiting_runs_to_its_end_and_its_reply_can_be_read(self):
        out = self.out
        self.assertIn("Timed out", out["silent_error"])
        self.assertIn("#next", out["sent_at_the_end"])
        self.assertNotIn("#delete", out["sent_at_the_end"])
        # While it runs, a script is told so, and not the reply of the script before it.
        running = out["while_running"]["result"]
        self.assertEqual((running["ok"], running["code"]), (False, "script_running"), running)
        self.assertIn("is still running: the client stopped waiting for it and did not cancel it", running["hint"])
        self.assertIn("Do not repeat its work.", running["hint"])
        self.assertNotIn("previous_script", out["while_running"], "the server cannot tell that the reply was dropped")
        # After it has ended its reply is the last script, though another script ended after it:
        # the script the agent waited in must not take its place.
        self.assertTrue(out["waited"]["ok"])
        lost = out["after_silent"]["result"]
        self.assertEqual((lost["ok"], lost["result"], lost["output"]), (True, ["row 1"], "collected rows\n"), lost)
        self.assertEqual(lost["operations"], [{"route": "/api/click", "status": "ok", "tab_id": 7}])
        self.assertLess(lost["seconds_ago"], 30)
        # Once: then it is the script that ended last again.
        self.assertEqual(out["then"]["result"]["result"], lost | {"seconds_ago": out["then"]["result"]["result"]["seconds_ago"]})

    def test_scripts_cancelled_one_after_another_are_all_in_the_next_reply(self):
        previous = self.out["after_two"]["previous_script"]
        self.assertEqual((previous["output"], previous["operations"]),
                         ("B\n", [{"route": "/api/click", "status": "ok", "tab_id": 7}]))
        self.assertEqual(previous["hint"], HINT.format(
            unknown="", earlier=" earlier lists the scripts it stopped waiting for before that one, oldest first."))
        self.assertEqual(len(previous["earlier"]), 1)
        first = previous["earlier"][0]
        self.assertEqual((first["code"], first["output"], "hint" in first), ("client_cancelled", "A\n", False))
        self.assertEqual(first["operations"], [{"route": "/api/fill", "status": "ok", "tab_id": 7},
                                               {"route": "/api/click", "status": "ok", "tab_id": 7}])
        self.assertEqual(self.out["sent_at_the_end"].count("#publish"), 2)

    def test_a_client_that_asks_for_progress_is_sent_it_while_a_script_runs(self):
        progress = self.out["progress"]
        self.assertGreaterEqual(len(progress), 2)
        self.assertEqual({message for _, message in progress}, {"The script is running"})
        self.assertEqual([value for value, _ in progress], list(range(1, len(progress) + 1)))
        self.assertEqual(self.out["quick_progress"], [])

    def test_a_script_that_cannot_start_fails_with_its_own_error_and_is_not_taken_for_running(self):
        failed, text = self.out["start_error"]
        self.assertTrue(failed)
        self.assertEqual(text, "Error executing tool browser_run_python: [Errno 24] Too many open files")
        self.assertNotEqual(self.out["after_start_error"]["result"].get("code"), "script_running")


if __name__ == "__main__":
    unittest.main()
