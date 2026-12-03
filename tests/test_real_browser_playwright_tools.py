"""The core tools (Playwright MCP's) against a real headless browser, through FastMCP validation.

Opt-in like every real-browser suite; see tests/real_browser_harness.py.
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from kitsune import playwright_tools, server, tools
import real_browser_harness as harness

PAGE = """<!doctype html><meta charset="utf-8"><title>pw tools</title>
<input id="name" aria-label="Name">
<select id="plans" aria-label="Plans" multiple>
  <option value="free">Free</option><option value="pro">Pro</option><option value="team">Team</option>
</select>
<select id="plan" aria-label="Plan"><option value="free">Free</option><option value="pro">Pro</option></select>
<input type="checkbox" id="agree" aria-label="Agree">
<button id="go">Go</button>
<div id="zone" style="width:200px;height:60px">Drop here</div>
<input type="file" id="file" aria-label="File">
<p id="out">idle</p>
<script>
  const out = document.getElementById('out');
  const go = document.getElementById('go');
  go.addEventListener('click', e => { out.textContent = 'clicked shift=' + e.shiftKey; console.warn('go clicked'); });
  go.addEventListener('contextmenu', e => { e.preventDefault(); out.textContent = 'context menu'; });
  go.addEventListener('dblclick', () => { out.textContent = 'double clicked'; });
  const zone = document.getElementById('zone');
  zone.addEventListener('dragover', e => e.preventDefault());
  zone.addEventListener('drop', e => { e.preventDefault(); out.textContent = 'dropped ' + e.dataTransfer.getData('text/plain'); });
  document.getElementById('file').addEventListener('change', e => { out.textContent = 'file ' + e.target.files[0].name; });
  document.getElementById('name').addEventListener('keydown', e => {
    if (e.key === 'Enter') out.textContent = 'entered ' + e.target.value;
  });
  fetch('/api/data');
</script>"""
# Loads with an empty body; its results arrive once the test releases /api/results (#259).
ASYNC_PAGE = """<!doctype html><meta charset="utf-8"><title>async results</title><body><script>
  fetch('/api/results').then(r => r.json()).then(data => {
    const p = document.createElement('p');
    p.textContent = data.found;
    document.body.append(p);
  });
</script>"""
# An infinite-scroll list like kitsune-benchmark's ui-infinite: 10 more items 400 ms after its sentinel
# scrolls into view, 50 in all (#404).
INFINITE_PAGE = """<!doctype html><meta charset="utf-8"><title>infinite</title>
<ul id="list"></ul><p id="sentinel">Loading…</p><script>
  const list = document.getElementById('list'), sentinel = document.getElementById('sentinel');
  let shown = 0, loading = false;
  const more = () => {
    if (loading || shown >= 50) return;
    loading = true;
    setTimeout(() => {
      for (let n = shown + 1; n <= shown + 10; n++) {
        const li = document.createElement('li');
        li.style.height = '60px';
        li.append('Item #' + n + ' ', Object.assign(document.createElement('button'), {textContent: 'Save'}));
        list.append(li);
      }
      shown += 10;
      loading = false;
      if (shown >= 50) sentinel.textContent = 'All loaded';
      observer.unobserve(sentinel);
      observer.observe(sentinel);
    }, 400);
  };
  const observer = new IntersectionObserver(entries => { if (entries.some(e => e.isIntersecting)) more(); });
  observer.observe(sentinel);
