"""navigate and a waiting new tab say when a loaded page still renders, in a real browser (issue #631).

Opt-in and built on tests/real_browser_harness.py, which documents how to run it.
Since #601 both return once the DOM is parsed, so a client-rendered page may show nothing yet or
a "Loading..." placeholder. The result says so with rendering, and the wait it names finds the content.
In a script the warning comes at the first read after the navigation, unless a wait_for comes first (#651).
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
import sys
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from kitsune import script_runner
import real_browser_harness as harness

PAGES = {
    # Like PipeCRM's detail pages: a placeholder until a client fetch returns.
    "/loading": """<!doctype html><title>Deal</title><nav>PipeCRM Deals Contacts</nav>
<div id="root"><div>Loading...</div></div>
<script>setTimeout(() => { root.innerHTML = '<h1>Radiant Solar</h1><p>OPEN</p>' }, 2500)</script>""",
    # Like a React SPA: an empty root until its bundle renders.
    "/empty": """<!doctype html><title>Flights</title><div id="root"></div>
<script>setTimeout(() => { root.innerHTML = '<h1>Flight search</h1>' }, 2500)</script>""",
    # #651: PipeCRM's deal page, rendered 800 ms after its DOM.
    "/deal": """<!doctype html><title>Deal</title><div id="root"><div>Loading...</div></div>
<script>setTimeout(() => { root.innerHTML = '<h1>Deal Info</h1><p>$97,700</p>' }, 800)</script>""",
    # #652: the flight-search start page, empty for 800 ms.
    "/flights": """<!doctype html><title>Flights</title><div id="root"></div>
<script>setTimeout(() => { root.innerHTML = '<h1>Flights</h1><p>Explore the world</p>' }, 800)</script>""",
    # #683: the vault list, rendered 600 ms after its DOM.
    "/vault": """<!doctype html><title>Vault</title><div id="root"><div>Loading...</div></div>
<script>setTimeout(() => { root.innerHTML = '<h1>Vault</h1><p>Visa Platinum</p>' }, 600)</script>""",
    # #681: the issue's search, whose results replace "Loading..." 1500 ms (fast: 300 ms) after the click.
    "/search": """<!doctype html><title>Search</title><button id="s" onclick="run()">Search</button>
<button id="noop">Filters</button><div id="out"></div>
<script>function run() { out.textContent = 'Loading...';
  setTimeout(() => { out.innerHTML = '<p>12 results</p><button>Air Seoul $186</button>' }, 1500) }</script>""",
    "/search-fast": """<!doctype html><title>Search</title><button id="s" onclick="run()">Search</button><div id="out"></div>
<script>function run() { out.textContent = 'Loading...';
  setTimeout(() => { out.innerHTML = '<p>12 results</p>' }, 300) }</script>""",
    # A widget that shows "Loading..." for good, and a page with no content at all.
    "/stuck": """<!doctype html><title>Stuck</title><div>Loading...</div>
