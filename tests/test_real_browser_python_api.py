"""The Python API (kitsune.connect) against a real bridge and headless browser.

Opt-in through KITSUNE_E2E_BROWSER; uses only the isolated real_browser_harness profile.
"""
from http.server import BaseHTTPRequestHandler
import os
import re
from unittest.mock import patch
import warnings

import kitsune
from kitsune import bridge_client, bridge_control, tools
import real_browser_harness as harness

PAGE = """<!doctype html><title>Python API</title>
<h1>Orders</h1>
<form id=order action="/done" method=get>
  <label>Name <input id=name name=name></label>
  <label><input type=checkbox id=agree name=agree> Agree</label>
  <select id=size name=size><option value=s>Small</option><option value=l>Large</option></select>
  <button id=save type=button>Save</button>
  <button type=submit>Send</button>
</form>
<p id=status>Idle</p>
<button class=twin>One</button><button class=twin>Two</button>
<button id=log>Log</button>
<script>
window.appState = 'ready';
document.getElementById('save').addEventListener('click', () => {
  document.getElementById('status').textContent = 'Saved ' + document.getElementById('name').value;
});
document.getElementById('log').addEventListener('click', () => console.warn('kitsune-python'));
</script>
"""
DONE = "<!doctype html><title>Done</title><p>Thanks</p>"
DEALS = '<!doctype html><title>Deals</title><a href="/deals/48">Radiant Solar</a>'
DEAL = "<!doctype html><title>Deal 48</title><p>Radiant Solar - Custom</p>"
# #613: a listing whose first <article> (the host panel) has over 100 characters of text.
LISTING = ("<!doctype html><title>Listing</title><main>"
           "<article><h2>Hosted by Rob</h2><p>" + "Travel, beaches, dogs, water, boats. " * 5 + "</p></article>"
           "<article><h2>Price</h2><p>$206.54 per night</p></article>"
           "<article><h2>Reviews</h2><p>Great stay</p></article></main>"
           "<footer>Footer note</footer>"
           '<p class="bio">' + "long " * 100 + "</p>")