</script>"""
# A completed HTTP 200 document that is genuinely empty.
EMPTY_PAGE = '<!doctype html><meta charset="utf-8"><title>empty</title><body></body>'
# Past the 2,000 characters within which a navigation's result carries the page's text (#401).
LONG_PAGE = '<!doctype html><meta charset="utf-8"><title>long</title>' + "".join(
    f"<p>Paragraph {n}: {'terms and conditions ' * 40}</p>" for n in range(4))
results_released = threading.Event()


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/results":
            results_released.wait(30)
        body = (b'{"found":"3 hotels found"}' if self.path == "/api/results" else
                b'{"ok":true}' if self.path.startswith("/api/") else
                "<title>second</title><p>second page</p>".encode() if self.path == "/second" else
                ASYNC_PAGE.encode() if self.path == "/async" else
                INFINITE_PAGE.encode() if self.path == "/infinite" else
                EMPTY_PAGE.encode() if self.path == "/empty" else
                LONG_PAGE.encode() if self.path == "/long" else PAGE.encode())
        self.send_response(200)
        self.send_header("Content-Type", "application/json" if self.path.startswith("/api/") else "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RealBrowserPlaywrightToolTests(harness.RealBrowserTestCase):
    # Zen's window sync fills a new window with unowned copies of the other windows' tabs, which
    # would make browser_resize refuse it too; without it, a created window holds only its own tab.
    PROFILE_PREFS = {"zen.window-sync.enabled": False}

    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Site)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def setUp(self):
        results_released.clear()
        self.addCleanup(results_released.set)
        playwright_tools._current_tab = None
        playwright_tools._clicked.clear()
        playwright_tools._requests.clear()

    def call_tool(self, name, arguments=None):
        """(isError, content) of a core tool call through FastMCP, against this class's bridge."""
        with patch.object(tools, "_get", self.call), \
                patch.object(tools, "_post", lambda endpoint, data, timeout=15: self.call(endpoint, data)):
            result = asyncio.run(server.mcp.call_tool(name, arguments or {}))
        if isinstance(result, list):  # image results are a content list
            return False, result
        return result.isError, result.content

    def tool(self, name, arguments=None):
        """A core tool call's JSON result; fails on an MCP error."""
        is_error, content = self.call_tool(name, arguments)
        result = json.loads(content[0].text)
        self.assertFalse(is_error, (name, result))
        return result

    def open_current(self, path="/"):
        result = self.tool("browser_tabs", {"action": "new", "url": self.site.origin + path})
        self.assertTrue(result["tab"]["current"], result)
        tab = playwright_tools._current_tab
        self.addCleanup(self.call, "/api/close-tab", {"tabId": tab})
        self.opened = result
        return tab

    def text(self, expected):
        self.tool("browser_wait_for", {"text": expected})

    def ref(self, snapshot, pattern):
        return re.search(pattern + r' \[ref=(e\d+)\]', snapshot).group(1)

    def test_tabs_snapshot_and_find_use_the_current_tab(self):
        tab = self.open_current()
        listed = self.tool("browser_tabs", {"action": "list"})["tabs"]
        current = [entry for entry in listed if entry.get("current")]
        self.assertEqual([entry["title"] for entry in current], ["pw tools"], listed)
        self.assertTrue(current[0]["owned"])

        # The small page is in the browser_tabs result (#448), which the snapshot after it names.
        self.assertEqual(self.tool("browser_snapshot", {}).get("unchanged_since"), "browser_tabs")
        self.assertRegex(self.opened["snapshot"], r'button "Go" \[ref=e\d+\]')
        boxed = self.tool("browser_snapshot", {"boxes": True})["snapshot"]
        self.assertRegex(boxed, r'(?m)button "Go" \[ref=e\d+\]( \[[^\]]*\])? \[box=\d+,\d+,\d+,\d+\]$')
        found = self.tool("browser_find", {"text": "go"})
        self.assertTrue(any(r.startswith(">") and 'button "Go"' in r for b in found["blocks"] for r in b["lines"]), found)

        self.tool("browser_navigate", {"url": self.site.origin + "/second"})
        self.assertEqual(self.tool("browser_evaluate", {"function": "() => document.title"})["result"], "second")
        self.tool("browser_navigate_back", {})
        self.text("idle")
        self.assertEqual(self.call("/api/page-info", {"tabId": tab})["title"], "pw tools")

    def test_tabs_new_and_navigate_back_carry_a_small_page_text(self):
        # #448: as browser_navigate's does (#401), so the browser_snapshot that follows answers unchanged_since.
        opened = self.tool("browser_tabs", {"action": "new", "url": self.site.origin + "/second"})
        self.addCleanup(self.call, "/api/close-tab", {"tabId": playwright_tools._current_tab})
        self.assertIn('- text "second page"', opened["snapshot"])
        self.assertEqual(self.tool("browser_snapshot", {})["snapshot"], "unchanged since the browser_tabs result")
        self.tool("browser_navigate", {"url": self.site.origin + "/long"})
        back = self.tool("browser_navigate_back", {})
        self.assertIn('- text "second page"', back["snapshot"])
        repeated = self.tool("browser_snapshot", {})
        self.assertEqual((repeated["snapshot"], repeated["unchanged_since"]),
                         ("unchanged since the browser_navigate_back result", "browser_navigate_back"))
        # A same-document back starts no load: the page is read as it is.
        self.tool("browser_navigate", {"url": self.site.origin + "/second#more"})
        self.assertIn('- text "second page"', self.tool("browser_navigate_back", {})["snapshot"])
        # A larger page is not carried, and the snapshot after it returns the page.
        self.tool("browser_navigate", {"url": self.site.origin + "/long"})
        self.tool("browser_navigate", {"url": self.site.origin + "/second"})
        back = self.tool("browser_navigate_back", {})
        self.assertNotIn("snapshot", back)
        self.assertIn("Paragraph 3", self.tool("browser_snapshot", {})["snapshot"])
        large = self.tool("browser_tabs", {"action": "new", "url": self.site.origin + "/long"})
        self.addCleanup(self.call, "/api/close-tab", {"tabId": playwright_tools._current_tab})
        self.assertNotIn("snapshot", large)
        self.assertNotIn("unchanged_since", self.tool("browser_snapshot", {}))

    def test_find_load_more_loads_an_infinite_list_until_the_item_appears(self):
        # #404: one browser_find loads batch after batch, where hovering the last item loads one per call.
        tab = self.open_current("/infinite")
        # A background tab may get no IntersectionObserver callbacks, so the list loads only where it is shown.
        self.assert_ok(self.call("/api/switch-tab", {"tabId": tab}))
        self.text("Item #10")
        missing = self.tool("browser_find", {"text": "Item #45"})
        self.assertEqual(missing["count"], 0, missing)
        self.assertIn("load_more", missing["hint"])
        found = self.tool("browser_find", {"text": "Item #45", "load_more": True})
        self.assertEqual(found["count"], 1, found)
        self.assertGreaterEqual(found["scrolls"], 4, found)
        self.assertTrue(any(r.startswith(">") and "Item #45" in r for b in found["blocks"] for r in b["lines"]), found)
        ended = self.tool("browser_find", {"text": "Item #51", "load_more": True})
        self.assertEqual(ended["count"], 0, ended)
        self.assertIn("stopped changing", ended["hint"])

    def test_snapshots_report_readiness_and_empty_content(self):
        self.open_current()
        normal = self.tool("browser_snapshot", {})
        self.assertEqual(normal["readyState"], "complete")
        self.assertNotIn("empty", normal)
        self.assertNotIn("hint", normal)

        # Loaded but still waiting for its results: empty, including the saved file.
        self.tool("browser_navigate", {"url": self.site.origin + "/async"})
        waiting = self.tool("browser_snapshot", {})
        self.assertEqual((waiting["snapshot"], waiting["readyState"], waiting["empty"]), ("", "complete", True))
        self.assertIn("browser_wait_for", waiting["hint"])
        with tempfile.TemporaryDirectory() as directory:
            saved = self.tool("browser_snapshot", {"filename": str(Path(directory, "async.md"))})
            self.assertEqual(Path(saved["saved_to"]).read_text(), "")
            self.assertTrue(saved["ok"])
            self.assertTrue(saved["empty"])
            self.assertEqual(saved["readyState"], "complete")
        results_released.set()
        self.text("3 hotels found")
        ready = self.tool("browser_snapshot", {})
        self.assertIn("3 hotels found", ready["snapshot"])
        self.assertNotIn("empty", ready)

        # A completed empty 200 page is the same observation, not an error.
        self.tool("browser_navigate", {"url": self.site.origin + "/empty"})
        empty = self.tool("browser_snapshot", {})
        self.assertEqual((empty["snapshot"], empty["title"], empty["empty"]), ("", "empty", True))
        self.assertEqual(self.call("/api/page-info", {"tabId": playwright_tools._current_tab})["readyState"],
                         "complete")

    def test_pointer_keyboard_and_form_tools(self):
        self.open_current()
        name = self.ref(self.opened["snapshot"], r'textbox "Name"')

        self.tool("browser_type", {"target": name, "text": "hello", "submit": True})
        self.text("entered hello")
        self.tool("browser_click", {"target": "#go", "modifiers": ["Shift"]})
        self.text("clicked shift=true")
        self.tool("browser_click", {"target": "#go", "button": "right"})
        self.text("context menu")
        self.tool("browser_click", {"target": "#go", "doubleClick": True})
        self.text("double clicked")
        self.tool("browser_press_key", {"key": "Escape"})

        self.tool("browser_select_option", {"target": "#plans", "values": ["pro", "Team"]})
        filled = self.tool("browser_fill_form", {"fields": [
            {"target": "#agree", "name": "Agree", "type": "checkbox", "value": "true"},
            {"target": "#plan", "name": "Plan", "type": "combobox", "value": "Pro"}]})
        self.assertEqual(filled["filled"], ["Agree", "Plan"])
        state = self.tool("browser_evaluate", {"function": (
            "() => [Array.from(document.querySelector('#plans').selectedOptions).map(o => o.value), "
            "document.querySelector('#plan').value, document.querySelector('#agree').checked]")})
        self.assertEqual(state["result"], [["pro", "team"], "pro", True])
        self.assertEqual(self.tool("browser_evaluate", {"function": "(el) => el.id", "target": "#go"})["result"], "go")

        self.tool("browser_drop", {"target": "#zone", "data": {"text/plain": "fox"}})
        self.text("dropped fox")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "note.txt")
            path.write_text("kitsune")
            self.tool("browser_click", {"target": "#file"})
            self.tool("browser_file_upload", {"paths": [str(path)]})
        self.text("file note.txt")

    def test_screenshot_tab_id_captures_a_background_tab_without_selecting_or_showing_it(self):
        # #700: a tab opened as a script's browser.new_tab() does is not current, so a screenshot without
        # tab_id showed the tab the user views.
        def viewed():
            return [tab["id"] for tab in self.call("/api/tabs")["tabs"] if tab.get("active")]

        def shot(arguments):
            is_error, content = self.call_tool("browser_take_screenshot", {"scale": "css", **arguments})
            self.assertFalse(is_error, content)
            self.assertEqual(content[0].type, "image")
            return content[0].data, json.loads(content[1].text)

        other = self.open_tab(self.site.origin + "/")
        before = viewed()
        self.assertNotIn(other, before)
        self.assertNotEqual(shot({})[1]["title"], "pw tools")  # no current tab: the viewed one
        self.assertEqual(shot({"tab_id": other})[1]["title"], "pw tools")
        self.assertIsNone(playwright_tools._current_tab)

        current = self.open_current("/second")
        image, meta = shot({"tab_id": other})
        self.assertEqual((meta["title"], meta["url"]), ("pw tools", self.site.origin + "/"))
        current_image, meta = shot({})
        self.assertEqual(meta["title"], "second")
        self.assertNotEqual(image, current_image)
        # The captures that scroll the page name the tab too.
        with tempfile.TemporaryDirectory() as directory:
            for name, arguments in (("page.png", {"fullPage": True}), ("go.png", {"target": "#go"})):
                saved = self.tool("browser_take_screenshot", {
                    "tab_id": other, "filename": str(Path(directory, name)), **arguments})
                self.assertTrue(Path(saved["saved_to"]).read_bytes().startswith(b"\x89PNG"), saved)
        # A tab_id that names no tab is an error that names it, never another tab's image.
        is_error, content = self.call_tool("browser_take_screenshot", {"tab_id": 987654, "fullPage": True})
        refused = json.loads(content[0].text)
        self.assertTrue(is_error, refused)
        self.assertEqual((refused["code"], refused["state"]["tabId"]), ("tab_closed", 987654), refused)
        with self.assertRaisesRegex(ToolError, "Invalid tab ID: 987654"):  # this harness raises the bridge's HTTP 500
            self.call_tool("browser_take_screenshot", {"scale": "css", "tab_id": 987654})
        self.assertEqual(playwright_tools._current_tab, current)
        self.assertEqual(viewed(), before)

    def test_network_console_screenshot_resize_and_close(self):
        self.open_current()
        requests = self.tool("browser_network_requests", {"static": False, "filter": "/api/data"})
        self.assertEqual([entry["index"] for entry in requests["requests"]], [1], requests)
        self.assertTrue(self.tool("browser_network_request", {"index": 1})["url"].endswith("/api/data"))
        is_error, content = self.call_tool("browser_network_request", {"index": 1, "part": "response-body"})
        self.assertTrue(is_error)
        self.assertEqual(json.loads(content[0].text)["code"], "not_supported")

        self.tool("browser_console_messages", {"level": "info"})  # starts capture
        self.tool("browser_click", {"target": "#go"})
        self.text("clicked shift=false")
        messages = self.tool("browser_console_messages", {"level": "warning"})
        self.assertIn("go clicked", [log["message"] for log in messages["logs"]], messages)

        is_error, content = self.call_tool("browser_take_screenshot", {"scale": "css"})
        self.assertFalse(is_error)
        self.assertEqual(content[0].type, "image")
        with tempfile.TemporaryDirectory() as directory:
            saved = self.tool("browser_take_screenshot", {"filename": str(Path(directory, "page.png"))})
            self.assertTrue(Path(saved["saved_to"]).read_bytes().startswith(b"\x89PNG"))

        # The new tab shares the browser's window with the user's tab, so resizing it is refused (#395, #451).
        is_error, content = self.call_tool("browser_resize", {"width": 900, "height": 700})
        refused = json.loads(content[0].text)
        self.assertTrue(is_error, refused)
        self.assertEqual((refused["code"], refused["state"]["action"]), ("user_tab_read_only", "resizeWindow"), refused)
        self.assertNotIn("action=new", refused["hint"])
        # In a window holding only this client's tabs it works.
        window = self.call("/api/create-window", {"url": self.site.origin + "/"})
        self.addCleanup(self.call, "/api/close-window", {"windowId": window["windowId"]})
        tabs = self.call("/api/tabs")["tabs"]
        self.assertTrue(all(tab["owned"] for tab in tabs if tab["windowId"] == window["windowId"]), tabs)
        index = {tab["id"]: i for i, tab in enumerate(tabs)}
        tab = playwright_tools._current_tab
        self.assertNotIn("read_only", self.tool("browser_tabs", {"action": "select", "index": index[window["tabIds"][0]]}))
        self.assertTrue(self.tool("browser_resize", {"width": 900, "height": 700})["ok"])
        self.tool("browser_tabs", {"action": "select", "index": index[tab]})
        for name in ("browser_emulate_media", "browser_run_code_unsafe"):
            is_error, content = self.call_tool(name, {})
            self.assertTrue(is_error)
            self.assertEqual(json.loads(content[0].text)["code"], "not_supported")

        self.tool("browser_close", {})
        self.assertIsNone(playwright_tools._current_tab)
        self.assertNotIn(tab, [entry["id"] for entry in self.call("/api/tabs")["tabs"]])


if __name__ == "__main__":
    unittest.main()
