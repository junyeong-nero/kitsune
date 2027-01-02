"""Downloads an action starts, in a real browser (#746).

Opt-in and built on tests/real_browser_harness.py, which documents how to run it; the harness's
profile saves downloads to its temporary directory without asking. Before #746 a click on a link
with a download attribute, or on a button whose page answers with Content-Disposition: attachment,
returned no_visible_change and nothing else, though the file was saved. Such an action now adds
downloads [{id, filename, state}] to its result, on the agent's own tab only, and a script's result
lists them with the operation that started them. A download the user's tab starts meanwhile, from the
page the agent's tab shows too, is not the action's.
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
import sys
import threading
import time
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from kitsune.task_modes import USER_TABS_HEADER
import real_browser_harness as harness
from test_real_browser_user_tab_reads import USER_CLOSES_TAB, USER_OPENS_TAB

PAGE = """<!doctype html><meta charset="utf-8"><title>reports</title>
<a id="save" href="/report.txt" download="report.txt">Save report</a>
<button id="export" onclick="location.href = '/export'">Export</button>
<button id="rename" onclick="document.title = 'renamed'">Rename</button>
<button id="slow" onclick="fetch('/slow')">Refresh</button>"""
# The user's page at /twin downloads once the agent's slow click is running. The agent's tab then
# shows /twin too (the plain page), so the download's referrer is the agent tab's URL as well.
USER_PAGE = """<!doctype html><meta charset="utf-8"><title>user reports</title>
<script>fetch('/user-go').then(() => { location.href = '/export?user'; });</script>"""
STATES = ("in_progress", "complete")
TWIN_SERVED = threading.Event()
SLOW_STARTED = threading.Event()
USER_EXPORTED = threading.Event()


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/report.txt":
            self.reply(b"quarterly report\n", "text/plain")
        elif path == "/export":
            if self.path.endswith("?user"):
                USER_EXPORTED.set()
            self.reply(b"id,total\n1,2\n", "text/csv", attachment="export.csv")
        elif path == "/twin" and not TWIN_SERVED.is_set():
            TWIN_SERVED.set()
            self.reply(USER_PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/user-go":
            SLOW_STARTED.wait(10)
            self.reply(b"go", "text/plain")
        elif path == "/slow":
            SLOW_STARTED.set()
            USER_EXPORTED.wait(5)
            time.sleep(0.5)
            self.reply(b"done", "text/plain")
        else:
            self.reply(PAGE.encode(), "text/html; charset=utf-8")

    def reply(self, data, content_type, attachment=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class RealBrowserDownloadTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Site)
        cls.addClassCleanup(cls.site.stop)
        cls.other_site = harness.FixtureServer(_Site)
        cls.addClassCleanup(cls.other_site.stop)
        super().setUpClass()

    def parent(self, script, *args):
        debugger = harness.RemoteDebugger(self.browser.rdp_port)
        try:
            return debugger.evaluate_in_parent(script % tuple(json.dumps(a) for a in args))
        finally:
            debugger.close()

    def assert_download(self, result, filename):
        downloads = result.get("downloads")
        self.assertIsInstance(downloads, list, result)
        self.assertEqual(len(downloads), 1, result)
        download = downloads[0]
        self.assertEqual(set(download), {"id", "filename", "state"}, result)
        self.assertIsInstance(download["id"], int, result)
        # The name the file was saved as: no directory and no URL.
        self.assertRegex(download["filename"], rf"^{filename.split('.')[0]}(\(\d+\))?\.{filename.split('.')[1]}$")
        self.assertIn(download["state"], STATES, result)
        return download

    def saved(self, name):
        deadline = time.monotonic() + 10
        while not (self.browser.downloads / name).exists():
            self.assertLess(time.monotonic(), deadline, f"{name} was not saved to the profile's download directory")
            time.sleep(0.1)

    def test_a_download_link_and_an_attachment_are_reported_and_a_plain_click_is_unchanged(self):
        # Each tab shows its own URL: a referrer another tab's page matches is not attributed.
        tab = self.open_tab(self.site.origin + "/page?link")
        link = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#save"}))
        download = self.assert_download(link, "report.txt")
        self.saved(download["filename"])

        tab = self.open_tab(self.site.origin + "/page?button")
        button = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#export"}))
        download = self.assert_download(button, "export.csv")
        self.saved(download["filename"])
        self.assertNotIn("navigated", button)

        # A navigation to an attachment has no referrer: the tab's own request for it is the evidence.
        tab = self.open_tab(self.site.origin + "/page?navigate")
        navigated = self.assert_ok(self.call("/api/navigate", {"tabId": tab, "url": self.other_site.origin + "/export"}))
        self.assert_download(navigated, "export.csv")

        tab = self.open_tab(self.site.origin + "/page?plain")
        plain = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#rename"}))
        self.assertNotIn("downloads", plain)
        self.assertLessEqual({"ok", "tag", "text", "snapshot", "snapshot_delta", "title", "target_ref"}, set(plain), plain)

    def test_a_download_the_users_tab_starts_during_an_agent_action_is_not_reported(self):
        for event in (TWIN_SERVED, SLOW_STARTED, USER_EXPORTED):
            event.clear()
        url = self.site.origin + "/twin"
        self.parent(USER_OPENS_TAB, url, False)
        self.addCleanup(self.parent, USER_CLOSES_TAB, url)
        deadline = time.monotonic() + 15
        while not TWIN_SERVED.is_set():
            self.assertLess(time.monotonic(), deadline, "the user's tab did not load")
            time.sleep(0.05)
        tab = self.open_tab(url)
        result = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#slow"}))
        self.assertTrue(USER_EXPORTED.is_set(), "the user's download did not start during the click")
        self.saved("export.csv")
        self.assertNotIn("downloads", result)

    def test_a_users_tab_does_not_report_its_downloads(self):
        url = self.site.origin + "/page?user"
        self.parent(USER_OPENS_TAB, url, False)
        self.addCleanup(self.parent, USER_CLOSES_TAB, url)
        deadline = time.monotonic() + 15
        while not (tab := next((t for t in self.call("/api/tabs")["tabs"]
                                if t["url"] == url and t["title"] == "reports"), None)):
            self.assertLess(time.monotonic(), deadline, "the user's tab did not load")
            time.sleep(0.1)
        headers = {**self.bridge.auth(), USER_TABS_HEADER: "writable", "Content-Type": "application/json"}
        status, _, text = harness._request(self.bridge.http_port, "POST", "/api/click", headers, self.bridge.host,
                                           json.dumps({"tabId": tab["id"], "selector": "#save"}), timeout=90)
        self.assertEqual(status, 200, text)
        result = self.assert_ok(json.loads(text))
        self.assertNotIn("downloads", result)

    def clicks_at_once(self, *targets):
        results = [None] * len(targets)

        def click(index, tab, selector):
            results[index] = self.call("/api/click", {"tabId": tab, "selector": selector})

        threads = [threading.Thread(target=click, args=(i, *target)) for i, target in enumerate(targets)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(90)
        return [self.assert_ok(result) for result in results]

    def test_concurrent_actions_report_a_download_only_where_its_referrer_tells_them_apart(self):
        first = self.open_tab(self.site.origin + "/page?first")
        second = self.open_tab(self.site.origin + "/page?second")
        for result in self.clicks_at_once((first, "#save"), (second, "#export")):
            self.assertEqual(len(result.get("downloads", [])), 1, result)
        # The same document URL in both tabs: either could have started each download.
        first = self.open_tab(self.site.origin + "/page")
        second = self.open_tab(self.site.origin + "/page")
        for result in self.clicks_at_once((first, "#save"), (second, "#save")):
            self.assertNotIn("downloads", result)

    def test_a_script_lists_the_downloads_its_actions_started(self):
        async def scenario():
            env = {**self.bridge.env, "KITSUNE_SCRIPTING": "1", "KITSUNE_OWNER_ID": "downloads"}
            params = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"], env=env)
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                opened = await session.call_tool("browser_tabs", {"action": "new", "url": self.site.origin + "/page?script"})
                self.assertFalse(opened.isError, opened)

                async def python(code):
                    reply = await session.call_tool("browser_run_python", {"code": code})
                    self.assertFalse(reply.isError, reply)
                    return json.loads(reply.content[0].text)

                saved = await python("r = tab.click('#export')\nprint(r['downloads'][0]['filename'])\n"
                                     "tab.click('#rename')")
                self.assertRegex(saved["output"], r"^export(\(\d+\))?\.csv\n$")
                self.assertEqual((saved["operations"]["status"], saved["operations"]["routes"]),
                                 ("ok", ["/api/click", "/api/click"]))
                self.assertEqual(len(saved["downloads"]), 1, saved)
                self.assertEqual(saved["downloads"][0]["operation"], 0)
                self.assert_download({"downloads": [{k: v for k, v in saved["downloads"][0].items()
                                                     if k != "operation"}]}, "export.csv")
                plain = await python("tab.click('#rename')")
                self.assertNotIn("downloads", plain)
                self.assertNotIn("downloads", plain["result"])
                tab_id = (await python("result = tab.id"))["result"]
                await python(f"browser.tab({tab_id}).close()")
        asyncio.run(asyncio.wait_for(scenario(), 90))


if __name__ == "__main__":
    unittest.main()