# #699: the benchmark's `shadow` task. The chosen plan is shown only in an <output>; the plans are
# buttons in a shadow root. After the form: state by role, in block children, empty and hidden,
# under a dialog and a button whose names do not hold its text, and with a label of its own.
ANNUAL = "Team, annual ($120/yr)"
SHADOW = """<!doctype html><meta charset=utf-8><title>shadow</title><h1>Shadow</h1>
<form method="post"><plan-picker></plan-picker><input type="hidden" name="plan">
<p>Selected: <output id="chosen">none</output></p><button>Subscribe</button>
<script>customElements.define('plan-picker',class extends HTMLElement{connectedCallback(){
const r=this.attachShadow({mode:'open'});
r.innerHTML='<style>button{display:block;margin:.4em 0;font:inherit}</style><p>Choose a plan</p>'+
[['team-monthly','Team, monthly ($12/mo)'],['team-annual','Team, annual ($120/yr)'],
['business-annual','Business, annual ($300/yr)']]
.map(([v,t])=>`<button type="button" data-v="${v}">${t}</button>`).join('');
for(const b of r.querySelectorAll('button'))b.onclick=()=>{
document.querySelector('[name=plan]').value=b.dataset.v;chosen.textContent=b.textContent}}});</script></form>
<div role="alert"><p>Card declined.</p><p>Try another card.</p></div>
<div role="status"></div><div role="alert" hidden>Hidden alert</div>
<div role="log" style="display:none">Hidden log</div>
<div role="dialog" tabindex="-1" aria-label="Payment"><div role="alert">Card expired.</div><button>Pay</button></div>
<button aria-label="Notifications"><span role="status">3 new</span></button>
<div role="status" aria-label="Cart">3 items</div>"""


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        pages = {"/deals": DEALS, "/deals/48": DEAL, "/listing": LISTING, "/shadow": SHADOW}
        data = (DONE if self.path.startswith("/done") else pages.get(self.path, PAGE)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class RealBrowserPythonApiTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Site)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def setUp(self):
        # Point the library at this class's bridge, as KITSUNE_HTTP_PORT and KITSUNE_TOKEN would.
        url = f"http://127.0.0.1:{self.bridge.http_port}"
        token = self.bridge.auth()["Authorization"].removeprefix("Bearer ")
        for patcher in (patch.object(bridge_client, "BRIDGE", url), patch.object(bridge_control, "BRIDGE", url),
                        patch.object(bridge_client, "HTTP_PORT", self.bridge.http_port),
                        patch.dict(os.environ, {"KITSUNE_TOKEN": token})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.browser = kitsune.connect()
        self.tab = self.browser.new_tab(self.site.origin + "/")
        self.addCleanup(self.tab.close)

    def test_reads_and_actions_on_a_background_tab(self):
        listed = {tab["id"]: tab for tab in self.browser.tabs()}
        self.assertIs(listed[self.tab.id]["owned"], True)
        self.assertIs(listed[self.tab.id]["active"], False, "the new tab opened in the background")
        self.assertEqual(self.tab.info()["title"], "Python API")
        save = re.search(r'button "Save" \[ref=(e\d+)\]', self.tab.snapshot()).group(1)

        self.assertTrue(self.tab.fill("#name", "Ada")["ok"])
        self.assertTrue(self.tab.check("#agree")["ok"])
        self.assertTrue(self.tab.select_option("#size", "Large", by_text=True)["ok"])
        clicked = self.tab.click(save, expect={"text": "Saved Ada"})
        self.assertIs(clicked["outcome"]["met"], True, clicked)

        self.assertIn("Saved Ada", self.tab.text())
        self.assertIn("Saved Ada", self.tab.html("#status"))
        self.assertIn("Orders", self.tab.markdown())
        self.assertEqual([item["value"] for item in self.tab.query("#size option", fields=["value"])], ["s", "l"])
        self.assertIn("name", [field.get("name") for field in self.tab.forms()])
        self.assertEqual(self.tab.evaluate("() => [document.getElementById('agree').checked, "
                                           "document.getElementById('size').value]"), [True, "l"])
        self.assertTrue(self.tab.screenshot().startswith(b"\x89PNG"))
        batch = self.browser.batch([{"action": "pageText"}], tab=self.tab)
        self.assertIn("Saved Ada", batch["results"][0]["text"])

    def test_a_default_snapshot_shows_the_state_an_action_changed(self):
        # #699: without text lines, a snapshot still lists an <output> and role=status/alert/log
        # with their text, so the text an action's result showed is in the next tab.snapshot().
        self.tab.navigate("/shadow")
        before = self.tab.snapshot()
        self.assertEqual([re.sub(r" \[ref=e\d+\]", "", line) for line in before.splitlines()], [
            '- heading "Shadow" [level=1]',
            '- form ""',
            '  - button "Team, monthly ($12/mo)"',
            f'  - button "{ANNUAL}"',
            '  - button "Business, annual ($300/yr)"',
            '  - status "none"',
            '  - button "Subscribe"',
            '- alert "Card declined. Try another card."',
            '- dialog "Payment"',
            '  - alert "Card expired."',
            '  - button "Pay"',
            '- button "Notifications"',
            '  - status "3 new"',
            '- status "3 items"',
        ])

        clicked = self.tab.click(re.search(rf'button "{re.escape(ANNUAL)}" \[ref=(e\d+)\]', before).group(1))
        self.assertIn(f'- text "{ANNUAL}"', clicked["snapshot"])
        after = self.tab.snapshot()
        self.assertEqual(after, before.replace('status "none"', f'status "{ANNUAL}"'), "same lines and refs")

        # With text lines the state is its text line, once; a role= selector names the <output>.
        readable = self.tab.snapshot(text=True)
        self.assertEqual(readable.count(f'- text "{ANNUAL}"'), 1, readable)
        self.assertNotRegex(readable, r"- (status|alert|log) ")
        self.assertRegex(self.tab.snapshot(f'role=status[name="{ANNUAL}"]'),
                         rf'^- status "{re.escape(ANNUAL)}" \[ref=e\d+\]$')
        # A labelled state line is named by its text, but a role= selector's name is the label.
        self.assertRegex(self.tab.snapshot('role=status[name="Cart"]'), r'^- status "3 items" \[ref=e\d+\]$')
        with self.assertRaises(kitsune.KitsuneError) as raised:
            self.tab.snapshot('role=status[name="3 items"]')
        self.assertEqual(raised.exception.code, "not_found")

    def test_query_returns_the_rows_an_explicit_limit_asked_for(self):
        # #633: without a truncation warning; the default limit's is in test_real_browser_query_warnings.
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            values = self.tab.query("#size option", fields=["value"], limit=1)
        self.assertEqual([item["value"] for item in values], ["s"])
        self.assertEqual([item["value"] for item in self.tab.query("#size option", fields=["value"], limit=2)],
                         ["s", "l"])

    def test_text_reads_the_whole_page_not_its_first_article(self):
        self.tab.navigate("/listing")
        text = self.tab.text()
        for part in ("Hosted by Rob", "$206.54 per night", "Great stay", "Footer note"):
            self.assertIn(part, text)
        self.assertEqual(self.browser.request("/api/page-text", {"tabId": self.tab.id, "selector": "article"})
                         ["text"].split("\n")[0], "Hosted by Rob", "a selector still scopes the read")

    def test_query_warns_when_a_field_was_clipped(self):
        self.tab.navigate("/listing")
        with self.assertWarnsRegex(UserWarning, r"Query fields were clipped \(text in 1 rows\).*tab\.markdown"):
            [bio] = self.tab.query(".bio", fields=["text"])
        self.assertEqual(len(bio["text"]), 400)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            self.tab.query("h2", fields=["text"])

    def test_host_client_is_shared(self):
        client = bridge_client.BridgeClient()
        browser = kitsune.Browser(client)
        tab = browser.new_tab(self.site.origin + "/")
        self.addCleanup(self.browser.tab(tab.id).close)
        with patch.object(tools, "client", client):
            self.assertTrue(tools.browser_type(selector="#name", text="Direct", clear=True, tab_id=tab.id)["ok"])
        self.assertEqual(next(field["value"] for field in tab.forms() if field.get("name") == "name"), "Direct")
        kitsune.Browser(client).tab(tab.id).fill("#name", "Python")
        self.assertEqual(next(field["value"] for field in tab.forms() if field.get("name") == "name"), "Python")
        self.assertTrue(next(item["owned"] for item in browser.tabs() if item["id"] == tab.id))

    def test_storage_console_tabs_windows_and_tags(self):
        self.tab.local_storage.set("theme", "dark")
        self.assertEqual(self.tab.local_storage.get("theme"), "dark")
        self.assertEqual(self.tab.local_storage.items(), {"theme": "dark"})
        self.tab.local_storage.clear()
        self.assertIsNone(self.tab.local_storage.get("theme"))

        self.tab.watch_console()
        self.tab.click("#log")  # the page's own console, which watch_console records
        self.assertIn("kitsune-python", [log.get("message") for log in self.tab.console_logs()])
        # evaluate runs in the extension's content-script world: the page's DOM, not its globals.
        self.assertEqual(self.tab.evaluate("() => typeof window.appState"), "undefined")
        self.assertEqual(self.tab.evaluate("() => window.wrappedJSObject.appState"), "ready")
        self.assertEqual(self.tab.computed_style("#status", ["display"]), {"display": "block"})
        self.assertEqual(self.tab.meta()["title"], "Python API")

        copy = self.tab.duplicate()
        self.addCleanup(copy.close)
        self.assertNotEqual(copy, self.tab)
        self.assertIs({tab["id"]: tab for tab in self.browser.tabs()}[copy.id]["owned"], True)
        self.assertIn(self.tab.id, [tab["id"] for window in self.browser.windows.list() for tab in window["tabs"]])

        self.tab.tag("orders")
        self.addCleanup(self.browser.tags.remove, "orders")
        self.assertEqual(self.browser.tags.tab("orders"), self.tab)
        self.assertEqual(self.browser.tags.list()["orders"], self.tab.id)

    def test_failures_raise_their_codes(self):
        with self.assertRaises(kitsune.KitsuneError) as raised:
            self.tab.click(".twin")
        self.assertEqual((raised.exception.code, raised.exception.retryable), ("ambiguous_target", False))
        self.assertTrue(self.tab.click(".twin", first=True)["ok"])
        with self.assertRaises(kitsune.TimedOut):
            self.tab.wait_for(text="Never shown", timeout=300)

    def test_navigate_resolves_a_relative_url_and_refuses_a_malformed_one(self):
        # #571: query reports the resolved href of a link matched by its relative attribute.
        origin = self.site.origin
        self.assertTrue(self.tab.navigate("/deals")["ok"])
        self.assertEqual(self.tab.info()["url"], origin + "/deals")
        [link] = self.tab.query('a[href^="/deals/"]', fields=["text", "href"])
        self.assertEqual((link["text"], link["href"]), ("Radiant Solar", origin + "/deals/48"))

        with self.assertRaises(kitsune.KitsuneError) as raised:
            self.tab.navigate(origin + link["href"])
        error = raised.exception
        self.assertEqual((error.code, error.retryable, error.state),
                         ("invalid_url", False, {"url": f"{origin}{origin}/deals/48"}))
        self.assertIn("query's href and src values are already absolute", error.hint)
        self.assertEqual(self.tab.info()["url"], origin + "/deals", "nothing was loaded")

        self.browser.request("/api/set-policy", {"deny": [re.escape(origin) + "/done"]})
        self.addCleanup(self.browser.request, "/api/set-policy", {"deny": []})
        with self.assertRaisesRegex(kitsune.KitsuneError, "URL denied by policy .*/done"):
            self.tab.navigate("/done")
        self.assertEqual(self.tab.info()["url"], origin + "/deals", "the URL policy read the resolved URL")

        self.assertEqual(self.tab.navigate("/deals/48")["url"], origin + "/deals/48")
        self.assertEqual((self.tab.info()["url"], self.tab.info()["title"]), (origin + "/deals/48", "Deal 48"))
        self.assertEqual(self.tab.navigate(link["href"])["url"], origin + "/deals/48")

        with patch.object(tools, "client", bridge_client.BridgeClient()):  # the MCP tool, on the same route
            self.assertEqual(tools.browser_navigate("../deals", tab_id=self.tab.id)["url"], origin + "/deals")
            refused = tools.browser_navigate(origin + link["href"], tab_id=self.tab.id)
        self.assertEqual((refused["code"], refused["retryable"]), ("invalid_url", False), refused)
        self.assertEqual(self.tab.info()["url"], origin + "/deals")

        blank = self.browser.new_tab("about:blank")
        self.addCleanup(blank.close)
        with self.assertRaises(kitsune.KitsuneError) as raised:
            blank.navigate("/deals/48")
        self.assertEqual(raised.exception.code, "invalid_url", "about:blank has nothing to resolve a path against")

    def test_a_held_submit_runs_once_confirm_approves_it(self):
        self.browser.request("/api/set-policy", {"ask": True})
        self.addCleanup(self.browser.request, "/api/set-policy", {"ask": False})
        with self.assertRaises(kitsune.ConfirmationRequired) as raised:
            self.tab.submit_form("#order")
        self.assertTrue(raised.exception.token)
        self.assertEqual(self.tab.info()["title"], "Python API", "nothing ran")

        reasons = []
        approving = kitsune.connect(confirm=lambda held: reasons.append((held.detail, held.hold_reason)) or True)
        result = approving.tab(self.tab.id).submit_form("#order", expect={"url": "/done"})
        self.assertIs(result["outcome"]["met"], True, result)
        self.assertEqual(reasons, [("confirmation_required", "submit")])
        self.tab.wait_for(text="Thanks")

    def test_a_bridge_of_another_build_is_left_running(self):
        with patch.object(bridge_client, "BRIDGE_BUILD", "0.0.0+another"), \
                self.assertRaises(kitsune.ConnectionFailed) as raised:
            kitsune.connect()
        self.assertEqual(raised.exception.code, "bridge_version_mismatch")
        self.assertEqual(self.bridge.status()["extension_connected"], True, "the bridge still runs")
