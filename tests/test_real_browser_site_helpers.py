"""Site helpers (#743) over an actual stdio MCP client and the isolated Zen/Firefox fixture.

The fixture is reached as docs.localhost, which the browser resolves to the loopback address, so
its helper is the parent domain's, localhost.py, in the class bridge's KITSUNE_HOME.
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import shutil
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import real_browser_harness as harness


class _Shop(BaseHTTPRequestHandler):
    def do_GET(self):
        data = b"<!doctype html><title>Shop</title><h1>Green tea</h1><p class=price>4.50</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


HELPER = '''"""Helpers for the fixture shop."""


def heading(tab):
    return tab.query("h1", fields=["text"])[0]["text"]
'''


class RealBrowserSiteHelperTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Shop)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()
        cls.url = cls.site.origin.replace("127.0.0.1", "docs.localhost") + "/"
        cls.helpers = Path(cls.bridge.env["KITSUNE_HOME"], "helpers")

    def setUp(self):
        self.addCleanup(shutil.rmtree, self.helpers, ignore_errors=True)

    async def scenario(self, run, **env):
        env = {**self.bridge.env, "KITSUNE_SCRIPTING": "1", "KITSUNE_OWNER_ID": "site-helpers", **env}
        params = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"], env=env)
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()

            async def script(code):
                reply = await session.call_tool("browser_run_python", {"code": code})
                return json.loads(reply.content[-1].text)

            opened = await script(f"result = browser.new_tab({self.url!r}).id")
            self.assertTrue(opened["ok"], opened)
            self.addCleanup(self.call, "/api/close-tab", {"tabId": opened["result"]})
            await run(script, opened)

    def run_scenario(self, run, **env):
        asyncio.run(asyncio.wait_for(self.scenario(run, **env), 60))

    def test_a_saved_helper_is_named_once_and_loaded_fresh_by_each_script(self):
        async def run(script, opened):
            tab_id = opened["result"]
            # No helpers directory: the result is as before.
            self.assertNotIn("helpers", opened)
            self.helpers.mkdir()
            (self.helpers / "localhost.py").write_text(HELPER, encoding="utf-8")
            (self.helpers / "localhost.md").write_text("Prices are in .price.", encoding="utf-8")
            first = await script(f"result = helpers.localhost.heading(browser.tab({tab_id}))")
            self.assertEqual(first["result"], "Green tea", first)
            self.assertRegex(first["helpers"], r"^localhost \(heading; notes localhost\.md; modified "
                                               r"\d{4}-\d\d-\d\d\) -> help\(helpers\.localhost\)$")
            # The script's own tab is the one it used; the same domain is not named again.
            (self.helpers / "localhost.py").write_text(
                HELPER + '\n\ndef price(tab):\n    return tab.query(".price", fields=["text"])[0]["text"]\n',
                encoding="utf-8")
            second = await script(f"result = helpers.localhost.price(browser.tab({tab_id}))")
            self.assertEqual(second["result"], "4.50", second)
            self.assertNotIn("helpers", second)
        self.run_scenario(run)

    def test_a_helper_that_fails_to_import_names_its_file_and_other_scripts_run(self):
        async def run(script, opened):
            self.helpers.mkdir()
            (self.helpers / "localhost.py").write_text("raise RuntimeError('site changed')\n", encoding="utf-8")
            # A tab the script opens counts for the hint too.
            plain = await script(f"t = browser.new_tab({self.url!r})\nprint(t.id)\n"
                                 "result = t.query('h1', fields=['text'])[0]['text']")
            self.addCleanup(self.call, "/api/close-tab", {"tabId": int(plain["output"])})
            self.assertEqual(plain["result"], "Green tea", plain)
            self.assertTrue(plain["helpers"].startswith("localhost (modified "), plain)  # named; not loaded
            failed = await script("helpers.localhost")
            self.assertEqual(failed["code"], "script_error", failed)
            self.assertIn(f"Site helper {self.helpers / 'localhost.py'} failed to import at line 1: "
                          "RuntimeError: site changed", failed["output"])
        self.run_scenario(run)

    def test_zero_turns_off_loading_and_the_hint(self):
        async def run(script, opened):
            self.helpers.mkdir()
            (self.helpers / "localhost.py").write_text(HELPER, encoding="utf-8")
            off = await script(f"browser.tab({opened['result']}).info()\nhelpers.localhost")
            self.assertIn("Site helpers are off (KITSUNE_HELPERS=0)", off["output"])
            self.assertNotIn("helpers", off)
        self.run_scenario(run, KITSUNE_HELPERS="0")


if __name__ == "__main__":
    import unittest

    unittest.main()