<button id="s" onclick="out.textContent = 'Saved'">Save</button><p id="out"></p>""",
    "/blank": """<!doctype html><title>Blank</title><div id="s" style="width: 80px; height: 80px"></div>""",
    "/busy": """<!doctype html><title>Vault</title><h1>Vault</h1><section aria-busy="true">Items</section>""",
    "/plain": "<!doctype html><title>Plain</title><h1>Plain page</h1>",
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        page = PAGES.get(self.path)
        if page is None:
            self.send_error(404)
            return
        data = page.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class _SuiteBridge:
    """The script host's bridge client (script_runner.run_python), over the suite's own bridge."""

    def __init__(self, call):
        self.call = call

    def request(self, method, route, *, json=None, **_):
        return self.call(route, json)


class RealBrowserRenderingTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(Handler)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def test_navigate_to_a_page_showing_loading_says_so_and_its_wait_finds_the_content(self):
        tab = self.open_tab(f"{self.site.origin}/plain")
        result = self.assert_ok(self.call("/api/navigate", {"tabId": tab, "url": f"{self.site.origin}/loading"}))
        self.assertEqual((result.get("rendering"), result.get("placeholder")), (True, "Loading..."), result)
        self.assertIn('browser_wait_for(text_gone="Loading..."), or tab.wait_for(text_gone="Loading...")',
                      result["rendering_hint"])
        waited = self.call("/api/wait-for-text", {"tabId": tab, "text_gone": "Loading...", "timeout": 10000})
        self.assertIs(waited.get("ok"), True, waited)
        self.assertIn("Radiant Solar", self.call("/api/page-text", {"tabId": tab})["text"])

    def test_a_new_tab_on_an_empty_root_says_so(self):
        result = self.call("/api/new-tab", {"url": f"{self.site.origin}/empty", "wait": True})
        self.addCleanup(self.call, "/api/close-tab", {"tabId": result.get("tabId")})
        self.assertIs(result.get("rendering"), True, result)
        self.assertNotIn("placeholder", result)
        self.assertIn("browser_wait_for(content=true), or tab.wait_for(content=True) in a script",
                      result["rendering_hint"])
        # #652: the wait it names needs no text of the page.
        waited = self.call("/api/wait-for-text", {"tabId": result["tabId"], "content": True, "timeout": 10000})
        self.assertEqual((waited.get("ok"), waited.get("content")), (True, True), waited)
        self.assertIn("Flight search", self.call("/api/page-text", {"tabId": result["tabId"]})["text"])

    def test_browser_tabs_names_the_content_wait_on_both_mcp_surfaces(self):
        # #667: the code-first surface has no browser_wait_for tool; its next call is a script.
        async def new_tab_hint(scripting):
            env = {**self.bridge.env, "KITSUNE_SCRIPTING": scripting, "KITSUNE_OWNER_ID": f"rendering-{scripting}"}
            params = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"], env=env)
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                opened = await session.call_tool("browser_tabs", {"action": "new", "url": f"{self.site.origin}/empty"})
                await session.call_tool("browser_tabs", {"action": "close"})
                self.assertFalse(opened.isError, opened)
                return json.loads(opened.content[0].text).get("rendering_hint")

        for scripting, wait in (("1", "tab.wait_for(content=True)"), ("0", "browser_wait_for(content=true)")):
            with self.subTest(scripting=scripting):
                hint = asyncio.run(asyncio.wait_for(new_tab_hint(scripting), 60))
                self.assertIn(wait, hint or "")

    def test_a_script_after_browser_tabs_new_is_warned_at_its_first_read_unless_it_waits(self):
        # #682: the direct call's rendering state reaches the next script, whose own output warns.
        async def scripts():
            env = {**self.bridge.env, "KITSUNE_SCRIPTING": "1", "KITSUNE_OWNER_ID": "rendering-682"}
            params = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"], env=env)
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                ran = []
                for code in ("print(tab.text())", "tab.wait_for(text_gone='Loading...')\nprint(tab.text())"):
                    opened = await session.call_tool("browser_tabs", {"action": "new",
                                                                     "url": f"{self.site.origin}/loading"})
                    self.assertIs(json.loads(opened.content[0].text).get("rendering"), True, opened)
                    script = await session.call_tool("browser_run_python", {"code": code})
                    await session.call_tool("browser_tabs", {"action": "close"})
                    ran.append(json.loads(script.content[0].text))
                return ran

        read, waited = asyncio.run(asyncio.wait_for(scripts(), 90))
        self.assertIn("UserWarning: The page still shows 'Loading...'", read["output"], read)
        self.assertIn("tab.wait_for(text_gone='Loading...')", read["output"])
        self.assertNotIn("UserWarning", waited["output"], waited)
        self.assertIn("Radiant Solar", waited["output"])

    def test_an_aria_busy_section_says_so(self):
        tab = self.open_tab(f"{self.site.origin}/plain")
        result = self.assert_ok(self.call("/api/navigate", {"tabId": tab, "url": f"{self.site.origin}/busy"}))
        self.assertIs(result.get("rendering"), True, result)

    def test_a_rendered_page_and_a_blank_tab_add_nothing(self):
        tab = self.open_tab(f"{self.site.origin}/loading")
        result = self.assert_ok(self.call("/api/navigate", {"tabId": tab, "url": f"{self.site.origin}/plain"}))
        self.assertNotIn("rendering", result)
        blank = self.call("/api/new-tab", {"url": "about:blank", "wait": True})
        self.addCleanup(self.call, "/api/close-tab", {"tabId": blank.get("tabId")})
        self.assertNotIn("rendering", blank)

    def run_script(self, tab, lines):
        code = ("import warnings\n"
                "with warnings.catch_warnings(record=True) as caught:\n"
                "    warnings.simplefilter('always')\n" + "".join(f"    {line}\n" for line in lines) +
                "result = {'text': text, 'warnings': [[str(w.message), w.lineno] for w in caught]}")
        done = asyncio.run(script_runner.run_python(code, _SuiteBridge(self.call), tab_id=tab, timeout=60))
        self.assertNotIn("failed_operation", done, done)
        return done["result"]

    def test_a_script_is_warned_at_its_first_read_and_not_after_a_wait(self):
        url = f"{self.site.origin}/deal"
        tab = self.open_tab(f"{self.site.origin}/plain")
        waited = self.run_script(tab, [f"tab.navigate({url!r})", "tab.wait_for(text_gone='Loading...')",
                                       "text = tab.text()"])
        self.assertEqual(waited, {"text": "Deal Info\n\n$97,700", "warnings": []})

        read = self.run_script(tab, [f"tab.navigate({url!r})", "text = tab.text()", "tab.text()"])
        self.assertEqual(read["text"], "Loading...")
        self.assertEqual(len(read["warnings"]), 1, read)
        message, line = read["warnings"][0]
        self.assertIn("tab.wait_for(text_gone='Loading...')", message)
        self.assertEqual(line, 5, "the warning names the text() line")

    def test_a_script_that_slept_until_the_page_rendered_is_not_warned(self):
        # #683: the warning was the state navigate returned, raised above a read of the rendered page.
        url = f"{self.site.origin}/vault"
        tab = self.open_tab(f"{self.site.origin}/plain")
        slept = self.run_script(tab, [f"tab.navigate({url!r})", "time.sleep(2)", "text = tab.text()"])
        self.assertEqual(slept, {"text": "Vault\n\nVisa Platinum", "warnings": []})
        read = self.run_script(tab, [f"tab.navigate({url!r})", "text = tab.text()"])
        self.assertEqual(read["text"], "Loading...")
        self.assertEqual(len(read["warnings"]), 1, read)
        self.assertIn("still shows 'Loading...'", read["warnings"][0][0])
        # Every read checks again, a snapshot, a query and a find too.
        snapshot = self.run_script(tab, [f"tab.navigate({url!r})", "text = tab.snapshot(text=True)"])
        self.assertEqual(len(snapshot["warnings"]), 1, snapshot)
        queried = self.run_script(tab, [f"tab.navigate({url!r})", "text = [len(tab.query('div')), len(tab.query('div'))]"])
        self.assertEqual(len(queried["warnings"]), 1, queried)
        self.assertIn("still shows 'Loading...'", queried["warnings"][0][0])
        found = self.run_script(tab, [f"tab.navigate({url!r})", "time.sleep(2)", "text = tab.find('Visa Platinum')[:1]"])
        self.assertEqual(found["warnings"], [], found)

    def test_a_click_that_left_the_page_loading_warns_at_the_next_read_unless_a_wait_comes_first(self):
        # #681: the click returned with "Loading..." in its delta and no signal, so scripts slept after it.
        url = f"{self.site.origin}/search"
        tab = self.open_tab(url)
        clicked = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#s"}))
        self.assertEqual((clicked.get("rendering"), clicked.get("placeholder")), (True, "Loading..."), clicked)
        self.assertIn('tab.wait_for(text_gone="Loading...")', clicked["rendering_hint"])

        read = self.run_script(tab, [f"tab.navigate({url!r})", "r = tab.click('#s')",
                                     "text = [r.get('rendering'), tab.text()]"])
        self.assertEqual(read["text"], [True, "Search Filters\nLoading..."])
        self.assertEqual(len(read["warnings"]), 1, read)
        self.assertIn("wait with tab.wait_for(text_gone='Loading...')", read["warnings"][0][0])
        waited = self.run_script(tab, [f"tab.navigate({url!r})", "r = tab.click('#s')",
                                       "tab.wait_for(text_gone='Loading...')", "text = [r.get('rendering'), tab.text()]"])
        self.assertEqual(waited, {"text": [True, "Search Filters\n\n12 results\n\nAir Seoul $186"], "warnings": []})

    def test_a_click_that_changes_nothing_or_whose_result_is_on_the_page_does_not_warn(self):
        # #681: no-op clicks, a result rendered before the click settled, and pages that looked
        # rendering before the click (a lasting "Loading...", no content) give no rendering signal.
        for path, target in (("/search", "#noop"), ("/search-fast", "#s"), ("/stuck", "#s"), ("/blank", "#s")):
            with self.subTest(path=path):
                tab = self.open_tab(f"{self.site.origin}{path}")
                read = self.run_script(tab, [f"r = tab.click({target!r})", "text = [r.get('rendering'), tab.text()]"])
                self.assertEqual((read["text"][0], read["warnings"]), (None, []), read)

    def test_a_script_waits_for_content_it_knows_no_text_of(self):
        url = f"{self.site.origin}/flights"
        tab = self.open_tab(f"{self.site.origin}/plain")
        read = self.run_script(tab, [f"tab.navigate({url!r})", "text = tab.text()"])
        self.assertEqual(read["text"], "")
        self.assertEqual(len(read["warnings"]), 1, read)
        self.assertIn("wait with tab.wait_for(content=True)", read["warnings"][0][0])
        waited = self.run_script(tab, [f"tab.navigate({url!r})", "tab.wait_for(content=True)", "text = tab.text()"])
        self.assertEqual(waited, {"text": "Flights\n\nExplore the world", "warnings": []})
        # A page that keeps rendering ends the wait at its timeout.
        busy = self.run_script(tab, [f"tab.navigate({self.site.origin + '/busy'!r})",
                                     "try:\n        tab.wait_for(content=True, timeout=500)\n        text = 'met'\n"
                                     "    except TimeoutError as error:\n        text = str(error)"])
        self.assertIn("waiting for page content", busy["text"])


if __name__ == "__main__":
    unittest.main()
