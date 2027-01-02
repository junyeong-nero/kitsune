"""Python scripting over an actual stdio MCP client and the isolated Zen/Firefox fixture."""
import asyncio
import base64
from datetime import timedelta
from http.server import BaseHTTPRequestHandler
import json
import re
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
import mcp.types as mcp_types

from kitsune import script_runner
import real_browser_harness as harness
from test_script_runner import docs_block
from test_real_browser_python_api import _Site

# #570: the visible text and the snapshot of this page are each over the 16 KB output limit. The
# buttons are leaf children of one parent, which a snapshot lists in full, not as "more similar items".
LONG_PAGE = ('<!doctype html><meta charset="utf-8"><title>Long page</title><input id="draft">'
             + "".join(f'<button>배송과 반품 정책 안내 항목 {i}</button> {"참고 자료입니다. " * 10}' for i in range(400)))


class _LongSite(BaseHTTPRequestHandler):
    def do_GET(self):
        data = LONG_PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


# #572: two pages that share a navigation link. Page B also has a lone namesake of A's button, a
# link named like A's that leads elsewhere, two links named like one of A's, and nothing named
# like A's "Only here".
NAV = '<nav><a href="/bookmarks">Bookmarks</a></nav>'
PAGES = {
    "/a": ("Page A", NAV + '<a href="/b">Next</a> <a href="/old">Moved</a> <a href="/twin">Twin</a> '
           '<a href="/only">Only here</a> <button>Go</button>'),
    "/b": ("Page B", NAV + '<a href="/new">Moved</a> <a href="/twin">Twin</a> <a href="/twin2">Twin</a> '
           """<button onclick="document.title = 'Go clicked'">Go</button>"""),
    # #616: a search field, the same field at another URL.
    "/search": ("Search", '<form action="/results"><input name=q aria-label="Search"></form>'),
    "/search2": ("Search 2", '<form action="/results"><input name=q aria-label="Search"></form>'),
    # #615: wap-096's delete button.
    "/confirm": ("Jobs", """<button onclick="if (confirm('Delete this job offer?')) document.title = 'Deleted'">"""
                 "Delete</button>"),
    # #775: a draft whose Save is a request the server takes 2.5 s to answer, and a Delete after it.
    "/draft": ("Draft", """<button onclick="fetch('/save', {method: 'POST'}).then(() => { document.title = 'Saved'; })">Save</button>
<button onclick="fetch('/delete', {method: 'POST'}).then(() => { document.title = 'Deleted'; })">Delete</button>"""),
    # #783: a button the page removes without loading another document.
    "/remove": ("Remove", """<button id=gone>Gone</button> <button onclick="document.getElementById('gone').remove()">"""
                "Remove</button>"),
    # #778: a sidebar the page renders again without loading another document, as an SPA does.
    "/spa": ("Channels", """<nav aria-label="Channels" id=side><ul>
<li><button onclick="document.title = 'Inbox opened'">Inbox</button></li><li><button>Drafts</button></li></ul></nav>
<main><h1>Inbox</h1><script>
const side = document.getElementById('side'), drafts = () => side.querySelectorAll('li')[1];
const again = () => { side.innerHTML = side.innerHTML; };
</script>
<button onclick="again()">Render again</button>
<button onclick="side.replaceWith(side.cloneNode(true))">Replace it</button>
<button onclick="drafts().after(drafts().cloneNode(true)); again()">Add a folder</button>
<button onclick="drafts().remove(); again()">Remove a folder</button>
<button onclick="drafts().remove(); again(); document.querySelector('section').innerHTML = '<button>Drafts</button>'">Move a folder</button>
<button onclick="side.setAttribute('aria-label', 'Direct messages'); again()">Switch</button>
<section></section></main>"""),
    # #776: a list of three pages, the last without a Next link, and a page with two of them.
    # #782: a listing of 60 pages, and one whose second page answers after a short deadline.
    "/listing": ("Listing", " ".join(f'<a class=listing href="/item{n}">Item {n}</a>' for n in range(60))),
    "/listing3": ("Listing", " ".join(f'<a class=listing href="{path}">Next</a>' for path in ("/item0", "/slow", "/item2"))),
    "/rows1": ("Rows 1", '<ul><li>Row 1</li><li>Row 2</li></ul><a href="/rows2">Next</a>'),
    "/rows2": ("Rows 2", '<ul><li>Row 3</li><li>Row 4</li></ul><a href="/rows1">Previous</a> <a href="/rows3">Next</a>'),
    "/rows3": ("Rows 3", '<ul><li>Row 5</li></ul><a href="/rows2">Previous</a>'),
    "/rows-twice": ("Rows twice", '<a href="/rows2">Next</a> <ul><li>Row 1</li></ul> <a href="/rows3">Next</a>'),
    # #802: identical solid tiles with a 1-CSS-pixel indicator for preview suppression checks.
    "/preview": ("Preview", """<style>
body { background: #ddd }
.tile { position: absolute; left: 16px; top: 96px; width: 96px; height: 64px; background: white }
#copy { left: 128px } #dot { display: block; width: 1px; height: 1px; margin: 16px; background: white }
</style><h1>Editor</h1><div id=tile class=tile role=button aria-label=Draft><i id=dot></i></div>
<div id=copy class=tile></div>"""),
}
FLIPS = []  # /flip renames its field on every load
WRITES = []  # the POSTs /draft's buttons sent, as they are answered (#775)


class _NavSite(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/flip":
            FLIPS.append(None)
            PAGES["/flip"] = ("Flip", f'<input name=q{len(FLIPS) % 2} aria-label="Search">')
        if self.path == "/slow":  # #618: answers after a short script's deadline
            time.sleep(4)
        title, body = PAGES.get(self.path, (self.path.strip("/").capitalize(), "<p>Arrived</p>"))
        if self.path.startswith("/item"):  # #782: a page of /listing says which it is
            body = f"<p>Item {self.path[5:]}</p>"
        data = f"<!doctype html><title>{title}</title>{body}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path == "/save":  # #775: longer than the client waits
            time.sleep(2.5)
        WRITES.append(self.path)
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


class RealBrowserScriptTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Site)
        cls.addClassCleanup(cls.site.stop)
        cls.nav = harness.FixtureServer(_NavSite)
        cls.addClassCleanup(cls.nav.stop)
        super().setUpClass()

    async def scenario(self, run, **env):
        env = {**self.bridge.env, "KITSUNE_SCRIPTING": "1", "KITSUNE_OWNER_ID": "script-smoke", **env}
        params = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"], env=env)
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = {tool.name for tool in listed.tools}
            self.assertIn("browser_run_python", names)
            self.assertNotIn("browser_forms", names)
            self.assertNotIn("browser_hover", names)
            opened = await session.call_tool("browser_tabs", {"action": "new", "url": self.site.origin})
            self.assertFalse(opened.isError, opened)
            selected = await session.call_tool("browser_run_python", {"code": "result = tab.id"})
            self.assertFalse(selected.isError, selected)
            tab_id = json.loads(selected.content[0].text)["result"]
            # The fixture's unrestricted operator channel cleans up even if the MCP session fails.
            self.addCleanup(self.call, "/api/close-tab", {"tabId": tab_id})
            await run(session, tab_id)

    def run_scenario(self, run, **env):
        asyncio.run(asyncio.wait_for(self.scenario(run, **env), 60))

    def test_guide_reads_tab_dicts_and_every_method_runs(self):
        async def run(session, tab_id):
            listed = await session.list_tools()
            description = next(tool.description for tool in listed.tools if tool.name == "browser_run_python")
            self.assertIn("list[dict]", description)
            self.assertIn('browser.tab(t["id"]) -> Tab', description)
            example = 'browser.tab(t["id"]).snapshot(text=True)'
            # Read the fixture's page, not browser-owned about:blank or welcome tabs.
            code = f't = next(t for t in browser.tabs() if t["id"] == {tab_id})\nresult = {example}'
            snapshot = await session.call_tool("browser_run_python", {"code": code})
            self.assertFalse(snapshot.isError, snapshot)
            self.assertIn("Orders", json.loads(snapshot.content[0].text)["result"])
            query = await session.call_tool("browser_run_python", {
                "code": f'result = browser.tab({tab_id}).query("h1", fields=["text"])'})
            # #525: no capability group limits the supplied browser API.
            self.assertFalse(query.isError, query)
        self.run_scenario(run)

    def test_compact_snapshot_refs_still_act_and_trace_keeps_order(self):
        async def run(session, tab_id):
            reply = await session.call_tool('browser_run_python', {'code': (
                f't = browser.tab({tab_id})\n'
                'page = t.snapshot(compact=True)\n'
                'name = re.search(r\'(e\\d+) textbox "Name"\', page).group(1)\n'
                'save = re.search(r\'(e\\d+) button "Save"\', page).group(1)\n'
                't.fill(name, "Ada")\n'
                'result = t.click(save)["snapshot"]')})
            self.assertFalse(reply.isError, reply)
            payload = json.loads(reply.content[0].text)
            self.assertIn('text "Saved Ada"', payload['result'])
            self.assertIn('[ref=', payload['result'])
            self.assertEqual(payload['operations'], {'tab_id': tab_id, 'status': 'ok',
                                                     'routes': ['/api/snapshot', '/api/fill', '/api/click']})
        self.run_scenario(run, KITSUNE_COMPACT_OPERATIONS='1')

    def test_compact_display_leaves_default_ref_parsing_intact(self):
        # #854: display with compact=True; omit it when parsing [ref=...] in scripts.
        async def run(session, tab_id):
            reply = await session.call_tool('browser_run_python', {'code': (
                f't = browser.tab({tab_id})\n'
                'print(t.snapshot(compact=True))\n'
                'page = t.snapshot()\n'
                'save = re.search(r\'button "Save" \\[ref=(e\\d+)\\]\', page).group(1)\n'
                'result = t.click(save)["snapshot"]')})
            self.assertFalse(reply.isError, reply)
            payload = json.loads(reply.content[0].text)
            self.assertRegex(payload['output'], r'e\d+ button "Save"')
            self.assertIn('Saved', payload['result'])
            self.assertIsInstance(payload['operations'], list)
        self.run_scenario(run, KITSUNE_COMPACT_OPERATIONS='0')

    def test_a_script_opens_a_tab_returns_its_screenshot_as_an_image_and_closes_it(self):
        # #698: browser_take_screenshot is not listed and browser_tabs lists the handoff request only.
        async def run(session, tab_id):
            listed = {tool.name: tool for tool in (await session.list_tools()).tools}
            self.assertEqual(set(listed), {"browser_run_python", "browser_tabs"})
            self.assertEqual(listed["browser_tabs"].inputSchema["properties"]["action"]["enum"], ["request"])
            shot = await session.call_tool("browser_run_python", {"code": (
                f'opened = browser.new_tab("{self.nav.origin}/a")\n'
                "print(opened.id)\n"
                "result = opened.screenshot(preview=True)")})
            self.assertFalse(shot.isError, shot)
            image, text = shot.content
            opened = int(json.loads(text.text)["output"])
            self.addCleanup(self.call, "/api/close-tab", {"tabId": opened})
            self.assertNotEqual(opened, tab_id)
            self.assertEqual(image.type, "image")
            data = base64.b64decode(image.data)
            self.assertEqual(image.mimeType, "image/png" if data.startswith(b"\x89PNG") else "image/jpeg")
            self.assertTrue(data.startswith((b"\x89PNG", b"\xff\xd8\xff")))
            self.assertLessEqual(len(image.data), 950000, "the preview browser_take_screenshot returns")
            # #802: explicitly returning the same preview again still delivers an image.
            repeat = await session.call_tool("browser_run_python", {
                "code": f"result = browser.tab({opened}).screenshot(preview=True)"})
            self.assertFalse(repeat.isError, repeat)
            self.assertEqual(repeat.content[0].type, "image")
            self.assertEqual(repeat.content[0].data, image.data)
            closed = await session.call_tool("browser_run_python", {"code": (
                f"browser.tab({opened}).close()\n"
                'result = [t["id"] for t in browser.tabs()]')})
            self.assertFalse(closed.isError, closed)
            self.assertNotIn(opened, json.loads(closed.content[0].text)["result"])
        self.run_scenario(run)

    def test_opt_in_unchanged_screenshot_preview_omits_consecutive_repeats_only(self):
        # #802: opt-in suppression omits consecutive identical previews within a tab and document,
        # while preserving the bytes contract, DOM reads, returns to earlier states, small visual
        # changes, changed crop/scale, reloads, cross-tab isolation, and forced fresh captures.
        async def run(session, tab_id):
            async def call(code):
                reply = await session.call_tool("browser_run_python", {"code": code})
                self.assertFalse(reply.isError, reply)
                images = [item for item in reply.content if item.type == "image"]
                payload = json.loads(reply.content[-1].text)
                return images, payload

            url = f"{self.nav.origin}/preview"
            images, _ = await call(f'tab.navigate({url!r})\n'
                                   'data = tab.screenshot(target="#tile", preview=True, omit_unchanged=True)\n'
                                   'assert type(data) is bytes and data.startswith(b"\\x89PNG")\n'
                                   'result = data')
            self.assertEqual(len(images), 1, "initial capture delivers an image")

            # DOM-only change with identical pixels: snapshot reads new DOM, preview is omitted.
            images, payload = await call(
                'tab.evaluate("el => el.setAttribute(\'aria-label\', \'Saved\')", "#tile")\n'
                'assert \'button "Saved"\' in tab.snapshot()\n'
                'data = tab.screenshot(target="#tile", preview=True, omit_unchanged=True)\n'
                'assert type(data) is bytes\nresult = data')
            self.assertEqual(images, [], "consecutive identical preview omitted when opted in")
            self.assertTrue(payload["preview_unchanged"])
            self.assertEqual(payload["preview"]["target"], "#tile")
            self.assertIn("tab.snapshot()", payload["hint"])

            # 1-CSS-pixel visual change -> must deliver an image.
            images, _ = await call(
                'tab.evaluate("el => el.style.background = \'black\'", "#dot")\n'
                'result = tab.screenshot(target="#tile", preview=True, omit_unchanged=True)')
            self.assertEqual(len(images), 1, "1px visual change must not be suppressed")

            # Return to the earlier state (white dot again) -> not consecutive, must deliver an image.
            images, _ = await call(
                'tab.evaluate("el => el.style.background = \'white\'", "#dot")\n'
                'result = tab.screenshot(target="#tile", preview=True, omit_unchanged=True)')
            self.assertEqual(len(images), 1, "return to earlier state must not be suppressed")

            # Forced fresh capture via omit_unchanged=False -> must deliver an image.
            images, _ = await call('result = tab.screenshot(target="#tile", preview=True, omit_unchanged=False)')
            self.assertEqual(len(images), 1, "forced fresh capture must not be suppressed")

            # Same-URL reload (new document generation) -> must deliver an image.
            images, _ = await call(f'tab.navigate({url!r})\n'
                                   'result = tab.screenshot(target="#tile", preview=True, omit_unchanged=True)')
            self.assertEqual(len(images), 1, "new document after reload must not be suppressed")

            # Changed crop (#copy has identical solid white pixels) -> must deliver an image.
            images, _ = await call('result = tab.screenshot(target="#copy", preview=True, omit_unchanged=True)')
            self.assertEqual(len(images), 1, "changed crop must not be suppressed")

            # Changed scale (halve #copy so scale=2 yields identical PNG bytes) -> must deliver an image.
            images, _ = await call(
                'import base64\n'
                'tab.evaluate("el => el.style.cssText = \'width:48px;height:32px\'", "#copy")\n'
                f'shot = browser.request("/api/element-screenshot", {{"tabId": {tab_id}, '
                '"selector": "#copy", "scale": 2, "imagePreview": True})\n'
                'result = base64.b64decode(shot["dataUrl"].split(";base64,", 1)[1])')
            self.assertEqual(len(images), 1, "changed scale with identical bytes must not be suppressed")

            # Different tab and returning to first tab -> neither is suppressed.
            images, payload = await call(f'other = browser.new_tab({url!r})\nprint(other.id)\n'
                                         'result = other.screenshot(target="#tile", preview=True, omit_unchanged=True)')
            other_id = int(payload["output"].strip())
            self.addCleanup(self.call, "/api/close-tab", {"tabId": other_id})
            self.assertEqual(len(images), 1, "different tab must not be suppressed")
            images, _ = await call(f'browser.tab({other_id}).close()\n'
                                   'result = tab.screenshot(target="#tile", preview=True, omit_unchanged=True)')
            self.assertEqual(len(images), 1, "returning to first tab after another tab must not be suppressed")
        self.run_scenario(run, KITSUNE_OMIT_UNCHANGED_PREVIEWS="1")

    def test_actions_return_what_changed_and_a_script_of_only_actions_returns_it(self):
        # #575: agents printed the whole page after each action; the action's result already had the change.
        async def run(session, tab_id):
            async def python(code):
                reply = await session.call_tool("browser_run_python", {"code": code})
                self.assertFalse(reply.isError, reply)
                return json.loads(reply.content[0].text)

            listed = await session.list_tools()
            description = next(tool.description for tool in listed.tools if tool.name == "browser_run_python")
            page = (await python("result = tab.snapshot()"))["result"]
            name = re.search(r'textbox "Name" \[ref=(e\d+)\]', page).group(1)
            save = re.search(r'button "Save" \[ref=(e\d+)\]', page).group(1)

            # The description's example, with this page's refs: its key is the one a real action returns.
            example = re.search(r"Example: (.+)\.\n", description).group(1)
            self.assertIn("r['snapshot']", example)
            documented = (await python(example.replace("e12", name).replace("e15", save)))["result"]
            self.assertIn('text "Saved Ada"', documented)
            self.assertIn(f"[ref={save}]", documented)
            self.assertNotIn("Orders", documented, "what changed, not the page")

            only_actions = await python(f"tab.fill({name!r}, 'Grace'); tab.click({save!r})")
            self.assertEqual(only_actions["output"], "")
            changed = only_actions["result"]
            self.assertEqual(set(changed), {"last_action", "snapshot", "snapshot_delta"})
            self.assertEqual(changed["last_action"], only_actions["operations"]["routes"][-1])
            self.assertEqual(changed["last_action"], "/api/click")
            self.assertIs(changed["snapshot_delta"], True)
            self.assertIn('text "Saved Grace"', changed["snapshot"])
            self.assertNotIn("Orders", changed["snapshot"])

            # A script that chose its output, or whose last operation is a read, returns only that.
            for chosen in ("print('saved')", "result = None", "tab.info()"):
                reply = await python(f"tab.click({save!r})\n{chosen}")
                self.assertNotIn("result", reply, chosen)
                self.assertEqual(reply["output"], "saved\n" if "print" in chosen else "", chosen)

            # A click that loads another document returns that page, not a delta.
            loaded = (await python("tab.click('button[type=submit]')"))["result"]
            self.assertEqual(loaded["last_action"], "/api/click")
            self.assertEqual(loaded["navigated"]["title"], "Done")
            self.assertIn("name=Grace", loaded["navigated"]["url"])
            self.assertIn("Thanks", loaded["snapshot"])
            self.assertNotIn("snapshot_delta", loaded)

            opened = (await python(f"tab.navigate({self.site.origin + '/'!r})"))["result"]
            self.assertEqual(opened["last_action"], "/api/navigate")
            self.assertIn('heading "Orders"', opened["snapshot"])
            self.assertNotIn("snapshot_delta", opened)

            # submit_form waits for the page its submit loads (#586): that page is what changed.
            submitted = await python("tab.fill('#name', 'Bo'); tab.submit_form('#order')")
            self.assertEqual(submitted["result"]["last_action"], "/api/submit-form")
            self.assertEqual(submitted["result"]["navigated"]["title"], "Done")
            self.assertIn("name=Bo", submitted["result"]["navigated"]["url"])
            self.assertIn("Thanks", submitted["result"]["snapshot"])
            self.assertNotIn("snapshot_delta", submitted["result"])
            self.assertEqual(submitted["operations"],
                             {"status": "ok", "tab_id": tab_id, "routes": ["/api/fill", "/api/submit-form"]})
            done = await python("tab.wait_for(title='Done'); result = tab.info()['url']")
            self.assertIn("name=Bo", done["result"])
        self.run_scenario(run)

    def test_direct_and_scripted_draft_share_the_tab_and_refuse_foreign_writes(self):
        foreign = self.open_tab(self.site.origin)

        async def run(session, tab_id):
            code = ("for name in ['Ada', 'Grace']:\n    tab.fill('#name', name)\n"
                    "tab.check('#agree')\n"
                    "result = [field['value'] for field in tab.forms() if field.get('name') == 'name']")
            scripted = await session.call_tool("browser_run_python", {"code": code})
            self.assertFalse(scripted.isError, scripted)
            self.assertEqual(json.loads(scripted.content[0].text)["result"], ["Grace"])
            observed = await session.call_tool("browser_snapshot", {})
            self.assertFalse(observed.isError, observed)
            self.assertIn("Grace", json.loads(observed.content[0].text)["snapshot"])

            next_call = await session.call_tool("browser_run_python", {
                "code": f"result = {{'fresh': 'name' not in globals(), 'title': browser.tab({tab_id}).info()['title']}}"})
            self.assertFalse(next_call.isError, next_call)
            self.assertEqual(json.loads(next_call.content[0].text)["result"], {"fresh": True, "title": "Python API"})

            refused = await session.call_tool("browser_run_python", {"code": f"browser.tab({foreign}).fill('#name', 'wrong')"})
            self.assertTrue(refused.isError, refused)
            self.assertEqual(json.loads(refused.content[0].text)["failed_operation"]["code"], "user_tab_read_only")
            fields = self.call("/api/forms", {"tabId": foreign})["fields"]
            self.assertEqual(next(field["value"] for field in fields if field.get("name") == "name"), "")

        self.run_scenario(run)

    def test_queried_href_navigates_and_an_origin_prefix_is_a_coded_failure(self):
        # #571: the script shape that failed, the origin prepended to a query href that is already absolute.
        async def run(session, tab_id):
            find = ("tab.navigate('/deals')\n"
                    "r = tab.query('a[href^=\"/deals/\"]', fields=['text', 'href'], limit=200)\n"
                    "m = [x for x in r if 'Radiant Solar' in x['text']]\n")
            stopped = await session.call_tool("browser_run_python", {
                "code": find + f"tab.navigate({self.site.origin!r} + m[0]['href'])"})
            self.assertTrue(stopped.isError, stopped)
            failed = json.loads(stopped.content[0].text)["failed_operation"]
            self.assertEqual((failed["code"], failed["retryable"]), ("invalid_url", False), failed)
            self.assertIn("already absolute", failed["hint"])
            self.assertEqual(self.call("/api/page-info", {"tabId": tab_id})["title"], "Deals", "nothing was loaded")
            for url in ("m[0]['href']", "'/deals/48'"):
                loaded = await session.call_tool("browser_run_python", {
                    "code": find + f"tab.navigate({url})\nresult = tab.info()"})
                self.assertFalse(loaded.isError, loaded)
                info = json.loads(loaded.content[0].text)["result"]
                self.assertEqual((info["url"], info["title"]), (self.site.origin + "/deals/48", "Deal 48"))
        self.run_scenario(run)

    def test_argument_error_explains_python_api_and_preserves_completed_draft(self):
        async def run(session, tab_id):
            for index, call in enumerate(("tab.find(regex='.')", "tab.find(text='원')",
                                          "tab.snapshot(boxes=True)", "tab.snapshot(depth=2)")):
                draft = f"Keep draft {index}"
                stopped = await session.call_tool("browser_run_python", {
                    "code": f"tab.fill('#name', {draft!r})\n{call}\ntab.fill('#name', 'must not run')"})
                self.assertTrue(stopped.isError, stopped)
                payload = json.loads(stopped.content[0].text)
                self.assertEqual(payload["code"], "script_error")
                self.assertIn("Python API: Tab.", payload["output"])
                self.assertEqual([entry["status"] for entry in payload["operations"]], ["ok"])
                self.assertNotIn("resume_token", payload)
                fields = self.call("/api/forms", {"tabId": tab_id})["fields"]
                self.assertEqual(next(field["value"] for field in fields if field.get("name") == "name"), draft)
            help_result = await session.call_tool("browser_run_python", {"code": "help(tab.find); help(tab.snapshot)"})
            self.assertFalse(help_result.isError, help_result)
            self.assertEqual(json.loads(help_result.content[0].text)["operations"], [])
        self.run_scenario(run)

    def name_field(self, tab_id):
        fields = self.call("/api/forms", {"tabId": tab_id})["fields"]
        return next(field["value"] for field in fields if field.get("name") == "name")

    def test_caught_read_and_wait_failures_continue_but_writes_and_policy_still_stop(self):
        async def run(session, tab_id):
            # #568: unmet waits and a failed read raise in the script, which goes on.
            code = ("seen = []\n"
                    "for condition in ({'text': 'Never shown'}, {'target': '#missing'}, {'title': 'Never'}):\n"
                    "    try:\n        tab.wait_for(timeout=300, **condition)\n"
                    "    except TimedOut as error:\n        seen.append(type(error).__name__)\n"
                    "try:\n    tab.snapshot(target='e99999')\n"
                    "except KitsuneError as error:\n    seen.append(error.code)\n"
                    "tab.fill('#name', 'After the waits')\n"
                    "result = seen + [tab.wait_for(text='Orders', timeout=2000)['ok']]")
            continued = await session.call_tool("browser_run_python", {"code": code})
            self.assertFalse(continued.isError, continued)
            payload = json.loads(continued.content[0].text)
            self.assertEqual(payload["result"], ["TimedOut", "TimedOut", "TimedOut", "stale_ref", True])
            self.assertEqual([entry["status"] for entry in payload["operations"]],
                             ["failed", "failed", "failed", "failed", "ok", "ok"])
            self.assertEqual(self.name_field(tab_id), "After the waits")

            # Uncaught, the same wait ends the script as before.
            uncaught = await session.call_tool("browser_run_python", {
                "code": "print('progress')\ntab.wait_for(text='Never shown', timeout=300)\ntab.fill('#name', 'must not run')"})
            self.assertTrue(uncaught.isError, uncaught)
            payload = json.loads(uncaught.content[0].text)
            self.assertEqual(payload["code"], "script_operation_failed")
            self.assertIn("Timed out after 300ms", payload["failed_operation"]["error"])
            self.assertEqual((payload["output"], [entry["status"] for entry in payload["operations"]]),
                             ("progress\n", ["failed"]))

            # A failed write stops the script even when it is caught.
            code = ("tab.fill('#name', 'Before the write')\nprint('progress')\n"
                    "try:\n    tab.click('#missing')\n"
                    "except BaseException:\n    tab.fill('#name', 'must not run')\n")
            stopped = await session.call_tool("browser_run_python", {"code": code})
            self.assertTrue(stopped.isError, stopped)
            payload = json.loads(stopped.content[0].text)
            self.assertEqual((payload["code"], payload["failed_operation"]["code"]),
                             ("script_operation_failed", "not_found"))
            self.assertEqual((payload["output"], [entry["status"] for entry in payload["operations"]]),
                             ("progress\n", ["ok", "failed"]))
            self.assertEqual(self.name_field(tab_id), "Before the write")

            # So does the bridge's policy refusal of a read, which has no code.
            self.call("/api/set-policy", {"deny": ["blocked\\.test"]})
            code = ("try:\n"
                    f"    browser.request('/api/query', {{'tabId': {tab_id}, 'selector': 'h1', 'url': 'https://blocked.test/'}})\n"
                    "except BaseException:\n    tab.fill('#name', 'must not run')\n")
            refused = await session.call_tool("browser_run_python", {"code": code})
            self.assertTrue(refused.isError, refused)
            payload = json.loads(refused.content[0].text)
            self.assertEqual(payload["code"], "script_operation_failed")
            self.assertIn("URL denied by policy", payload["failed_operation"]["error"])
            self.assertEqual([entry["status"] for entry in payload["operations"]], ["failed"])
            self.assertEqual(self.name_field(tab_id), "Before the write")
        try:
            self.run_scenario(run)
        finally:
            self.call("/api/set-policy", {"deny": []})

    def test_reads_over_the_output_limit_are_cut_and_marked_not_failed(self):
        # #570: a page whose text is over the 16 KB output limit.
        long_site = harness.FixtureServer(_LongSite)
        self.addCleanup(long_site.stop)

        async def run(session, tab_id):
            async def python(code):
                reply = await session.call_tool("browser_run_python", {"code": code})
                self.assertFalse(reply.isError, reply)
                payload = json.loads(reply.content[0].text)
                self.assertIs(payload["ok"], True)
                self.assertIs(payload["truncated"], True, payload)
                self.assertGreater(payload["dropped_bytes"], 0)
                self.assertIn("not page-wide absence", payload["hint"])
                shown = len(payload["output"].encode())
                if "result" in payload:
                    shown += len(json.dumps(payload["result"], ensure_ascii=False).encode())
                self.assertGreater(shown, 15000, "usable content")
                self.assertLessEqual(shown, 16000)
                return payload

            selected = await python(f"tab.navigate({long_site.origin!r})\n"
                                    "tab.fill('#draft', 'keep this draft')\nresult = tab.text()")
            self.assertEqual(selected["operations"],
                             {"status": "ok", "tab_id": tab_id, "routes": ["/api/navigate", "/api/fill", "/api/page-text"]})
            self.assertTrue(selected["result"].startswith("배송과 반품 정책 안내 항목 0 참고 자료입니다. "), selected["result"][:80])
            # #630: a script reads the page whole, past the direct tool's 20,000 characters; only the
            # output limit cuts what is shown.
            self.assertNotIn("Page text was cut", selected["output"])
            printed = await python("print(tab.text())")
            self.assertIn(selected["result"][:5000], printed["output"], "print and result show the same start")
            snapshot = await python("print(tab.snapshot())\ntab.fill('#draft', 'after the read')")
            self.assertRegex(snapshot["output"], r"\[ref=e\d+\]")
            self.assertEqual(snapshot["operations"],
                             {"status": "ok", "tab_id": tab_id, "routes": ["/api/snapshot", "/api/fill"]})
            wrapped = await python("result = {'scope': 'page', 'evidence': tab.snapshot()}")
            self.assertTrue(wrapped["result"].startswith('{"scope": "page", "evidence": "'), wrapped["result"][:80])
            fields = self.call("/api/forms", {"tabId": tab_id})["fields"]
            self.assertEqual(next(field["value"] for field in fields if field.get("id") == "draft"), "after the read")
        self.run_scenario(run)

    def test_a_read_loop_over_the_call_limit_prints_what_it_collected(self):
        # #618: wap-144/wap-233 looped navigate + text and lost every page at the 101st call.
        async def run(session, tab_id):
            code = (f"tab.navigate({self.nav.origin + '/a'!r})\nrows = []\ntry:\n    while True:\n"
                    "        try:\n            rows.append(tab.text()[:6])\n        except KitsuneError:\n"
                    "            continue\nfinally:\n    print(len(rows), set(rows), browser.calls_left)")
            reply = await session.call_tool("browser_run_python", {"code": code, "timeout": 60})
            self.assertTrue(reply.isError)
            payload = json.loads(reply.content[0].text)
            self.assertEqual(payload["code"], "script_operation_limit", payload)
            self.assertEqual(payload["output"], "99 {'Bookma'} 0\n")
            self.assertIn("Nothing was written", payload["hint"])
            # #617: summarized, not 100 entries.
            self.assertEqual((payload["operations"]["count"], payload["operations"]["by_route"]),
                             (100, {"/api/navigate": 1, "/api/page-text": 99}))
            self.assertLess(len(json.dumps(payload["operations"])), 500)
        self.run_scenario(run)

    def test_a_loop_in_bounded_batches_reads_more_pages_than_one_script_may_and_a_deadline_keeps_its_result(self):
        # #782: the loop of docs/python-api.md, "Bounded batches", run as it is written there. 60
        # pages at two calls each are more than one script's 100 calls: the first script stops
        # itself at 49, and the second returns to the listing and goes on from there.
        def batch(listing, start):
            loop = docs_block("**Bounded batches:**")
            return loop.replace("https://example.com/listings", self.nav.origin + listing).replace("start = 0", f"start = {start}")

        async def run(session, tab_id):
            async def script(code, timeout):
                reply = await session.call_tool("browser_run_python", {
                    "code": f"tab = browser.tab({tab_id})\n" + code, "timeout": timeout})
                return reply.isError, json.loads(reply.content[0].text)

            failed, first = await script(batch("/listing", 0), 120)
            self.assertFalse(failed, first)
            self.assertEqual((first["result"]["next"], first["result"]["of"]), (49, 60))
            self.assertEqual(first["result"]["rows"], [f"Item {n}" for n in range(49)])
            self.assertEqual(first["operations"]["count"], 100)
            self.assertEqual(first["hint"], script_runner.REPEATED_READ_HINT)
            # The tab is on the last page the first script read, which lists nothing.
            failed, second = await script(batch("/listing", first["result"]["next"]), 120)
            self.assertFalse(failed, second)
            self.assertEqual(second["result"], {"next": 60, "of": 60, "rows": [f"Item {n}" for n in range(49, 60)]})

            # A deadline that comes anyway, during a slow page: the script ends as a timeout with the
            # result it had set, so the page it read is not lost and "next" says where to go on.
            slow = batch("/listing3", 0).replace("browser.seconds_left < 5", "browser.seconds_left < 1")
            failed, cut = await script(slow, 3)
            self.assertTrue(failed, cut)
            self.assertEqual(cut["code"], "script_timeout", cut)
            self.assertEqual(cut["result"], {"next": 1, "of": 3, "rows": ["Item 0"]})
            self.assertEqual([entry["status"] for entry in cut["operations"]], ["ok", "ok", "ok", "ok", "unknown"])
            self.assertIn("print or set result as you go", cut["hint"])
        asyncio.run(asyncio.wait_for(self.scenario(run), 240))  # 110 navigations: over run_scenario's minute when loaded

    def test_a_dismissed_confirm_is_reported_and_accepted_from_a_script(self):
        async def run(session, tab_id):
            async def python(code):
                reply = await session.call_tool("browser_run_python", {"code": code})
                self.assertFalse(reply.isError, reply)
                return json.loads(reply.content[0].text)

            dismissed = await python(f"tab.navigate({self.nav.origin + '/confirm'!r})\n"
                                     "tab.click('button')\nprint(tab.info()['title'])")
            self.assertEqual(dismissed["output"], "Jobs\n")
            self.assertEqual([(d["operation"], d["type"], d["auto_dismissed"]) for d in dismissed["dialogs"]],
                             [(1, "confirm", True)])
            self.assertIn("tab.handle_dialogs(accept=True)", dismissed["dialog_hint"])
            self.assertEqual(dismissed["operations"][1]["dialog"], "dismissed")

            accepted = await python("tab.handle_dialogs(accept=True)\ntab.click('button')\n"
                                    "print(tab.info()['title'])")
            self.assertEqual(accepted["output"], "Deleted\n")
            self.assertNotIn("dialog_hint", accepted)
            self.assertEqual(accepted["dialogs"][0]["response"], True)
            self.call("/api/handle-dialog", {"tabId": tab_id, "accept": None})
        self.run_scenario(run)

    def test_a_navigation_cut_by_the_deadline_is_a_timeout_and_the_script_still_prints(self):
        # #618: wap-247's deadline came during a navigate; everything read before it was lost.
        async def run(session, tab_id):
            code = (f"tab.navigate({self.nav.origin + '/a'!r})\nrows = []\ntry:\n    rows.append(tab.text()[:9])\n"
                    f"    tab.navigate({self.nav.origin + '/slow'!r})\nfinally:\n    print(rows)")
            reply = await session.call_tool("browser_run_python", {"code": code, "timeout": 2})
            self.assertTrue(reply.isError)
            payload = json.loads(reply.content[0].text)
            self.assertEqual((payload["code"], payload["output"]), ("script_timeout", "['Bookmarks']\n"), payload)
            self.assertEqual([entry["status"] for entry in payload["operations"]], ["ok", "ok", "unknown"])
            self.assertNotIn("failed_operation", payload)
            self.assertIn("Nothing was written", payload["hint"])
        self.run_scenario(run)

    def test_a_client_that_times_out_during_a_write_stops_the_script_and_the_next_reply_says_what_was_sent(self):
        # #775: Pi gave up after 60 s on a script that had 120 s, with a click in flight.
        async def run(session, tab_id):
            async def script(code, **kwargs):
                reply = await session.call_tool("browser_run_python", {
                    "code": f"tab = browser.tab({tab_id})\n" + code, "timeout": 60}, **kwargs)
                return json.loads(reply.content[0].text)

            self.assertTrue((await script(f"tab.navigate({self.nav.origin + '/draft'!r})"))["ok"])
            WRITES.clear()
            with self.assertRaises(McpError) as timed_out:
                await script("print('saving')\ntab.click('text=Save')\ntab.click('text=Delete')\nprint('done')",
                             read_timeout_seconds=timedelta(seconds=1.5))
            self.assertIn("Timed out", str(timed_out.exception))
            # As a TypeScript client does when its request times out.
            await session.send_notification(mcp_types.ClientNotification(mcp_types.CancelledNotification(
                params=mcp_types.CancelledNotificationParams(requestId=session._request_id - 1, reason="Request timed out"))))
            await asyncio.sleep(0.3)

            # The agent's next script, while the write is still in flight: what the lost one had sent.
            after = await script("result = browser.last_script['code']")
            self.assertEqual(after.get("result"), "client_cancelled", after)
            previous = after["previous_script"]
            self.assertEqual(previous["operations"], [{"route": "/api/click", "status": "unknown", "tab_id": tab_id}])
            self.assertEqual(previous["output"], "saving\n")
            self.assertIn("The one marked unknown was in flight and may have taken effect.", previous["hint"])
            self.assertIn("Do not replay that script: check the page", previous["hint"])

            # Checking the page, as the hint says: the write in flight took effect, and the one
            # after it was never sent. A replay of the script would have saved and deleted again.
            checked = await script("tab.wait_for(title='Saved', timeout=10000)\nresult = tab.info()['title']")
            self.assertEqual(checked.get("result"), "Saved", checked)
            self.assertNotIn("previous_script", checked, "told once")
            await asyncio.sleep(1)
            self.assertEqual(WRITES, ["/save"])
        self.run_scenario(run)

    def test_approval_stop_keeps_the_draft_and_does_not_offer_script_replay(self):
        self.call("/api/set-policy", {"ask": True})

        async def run(session, tab_id):
            code = (f"tab = browser.tab({tab_id})\n"
                    "tab.fill('#name', 'Keep this draft')\n"
                    "tab.submit_form('#order')\n"
                    "tab.fill('#name', 'must not run')")
            stopped = await session.call_tool("browser_run_python", {"code": code})
            self.assertTrue(stopped.isError, stopped)
            result = json.loads(stopped.content[0].text)
            self.assertEqual(result["failed_operation"]["code"], "needs_user")
            self.assertNotIn("confirmToken", result["failed_operation"]["state"])
            self.assertNotIn("resume_token", result)
            self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
            fields = self.call("/api/forms", {"tabId": tab_id})["fields"]
            self.assertEqual(next(field["value"] for field in fields if field.get("name") == "name"), "Keep this draft")
            self.assertEqual(self.call("/api/page-info", {"tabId": tab_id})["title"], "Python API")
            self.assertEqual(result["failed_operation"]["recovery_tool"], "browser_submit_form")
            described = await session.call_tool("browser_recover", {"action": "tool", "name": "browser_submit_form"})
            self.assertIn("inputSchema", json.loads(described.content[0].text))
            arguments = {"selector": "#order", "tab_id": tab_id}
            held = await session.call_tool("browser_recover", {"action": "tool",
                "name": "browser_submit_form", "arguments": arguments})
            self.assertTrue(held.isError, held)
            token = json.loads(held.content[0].text)["state"]["confirmToken"]
            # Disposable fixture: exercise the non-eliciting client's explicit approval step.
            submitted = await session.call_tool("browser_recover", {"action": "tool",
                "name": "browser_submit_form", "arguments": {**arguments, "confirm_token": token}})
            self.assertFalse(submitted.isError, submitted)
            done = await session.call_tool("browser_run_python", {
                "code": "tab.wait_for(title='Done'); result = tab.info()['url']"})
            self.assertFalse(done.isError, done)
            self.assertIn("name=Keep+this+draft", json.loads(done.content[0].text)["result"])
        try:
            self.run_scenario(run)
        finally:
            self.call("/api/set-policy", {"ask": False})

    # -- #572: a stale link ref after an in-script navigation ----------------

    async def page_a_refs(self, session, tab_id):
        """Open page A in the tab; the refs its snapshot lists, by `role "name"`."""
        read = await session.call_tool("browser_run_python", {
            "code": f"tab = browser.tab({tab_id}); tab.navigate({self.nav.origin + '/a'!r}); result = tab.snapshot()"})
        self.assertFalse(read.isError, read)
        return {label: ref for label, ref in re.findall(r'- (\w+ "[^"]*") \[ref=(e\d+)\]',
                                                         json.loads(read.content[0].text)["result"])}

    async def click_next_then(self, session, tab_id, old):
        """A script that follows page A's Next link to page B, then clicks a ref of page A."""
        refs = await self.page_a_refs(session, tab_id)
        code = (f"tab = browser.tab({tab_id})\ntab.click({refs['link \"Next\"']!r})\n"
                f"result = tab.click({refs[old]!r})")
        ran = await session.call_tool("browser_run_python", {"code": code})
        return refs[old], json.loads(ran.content[0].text)

    def title(self, tab_id):
        return self.call("/api/page-info", {"tabId": tab_id})["title"]

    def assert_stale(self, result, old, same_role=None):
        """The script stopped on the old ref as before #572: stale_ref, nothing followed."""
        self.assertEqual(result["code"], "script_operation_failed", result)
        failed = result["failed_operation"]
        self.assertEqual((failed["code"], failed["state"]["reason"], failed["state"]["ref"]),
                         ("stale_ref", "other_document", old), failed)
        # #783: the error names the script's snapshot as its hint does, not the direct tool.
        self.assertEqual(failed["error"], "stale ref, call tab.snapshot() again")
        self.assertNotIn("browser_", failed["hint"])
        self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
        self.assertNotIn("remapped", json.dumps(result))
        if same_role is None:
            self.assertNotIn("same_element", failed["state"])
        else:
            self.assertEqual(sorted(failed["state"]["same_element"]), ["name", "ref", "role"])
            self.assertEqual(failed["state"]["same_element"]["role"], same_role)

    def test_stale_ref_of_a_shared_nav_link_is_followed_and_reported(self):
        async def run(session, tab_id):
            old, result = await self.click_next_then(session, tab_id, 'link "Bookmarks"')
            self.assertTrue(result.get("ok"), result)
            remapped = result["result"]["remapped"]
            self.assertEqual({**remapped, "to": None}, {"from": old, "to": None, "role": "link", "name": "Bookmarks"})
            self.assertRegex(remapped["to"], r"^e\d+$")
            self.assertNotEqual(remapped["to"], old)
            self.assertEqual(result["operations"], [
                {"route": "/api/click", "status": "ok", "tab_id": tab_id},
                {"route": "/api/click", "status": "ok", "tab_id": tab_id, "remapped": remapped}])
            self.assertEqual(self.title(tab_id), "Bookmarks", "the link of page B was clicked")
            self.assertNotIn("follow", json.dumps(result["result"]))
        self.run_scenario(run)

    def test_stale_ref_without_one_same_link_to_the_same_destination_still_fails(self):
        async def run(session, tab_id):
            # No element with that name, two of them, a button with a lone namesake, and a link
            # with that name that leads elsewhere: nothing on page B is clicked.
            for old, same_role in (('link "Only here"', None), ('link "Twin"', None),
                                   ('button "Go"', "button"), ('link "Moved"', "link")):
                with self.subTest(old=old):
                    ref, result = await self.click_next_then(session, tab_id, old)
                    self.assert_stale(result, ref, same_role)
                    self.assertEqual(self.title(tab_id), "Page B")
        self.run_scenario(run)

    def test_stale_ref_of_a_removed_element_names_the_scripts_snapshot(self):
        async def run(session, tab_id):
            # #783: the error of a ref whose element the page removed, in the same document.
            read = await session.call_tool("browser_run_python", {
                "code": f"tab = browser.tab({tab_id}); tab.navigate({self.nav.origin + '/remove'!r}); result = tab.snapshot()"})
            refs = dict(re.findall(r'- button "(\w+)" \[ref=(e\d+)\]', json.loads(read.content[0].text)["result"]))
            ran = await session.call_tool("browser_run_python", {
                "code": f"tab = browser.tab({tab_id}); tab.click({refs['Remove']!r}); tab.click({refs['Gone']!r})"})
            self.assertTrue(ran.isError, ran)
            failed = json.loads(ran.content[0].text)["failed_operation"]
            self.assertEqual((failed["code"], failed["retryable"], failed["state"]["reason"], failed["state"]["ref"]),
                             ("stale_ref", True, "element_removed", refs["Gone"]), failed)
            self.assertEqual(failed["error"], "stale ref, call tab.snapshot() again")
            self.assertEqual(failed["hint"],
                             "The element was removed from the page; take a new tab.snapshot() and use its refs.")
        self.run_scenario(run)

    # -- #778: a ref whose element the page rendered again --------------

    REMOVED_HINT = "The element was removed from the page; take a new tab.snapshot() and use its refs."

    async def rendered_again(self, session, tab_id, render, name):
        """A script that reads /spa, then one that clicks its render button and the old ref of button name."""
        read = await session.call_tool("browser_run_python", {
            "code": f"tab = browser.tab({tab_id}); tab.navigate({self.nav.origin + '/spa'!r}); result = tab.snapshot()"})
        snapshot = json.loads(read.content[0].text)["result"]
        self.assertRegex(snapshot, r'- navigation "Channels" \[ref=e\d+\]\n(?:  .*\n)*? +- button "Inbox"')
        refs = dict(re.findall(r'- button "([^"]+)" \[ref=(e\d+)\]', snapshot))
        ran = await session.call_tool("browser_run_python", {
            "code": f"tab = browser.tab({tab_id}); tab.click({refs[render]!r}); tab.click({refs[name]!r})"})
        self.assertTrue(ran.isError, ran)
        result = json.loads(ran.content[0].text)
        failed = result["failed_operation"]
        self.assertEqual((failed["code"], failed["state"]["reason"], failed["state"]["ref"]),
                         ("stale_ref", "element_removed", refs[name]), failed)
        self.assertEqual([entry["status"] for entry in result["operations"]], ["ok", "failed"])
        self.assertNotIn("remapped", json.dumps(result))
        return refs[name], failed

    def test_a_removed_ref_names_the_one_element_the_page_lists_where_it_was(self):
        async def run(session, tab_id):
            old, failed = await self.rendered_again(session, tab_id, "Render again", "Inbox")
            same = failed["state"]["same_element"]
            self.assertEqual({**same, "ref": None}, {"ref": None, "role": "button", "name": "Inbox"})
            self.assertRegex(same["ref"], r"^e\d+$")
            self.assertNotEqual(same["ref"], old)
            self.assertEqual(failed["hint"], f'{self.REMOVED_HINT} The page lists one button "Inbox" where it was: '
                                             f'{same["ref"]}; retry with it if it is the element you meant.')
            # Nothing was clicked for the old ref; the offered one is the new button's.
            self.assertEqual(self.title(tab_id), "Channels")
            clicked = await session.call_tool("browser_run_python", {
                "code": f"tab = browser.tab({tab_id}); tab.click({same['ref']!r}); result = tab.info()['title']"})
            self.assertEqual(json.loads(clicked.content[0].text).get("result"), "Inbox opened", clicked)
            # The whole sidebar is another node with the same name: its buttons are where they were.
            old, failed = await self.rendered_again(session, tab_id, "Replace it", "Drafts")
            self.assertEqual(failed["state"]["same_element"]["name"], "Drafts", failed)
            self.assertNotEqual(failed["state"]["same_element"]["ref"], old)
        self.run_scenario(run)

    def test_a_removed_ref_without_one_element_where_it_was_fails_as_before(self):
        async def run(session, tab_id):
            # Two with its name, none, the only one elsewhere on the page, and its place renamed.
            for render in ("Add a folder", "Remove a folder", "Move a folder", "Switch"):
                with self.subTest(render=render):
                    _, failed = await self.rendered_again(session, tab_id, render, "Drafts")
                    self.assertNotIn("same_element", failed["state"])
                    self.assertEqual(failed["hint"], self.REMOVED_HINT)
            listed = await session.call_tool("browser_run_python", {"code": f"result = browser.tab({tab_id}).snapshot()"})
            self.assertIn('navigation "Direct messages"', json.loads(listed.content[0].text)["result"])
            # The moved one is there, once: its place is what differs.
            await self.rendered_again(session, tab_id, "Move a folder", "Drafts")
            listed = await session.call_tool("browser_run_python", {"code": f"result = browser.tab({tab_id}).snapshot()"})
            snapshot = json.loads(listed.content[0].text)["result"]
            self.assertEqual(snapshot.count('button "Drafts"'), 1)
            self.assertRegex(snapshot, r'- main "" \[ref=e\d+\]\n(?:  .*\n)*  - button "Drafts"')
        self.run_scenario(run)

    def test_a_removed_ref_is_named_to_a_direct_tool_and_a_users_tab_still_refuses_the_write(self):
        foreign = self.open_tab(self.nav.origin + "/spa")

        async def run(session, tab_id):
            read = await session.call_tool("browser_run_python", {
                "code": f"tab = browser.tab({tab_id}); tab.navigate({self.nav.origin + '/spa'!r}); result = tab.snapshot()"})
            refs = dict(re.findall(r'- button "([^"]+)" \[ref=(e\d+)\]', json.loads(read.content[0].text)["result"]))

            async def direct(target, element):
                return await session.call_tool("browser_recover", {
                    "action": "tool", "name": "browser_click", "arguments": {"target": target, "element": element}})
            self.assertFalse((await direct(refs["Render again"], "Render again")).isError)
            stale = await direct(refs["Inbox"], "Inbox")
            self.assertTrue(stale.isError, stale)
            failed = json.loads(stale.content[0].text)
            self.assertEqual((failed["code"], failed["state"]["reason"]), ("stale_ref", "element_removed"), failed)
            self.assertEqual(failed["error"], "stale ref, call browser_snapshot again")
            same = failed["state"]["same_element"]["ref"]
            self.assertEqual(failed["hint"], "The element was removed from the page; take a new browser_snapshot and use "
                             f'its refs. The page lists one button "Inbox" where it was: {same}; retry with it if it is '
                             "the element you meant.")
            self.assertEqual(self.title(tab_id), "Channels")

            # The user's tab: the agent reads it, the user renders the sidebar again, and the agent's
            # write with the old ref is refused as any write there is, before a ref is looked at.
            seen = await session.call_tool("browser_run_python", {"code": f"result = browser.tab({foreign}).snapshot()"})
            theirs = dict(re.findall(r'- button "([^"]+)" \[ref=(e\d+)\]', json.loads(seen.content[0].text)["result"]))
            self.assert_ok(self.call("/api/click", {"tabId": foreign, "ref": theirs["Render again"]}))
            refused = await session.call_tool("browser_run_python", {
                "code": f"browser.tab({foreign}).click({theirs['Inbox']!r})"})
            failed = json.loads(refused.content[0].text)["failed_operation"]
            self.assertEqual(failed["code"], "user_tab_read_only", failed)
            self.assertNotIn("same_element", json.dumps(failed))
            self.assertEqual(self.title(foreign), "Channels")
            # A read of that tab with the old ref is told the new one, as a read of any tab is.
            waited = await session.call_tool("browser_run_python", {
                "code": f"try:\n    browser.tab({foreign}).wait_for(target={theirs['Inbox']!r}, timeout=500)\n"
                        "except KitsuneError as error:\n    result = [error.code, error.result['state'].get('same_element', {}).get('name')]"})
            self.assertEqual(json.loads(waited.content[0].text).get("result"), ["stale_ref", "Inbox"], waited)
        self.run_scenario(run)

    # -- #780: what a read returns, and what a query takes --------------

    def test_a_mistaken_read_says_what_to_write_instead_and_that_works(self):
        async def run(session, tab_id):
            async def script(code):
                ran = await session.call_tool("browser_run_python", {"code": f"tab = browser.tab({tab_id})\n" + code})
                return json.loads(ran.content[0].text)

            self.assertTrue((await script(f"tab.navigate({self.nav.origin + '/rows2'!r})"))["ok"])
            # A wait without a condition, written for a pause.
            failed = await script("tab.wait_for(timeout=10000)")
            self.assertEqual(failed["code"], "script_error", failed)
            self.assertIn("ValueError: wait_for needs a condition: pass one of target, text,", failed["output"])
            self.assertIn("To pause without one, time.sleep(seconds)", failed["output"])
            self.assertEqual(failed["operations"], [])
            # The tab's id read from tab.info().
            failed = await script("result = tab.info()['id']")
            self.assertIn("tab.info() has no 'id'; the tab's id is tab.id. It describes the page: ", failed["output"])
            self.assertIn("readyState, ", failed["output"])
            # A query row's bounds read as tab.bounds(target)'s dict.
            shape = "a query row's bounds is [x, y, width, height]: x, y, width, height = row['bounds']"
            for read in ("['x']", ".get('x')"):
                failed = await script(f"result = tab.query('a', ['bounds'])[0]['bounds']{read}")
                self.assertEqual(failed["code"], "script_error", failed)
                self.assertIn(shape, failed["output"])
            # A ref asked of a query: the rows come without one, and the warning says where refs are.
            asked = await script("result = tab.query('a', ['ref', 'text'])")
            self.assertEqual(asked.get("result"), [{"tag": "a", "text": "Previous"}, {"tag": "a", "text": "Next"}], asked)
            self.assertIn("Query fields ref: no such field or attribute on any row; a query row has no ref: "
                          "tab.snapshot(target) and tab.find(text) list refs", asked["output"])
            # An action's `>> nth=` chain passed to a query, which a script can catch.
            caught = await script("try:\n    tab.query('a >> nth=1')\nexcept KitsuneError as error:\n"
                                  "    result = [error.code, error.hint]")
            self.assertEqual(caught["result"][0], "unsupported_selector", caught)
            self.assertIn(">> chains", caught["result"][1])
            self.assertTrue(caught["result"][1].endswith("For the nth match, index the rows: tab.query(css, limit=500)[n]."),
                            caught)
            # What each message says to write instead works.
            fixed = await script(
                "x, y, width, height = tab.query('a', ['bounds'])[0]['bounds']\n"
                "box = tab.bounds('a')\n"
                "ref = re.search(r'link \"Next\" \\[ref=(e\\d+)\\]', tab.snapshot(target='a >> nth=1')).group(1)\n"
                "time.sleep(0.1)\n"
                "result = [tab.id, [x, width] == [round(box['x']), round(box['width'])], "
                "tab.query('a')[1]['text'], tab.find('Next')[0]['ref'] == ref, tab.info()['title']]")
            self.assertEqual(fixed.get("result"), [tab_id, True, "Next", True, "Rows 2"], fixed)
        self.run_scenario(run)

    # -- #776: a target that may be missing --------------

    def test_a_script_pages_to_the_last_page_with_a_wait_it_can_catch_and_a_missed_click_still_stops(self):
        following = 'role=link[name="Next"]'

        async def run(session, tab_id):
            async def script(code):
                ran = await session.call_tool("browser_run_python", {"code": f"tab = browser.tab({tab_id})\n" + code})
                return ran.isError, json.loads(ran.content[0].text)

            def url():
                return self.call("/api/page-info", {"tabId": tab_id})["url"]

            # The last page has no Next link: the wait raises, the loop ends and the rows are returned.
            paged = (f"tab.navigate({self.nav.origin + '/rows1'!r})\nrows = []\n"
                     "while True:\n"
                     "    rows += [row['text'] for row in tab.query('li', ['text'])]\n"
                     f"    try:\n        tab.wait_for(target={following!r}, timeout=500)\n"
                     "    except KitsuneError as error:\n        ended = type(error).__name__\n        break\n"
                     f"    tab.click({following!r})\n"
                     "result = [rows, ended]")
            failed, result = await script(paged)
            self.assertFalse(failed, result)
            self.assertEqual(result["result"], [[f"Row {n}" for n in range(1, 6)], "TimedOut"])
            routes = [(entry["route"], entry["status"]) for entry in result["operations"]]
            self.assertEqual(routes.count(("/api/click", "ok")), 2)
            self.assertEqual(routes[-1], ("/api/wait-for-element", "failed"))
            self.assertEqual(url(), self.nav.origin + "/rows3")

            # Without the wait the click stops the script though it is caught, and says what to do.
            failed, stopped = await script(f"print('Row 5')\ntry:\n    tab.click({following!r})\n"
                                           "except Exception:\n    print('must not run')")
            self.assertTrue(failed, stopped)
            self.assertEqual((stopped["code"], stopped["failed_operation"]["code"]),
                             ("script_operation_failed", "not_found"), stopped)
            self.assertEqual(stopped["output"], "Row 5\n")
            self.assertEqual(stopped["hint"], script_runner.TARGET_MISS_HINT)

            # Two Next links to two pages: the wait raises ambiguous_target with both, and nothing is clicked.
            failed, result = await script(
                f"tab.navigate({self.nav.origin + '/rows-twice'!r})\n"
                f"try:\n    tab.wait_for(target={following!r}, timeout=500)\n"
                "except KitsuneError as error:\n"
                "    result = [error.code, [c['name'] for c in error.result['state']['candidates']]]")
            self.assertFalse(failed, result)
            self.assertEqual(result["result"], ["ambiguous_target", ["Next", "Next"]])
            # A CSS wait checks the first match only, as its help says: query counts them.
            failed, result = await script("result = [tab.wait_for(target='a', timeout=500)['found'], len(tab.query('a'))]")
            self.assertEqual(result.get("result"), [True, 2], result)
            failed, stopped = await script(f"try:\n    tab.click({following!r})\nexcept Exception:\n    print('must not run')")
            self.assertTrue(failed, stopped)
            self.assertEqual(stopped["failed_operation"]["code"], "ambiguous_target", stopped)
            self.assertEqual(stopped["output"], "")
            self.assertEqual(stopped["hint"], script_runner.AMBIGUOUS_TARGET_HINT)
            self.assertEqual(url(), self.nav.origin + "/rows-twice")
            # The script picks one of the wait's candidates by its ref.
            failed, result = await script(
                f"try:\n    tab.wait_for(target={following!r}, timeout=500)\n"
                "except KitsuneError as error:\n"
                "    tab.click(error.result['state']['candidates'][1]['ref'])\n"
                "result = tab.info()['url']")
            self.assertFalse(failed, result)
            self.assertEqual(result["result"], self.nav.origin + "/rows3")
        self.run_scenario(run)

    # -- #616: a stale field ref after returning to the same URL --------------

    async def field_then(self, session, tab_id, page, back_to, how="fill"):
        """A script that leaves page for a 404, goes to back_to, and writes to page's Search field ref."""
        read = await session.call_tool("browser_run_python", {
            "code": f"tab = browser.tab({tab_id}); tab.navigate({self.nav.origin + page!r}); result = tab.snapshot()"})
        old = re.search(r'textbox "Search" \[ref=(e\d+)\]', json.loads(read.content[0].text)["result"]).group(1)
        write = f"tab.fill({old!r}, 'transit')" if how == "fill" else f"tab.press('Enter', target={old!r})"
        code = (f"tab = browser.tab({tab_id})\ntab.navigate({self.nav.origin + '/search?q=transit'!r})\n"
                f"tab.navigate({self.nav.origin + back_to!r})\nresult = {write}")
        ran = await session.call_tool("browser_run_python", {"code": code})
        return old, json.loads(ran.content[0].text)

    def field_value(self, tab_id):
        return next(field.get("value") for field in self.call("/api/forms", {"tabId": tab_id})["fields"]
                    if field.get("label") == "Search" or (field.get("name") or "").startswith("q"))

    def test_a_field_ref_is_followed_back_on_the_same_url(self):
        # wap-258: the agent left the page, came back with tab.navigate and used the field's old ref.
        async def run(session, tab_id):
            old, result = await self.field_then(session, tab_id, "/search", "/search")
            self.assertTrue(result.get("ok"), result)
            remapped = result["result"]["remapped"]
            self.assertEqual({**remapped, "to": None}, {"from": old, "to": None, "role": "textbox", "name": "Search"})
            self.assertEqual(result["operations"][-1]["remapped"], remapped)
            self.assertEqual(self.field_value(tab_id), "transit")

            _, pressed = await self.field_then(session, tab_id, "/search", "/search", how="press")
            self.assertTrue(pressed.get("ok"), pressed)
            self.assertEqual(pressed["result"]["remapped"]["role"], "textbox")
        self.run_scenario(run)

    def test_a_field_ref_is_not_followed_to_another_url_or_another_field(self):
        async def run(session, tab_id):
            for page, back_to in (("/search", "/search2"), ("/flip", "/flip")):
                with self.subTest(page=page, back_to=back_to):
                    old, result = await self.field_then(session, tab_id, page, back_to)
                    self.assertEqual(result["code"], "script_operation_failed", result)
                    failed = result["failed_operation"]
                    self.assertEqual((failed["code"], failed["state"]["ref"]), ("stale_ref", old), failed)
                    self.assertEqual(sorted(failed["state"]["same_element"]), ["name", "ref", "role"])
                    self.assertNotIn("remapped", json.dumps(result))
                    self.assertEqual(self.field_value(tab_id), "")
        self.run_scenario(run)

    def test_a_not_found_in_a_script_names_the_tabs_methods_and_a_direct_call_the_tools(self):
        # #685: the code-first surface publishes neither browser_snapshot nor browser_wait_for.
        scripted = "take a new tab.snapshot(), or tab.wait_for(target=...) if the page is still updating"
        direct = "take a new browser_snapshot, or browser_wait_for the element if the page is still updating"

        async def run(session, tab_id):
            stopped = await session.call_tool("browser_run_python", {"code": "tab.click('#missing')"})
            failed = json.loads(stopped.content[0].text)["failed_operation"]
            self.assertEqual(failed["code"], "not_found")
            self.assertIn(scripted, failed["hint"])
            self.assertNotIn("browser_", failed["hint"])
            caught = await session.call_tool("browser_run_python", {
                "code": "try:\n    tab.snapshot(target='#missing')\nexcept KitsuneError as error:\n"
                        "    result = [error.code, error.hint]"})
            code, hint = json.loads(caught.content[0].text)["result"]
            self.assertEqual(code, "not_found")
            self.assertIn(scripted, hint)
            clicked = await session.call_tool("browser_recover", {"action": "tool",
                "name": "browser_click", "arguments": {"target": "#missing"}})
            self.assertTrue(clicked.isError, clicked)
            failed = json.loads(clicked.content[0].text)
            self.assertEqual(failed["code"], "not_found")
            self.assertIn(direct, failed["hint"])
        self.run_scenario(run)

    def test_a_direct_tool_does_not_follow_a_field_ref(self):
        async def run(session, tab_id):
            read = await session.call_tool("browser_run_python", {
                "code": f"tab.navigate({self.nav.origin + '/search'!r}); result = tab.snapshot()"})
            old = re.search(r'textbox "Search" \[ref=(e\d+)\]', json.loads(read.content[0].text)["result"]).group(1)
            await session.call_tool("browser_run_python", {"code": f"tab.navigate({self.nav.origin + '/search'!r})"})
            typed = await session.call_tool("browser_recover", {"action": "tool",
                "name": "browser_type", "arguments": {"target": old, "text": "transit"}})
            self.assertTrue(typed.isError, typed)
            failed = json.loads(typed.content[0].text)
            self.assertEqual((failed["code"], failed["state"]["same_element"]["role"]), ("stale_ref", "textbox"))
            self.assertNotIn("follow", failed["state"]["same_element"])
        self.run_scenario(run)

    def test_ref_from_another_tab_is_not_followed(self):
        async def run(session, tab_id):
            refs = await self.page_a_refs(session, tab_id)
            code = (f"other = browser.new_tab({self.nav.origin + '/b'!r})\nprint(other.id)\n"
                    f"other.click({refs['link \"Bookmarks\"']!r})")
            result = json.loads((await session.call_tool("browser_run_python", {"code": code})).content[0].text)
            other = int(result["output"])
            self.addCleanup(self.call, "/api/close-tab", {"tabId": other})
            failed = result["failed_operation"]
            self.assertEqual((failed["code"], failed["state"]["reason"]), ("stale_ref", "other_document"), failed)
            self.assertEqual(sorted(failed["state"]["same_element"]), ["name", "ref", "role"])
            self.assertNotIn("remapped", json.dumps(result))
            self.assertEqual((self.title(other), self.title(tab_id)), ("Page B", "Page A"))
        self.run_scenario(run)

    def test_stale_ref_on_a_tab_the_client_does_not_own_is_not_followed(self):
        foreign = self.open_tab(self.nav.origin + "/a")

        async def run(session, tab_id):
            old, result = await self.click_next_then(session, foreign, 'link "Bookmarks"')
            self.assert_stale(result, old, "link")
            self.assertEqual(self.title(foreign), "Page B")
        # The permission that lets a script write the tab does not make the tab the agent's.
        self.run_scenario(run, KITSUNE_USER_TABS="writable")

    def test_direct_tool_with_the_same_stale_ref_fails_as_before(self):
        async def run(session, tab_id):
            refs = await self.page_a_refs(session, tab_id)
            old = refs['link "Bookmarks"']
            clicked = await session.call_tool("browser_recover", {"action": "tool",
                "name": "browser_click", "arguments": {"target": refs['link "Next"'], "element": "Next"}})
            self.assertFalse(clicked.isError, clicked)
            stale = await session.call_tool("browser_recover", {"action": "tool",
                "name": "browser_click", "arguments": {"target": old, "element": "Bookmarks"}})
            self.assertTrue(stale.isError, stale)
            failed = json.loads(stale.content[0].text)
            self.assertEqual((failed["code"], failed["state"]["reason"]), ("stale_ref", "other_document"), failed)
            # #783: only a script's error is reworded; the direct tool keeps the extension's.
            self.assertEqual(failed["error"], "stale ref, call browser_snapshot again")
            same = failed["state"]["same_element"]
            self.assertEqual({**same, "ref": None}, {"ref": None, "role": "link", "name": "Bookmarks"})
            self.assertIn(f'The same link "Bookmarks" here is {same["ref"]}; retry with it.', failed["hint"])
            self.assertNotIn("remapped", failed)
            self.assertEqual(self.title(tab_id), "Page B")
        self.run_scenario(run)

    def test_ask_before_act_still_holds_a_stale_ref_instead_of_following_it(self):
        self.call("/api/set-policy", {"ask": True})

        async def run(session, tab_id):
            old, result = await self.click_next_then(session, tab_id, 'link "Bookmarks"')
            self.assertEqual(result["code"], "script_operation_failed", result)
            failed = result["failed_operation"]
            self.assertEqual((failed["code"], failed["state"]["detail"], failed["state"]["params"]["ref"]),
                             ("needs_user", "confirmation_required", old), failed)
            self.assertNotIn("remapped", json.dumps(result))
            self.assertEqual(self.title(tab_id), "Page B")
        try:
            self.run_scenario(run)
        finally:
            self.call("/api/set-policy", {"ask": False})
