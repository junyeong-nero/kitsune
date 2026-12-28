"""Playwright selector targets (#219, #240), hover scrolling (#220) and equivalent matches (#573),
in a real browser.

Opt-in and built on tests/real_browser_harness.py, which documents how to run it.
tests/playwright_selectors.cjs and tests/hover_scroll.cjs check the same rules on a mocked
DOM; here Firefox's own CSS parser, layout and scrolling decide. The fixture is shaped after
the benchmark's ui-select, ui-table and ui-infinite pages, and its list loads ten more items
whenever its last item scrolls into view inside the list's own scroll container.
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
import re
import time
import unittest

from kitsune import script_runner
import real_browser_harness as harness

PAGE = """<!doctype html><meta charset="utf-8"><title>selectors</title>
<ul role="listbox" id="countries"><li role="option">캐나다</li><li role="option">베트남</li></ul>
<select hidden><option>베트남</option></select>
<table><tr><td>USB 허브</td><td><input type="checkbox" id="usb"></td></tr>
<tr><td>키보드</td><td><input type="checkbox" id="kb"></td></tr></table>
<button id="p1">1</button><button id="p2">2</button><button id="p12">12</button>
<p><a id="policy" href="#policy">공식 정책 — 2027년 <b>현재</b> 적용</a></p>
<input type="checkbox" id="mic"><label for="mic">마이크 선택</label>
<input type="password" id="pw" value="hunter2-secret">
<div id="outer" style="height: 300px; overflow: auto">
  <div style="height: 200px">header</div>
  <ul id="feed" style="height: 120px; overflow: auto; margin: 0"></ul>
  <div style="height: 2000px"></div>
</div>
<script>
  // Logged on the root element, where the extension's /api/js can read and reset them.
  const log = (name, entry) => {
    const list = JSON.parse(document.documentElement.dataset[name] || '[]');
    document.documentElement.dataset[name] = JSON.stringify([...list, entry]);
  };
  document.addEventListener('click', event => log('clicked', event.target.id || event.target.textContent), true);
  document.addEventListener('mousemove', event => {
    const r = event.target.getBoundingClientRect();
    log('hovered', { id: event.target.id, inside: event.clientY >= r.top && event.clientY <= r.bottom });
  }, true);
  const feed = document.getElementById('feed');
  function more() {
    const start = feed.children.length;
    for (let i = start + 1; i <= start + 10; i++) {
      const li = document.createElement('li');
      li.id = 'item' + i;
      li.style.height = '30px';
      li.innerHTML = `계약서 #${i} <button>저장</button>`;
      feed.append(li);
    }
    observer.observe(feed.lastElementChild);
  }
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) if (entry.isIntersecting) { observer.unobserve(entry.target); more(); }
  }, { root: feed });
  more();
</script>"""

# #240: the gallery, table and meeting-notes forms. No redacted content, so XPath runs.
GALLERY = """<!doctype html><meta charset="utf-8"><title>gallery</title>
<img id="puzzle" alt="왜곡된 문자 퍼즐" width="40" height="20">
<div id="grid"><div id="cell1-wrap"><button aria-label="1번 칸"><img alt="1번 칸 그림" width="20" height="20"></button></div>
<button id="cell2" aria-label="2번 칸"><img alt="2번 칸 그림" width="20" height="20"></button></div>
<section id="stock"><h2>재고 표</h2><p>사과 3개</p></section>
<input type="checkbox" id="mic"><label for="mic">마이크 선택</label>
<span id="t71">#71 완료</span> <span id="t8">#8 진행</span>
<button id="save68" aria-label="회의록 #68 저장">저장</button><button id="save66">회의록 #66 저장</button>"""

# #240: a sign-in form in a shadow root; ?value gives its password field a value attribute.
SHADOW = """<!doctype html><meta charset="utf-8"><title>shadow</title>
<h2>Sign in</h2><div id="host"></div>
<script>
  document.getElementById('host').attachShadow({ mode: 'open' }).innerHTML =
    '<form class="in-shadow"><input type="password" id="pw"' + (location.search ? ' value="hunter2"' : '') + '></form>';
</script>"""

# #573: the job board's two links to one posting and the heading that holds a link's text, next
# to matches that only look alike. Clicks are logged and cancelled, so the page stays.
EQUIVALENT = """<!doctype html><meta charset="utf-8"><title>equivalent</title>
<a id="job-title" class="title" href="/jobs/46/">Data Science Intern</a>
<a id="job-view" class="btn" href="/jobs/46/">View</a>
<h2 id="schedule-heading">View Student Schedule by Course Section</h2>
<a id="schedule-link" href="/schedule">View Student Schedule</a>
<a id="blank1" href="/blank">Blank</a> <a id="blank2" href="/blank" target="_blank">Blank</a>
<a id="handler1" href="/handler">Handler</a> <a id="handler2" href="/handler" onclick="window.tracked = 1">Handler</a>
<a id="edit1" href="/edit/1">Edit</a> <a id="edit2" href="/edit/2">Edit</a>
<a id="delete1" href="/account/delete">Delete account</a> <a id="delete2" href="/account/delete">Delete account</a>
<input id="first-name"> <input id="last-name">
<button id="jane"><div>Jane Smith</div><div>Jane Smith</div></button>
<button id="flight"><div>Flight Search</div><div>agent1</div></button>
<button id="ann1"><div>Ann Lee</div></button><button id="ann2"><div>Ann Lee</div></button>
<div id="region" tabindex="-1"><p>Kim Park</p><p>Kim Park</p></div>
<div id="posts"></div>
<script>
  const posts = document.getElementById('posts');
  for (let i = 0; i < 60; i++) {
    posts.insertAdjacentHTML('beforeend', `<h3><a id="post${i}" href="/post/${i}">Post ${i}</a></h3>`);
  }
  const log = (name, id) => {
    const list = JSON.parse(document.documentElement.dataset[name] || '[]');
    document.documentElement.dataset[name] = JSON.stringify([...list, id]);
  };
  document.addEventListener('click', event => { log('clicked', event.target.id); event.preventDefault(); }, true);
  document.addEventListener('mouseover', event => log('hovered', event.target.id), true);
</script>"""
EQUIVALENT_STATE = """JSON.stringify({clicked: JSON.parse(document.documentElement.dataset.clicked || '[]'),
    hovered: JSON.parse(document.documentElement.dataset.hovered || '[]'),
    values: Array.from(document.querySelectorAll('input'), input => input.value)})"""

STATE = """JSON.stringify({clicked: JSON.parse(document.documentElement.dataset.clicked || '[]'),
    hovered: JSON.parse(document.documentElement.dataset.hovered || '[]'),
    items: document.getElementById('feed').children.length, feedTop: document.getElementById('feed').scrollTop})"""
RESET = "document.documentElement.dataset.clicked = '[]'"


MISS_PAGE = """<!doctype html><title>Miss diagnostics</title><link href="/other" rel="help">
<aside>Sidebar</aside><a href="#test">Test</a>
<button aria-label="Add"><svg></svg></button><div role="button" aria-label="Item: Demo">Demo</div>
<button hidden aria-label="Private"></button>
<button aria-label="Duplicate"></button><button aria-label="Duplicate"></button>
<script>document.addEventListener('click', () => document.body.dataset.clicked = 'yes')</script>"""


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        body = {"/gallery": GALLERY, "/shadow": SHADOW, "/equivalent": EQUIVALENT,
                "/miss": MISS_PAGE}.get(path, PAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _SuiteBridge:
    """The script host's bridge client (script_runner.run_python), over the suite's own bridge."""

    def __init__(self, call):
        self.call = call

    def request(self, method, route, *, json=None, **_):
        return self.call(route, json)


class RealBrowserPlaywrightSelectorTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = harness.FixtureServer(_Page)
        cls.addClassCleanup(cls.page.stop)
        super().setUpClass()

    def state(self, tab):
        return json.loads(self.call("/api/js", {"tabId": tab, "code": STATE})["result"])

    def test_selector_hints_never_activate_the_suggested_target(self):
        tab = self.open_tab(self.page.origin + "/miss")
        for selector, alternative in [('complementary', 'aside'), ('link[href="#test"]', 'a[href='),
                                      ('button[aria-label="Item: Demo"]', 'role=button'),
                                      ('text=Add', 'role=button')]:
            with self.subTest(selector=selector):
                result = self.call('/api/click', {'tabId': tab, 'selector': selector})
                self.assert_error(result, 'not_found', True)
                self.assertIn(alternative, result['hint'])
        for selector in ('text=Private', 'text=Duplicate', 'text=Absent'):
            with self.subTest(selector=selector):
                result = self.call('/api/click', {'tabId': tab, 'selector': selector})
                self.assert_error(result, 'not_found', True)
                self.assertNotIn('role=button', result['hint'])
        clicked = self.call('/api/js', {'tabId': tab, 'code': "document.body.dataset.clicked || 'no'"})
        self.assertEqual(clicked['result'], 'no')
        stopped = asyncio.run(script_runner.run_python(
            "tab.click('button[aria-label=Add]')\ntab.click('text=Add')", _SuiteBridge(self.call), tab_id=tab))
        self.assertIn('role=button', stopped['failed_operation']['hint'])
        self.assertIn('do not replay', stopped['hint'].lower())

    def test_reported_selectors_click_their_one_target(self):
        tab = self.open_tab(self.page.origin + "/")
        cases = [
            ("text=베트남", "베트남"),
            ('role=option[name="캐나다"]', "캐나다"),
            ('[role=option]:has-text("베트남")', "베트남"),
            ('button:text-is("2")', "p2"),
            ('internal:role=button[name="2"s]', "p2"),
            ('table tr:has-text("USB 허브") input[type=checkbox]', "usb"),
            ("text=공식 정책 — 2027년 현재 적용", "policy"),
            ('role=checkbox[name="마이크 선택"]', "mic"),
        ]
        for selector, target in cases:
            with self.subTest(selector):
                self.call("/api/js", {"tabId": tab, "code": RESET})
                self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": selector, "includeSnapshot": False}))
                self.assertEqual(self.state(tab)["clicked"], [target])

    def test_selector_contract_matrix_uses_the_browser_css_parser(self):
        tab = self.open_tab(self.page.origin + "/")
        snapshot = self.call("/api/snapshot", {"tabId": tab})["snapshot"]
        ref = re.search(r'- button "2" \[ref=(e\d+)\]', snapshot).group(1)
        extended = ['button:text-is("2")', 'role=button[name="2"]', 'text="2"']
        for selector in ["#p2", ref, *extended]:
            self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": selector, "includeSnapshot": False}))
            scoped = self.call("/api/snapshot", {"tabId": tab, "selector": selector})
            self.assertIn('button "2"', scoped.get("snapshot", ""), scoped)
        # Element waits resolve what actions resolve (#723); query stays CSS only.
        for selector in ("#p2", ref, *extended, "#p2 >> nth=0"):
            self.assert_ok(self.call("/api/wait-for-element", {"tabId": tab, "selector": selector, "timeout": 100}))
        query = self.call("/api/query", {"tabId": tab, "selector": "#p2", "fields": ["id"]})
        self.assertEqual(query["items"], [{"tag": "button", "id": "p2"}])
        # A ref is not a query handle; it is reported instead of matching nothing (#691).
        for selector in (ref, f"[ref={ref}]"):
            self.assert_error(self.call("/api/query", {"tabId": tab, "selector": selector}), "unsupported_selector", False)
        # Nor is it an attribute, as snapshots print it (#691).
        for selector in (f"[ref={ref}]", f"button[ref='{ref}']"):
            rejected = self.call("/api/click", {"tabId": tab, "selector": selector, "includeSnapshot": False})
            self.assert_error(rejected, "unsupported_selector", False)
            self.assertIn(f"use the ref on its own, {ref}", rejected["error"])
        for selector in [*extended, 'button:has-text("2")', "#p2 >> nth=0"]:
            rejected = self.call("/api/query", {"tabId": tab, "selector": selector})
            self.assert_error(rejected, "unsupported_selector", False)
            self.assertIn("tab.query", rejected["hint"])
            self.assertIn("CSS", rejected["hint"])
        # An extended form with several matches is as strict as the click after it.
        ambiguous = self.call("/api/wait-for-element", {"tabId": tab, "selector": 'button:has-text("2")', "timeout": 100})
        self.assert_error(ambiguous, "ambiguous_target", False)
        self.assert_ok(self.call("/api/wait-for-element", {
            "tabId": tab, "selector": 'button:has-text("2")', "first": True, "timeout": 100}))
        self.assertEqual(self.state(tab)["clicked"], ["p2"] * 5, "only the accepted actions clicked")
        secret = self.call("/api/query", {"tabId": tab, "selector": "#pw", "fields": ["value"]})
        self.assertNotIn("hunter2-secret", json.dumps(secret))
        self.assertTrue(secret["items"][0]["hasValue"])

    def test_ambiguous_playwright_selectors_click_nothing(self):
        tab = self.open_tab(self.page.origin + "/")
        for selector in ('internal:role=button[name="2"i]', 'button:has-text("저장")'):
            with self.subTest(selector):
                result = self.call("/api/click", {"tabId": tab, "selector": selector})
                self.assert_error(result, "ambiguous_target", False)
                self.assertEqual(self.state(tab)["clicked"], [])
        last = self.assert_ok(self.call("/api/click", {
            "tabId": tab, "selector": 'li:has-text("계약서 #10") >> button', "includeSnapshot": False}))
        self.assertEqual(last["tag"], "button")
        # A password field's value never matches text, so it is no oracle.
        self.assert_error(self.call("/api/hover", {"tabId": tab, "selector": "text=hunter2-secret"}), "not_found", True)

    def equivalent_state(self, tab):
        return json.loads(self.call("/api/js", {"tabId": tab, "code": EQUIVALENT_STATE})["result"])

    def test_click_and_hover_take_equivalent_matches_as_one_target(self):
        # #573: two links to one URL, and a heading that holds the text of a link.
        tab = self.open_tab(self.page.origin + "/equivalent")
        job, schedule = 'a[href="/jobs/46/"]', "text=View Student Schedule"
        clicked = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": job, "includeSnapshot": False}))
        self.assertEqual((clicked["matches"], clicked["same_href"], clicked["text"]), (2, True, "Data Science Intern"))
        chosen = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": schedule, "includeSnapshot": False}))
        self.assertEqual((chosen["matches"], chosen["preferred"], chosen["tag"]), (2, ["exact_text", "interactive"], "a"))
        self.assertEqual(self.equivalent_state(tab)["clicked"], ["job-title", "schedule-link"])
        for selector, target, why in ((job, "job-title", {"same_href": True}),
                                      (schedule, "schedule-link", {"preferred": ["exact_text", "interactive"]})):
            with self.subTest(hover=selector):
                hovered = self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": selector}))
                self.assertEqual({key: hovered.get(key) for key in ("matches", *why)}, {"matches": 2, **why})
                self.assertEqual(self.equivalent_state(tab)["hovered"][-1], target)
        # One match, and first: true, report no choice.
        for body in ({"selector": "#job-view"}, {"selector": job, "first": True}):
            single = self.assert_ok(self.call("/api/click", {"tabId": tab, **body, "includeSnapshot": False}))
            self.assertNotIn("matches", single)

    def test_click_and_hover_take_matches_inside_one_control_as_that_control(self):
        # #654: a list button whose title and subtitle both hold the text.
        tab = self.open_tab(self.page.origin + "/equivalent")
        clicked = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "text=Jane Smith",
                                                          "includeSnapshot": False}))
        self.assertEqual((clicked["matches"], clicked["same_control"], clicked["tag"]), (2, True, "button"), clicked)
        hovered = self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": "text=Jane Smith"}))
        self.assertEqual((hovered["matches"], hovered["same_control"]), (2, True), hovered)
        state = self.equivalent_state(tab)
        self.assertEqual((state["clicked"], state["hovered"][-1]), (["jane"], "jane"), state)
        single = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "text=Flight Search",
                                                         "includeSnapshot": False}))
        self.assertNotIn("matches", single)

    def test_matches_that_only_look_alike_stay_ambiguous(self):
        tab = self.open_tab(self.page.origin + "/equivalent")
        # Same href, but one opens a tab or runs a handler; equally good text; different links.
        for selector, matches in (('a[href="/blank"]', 2), ('a[href="/handler"]', 2), ("text=Edit", 2), ("h3 a", 60),
                                  ("text=Ann Lee", 2), ("text=Kim Park", 2)):
            for endpoint in ("click", "hover"):
                with self.subTest(endpoint=endpoint, selector=selector):
                    result = self.call(f"/api/{endpoint}", {"tabId": tab, "selector": selector})
                    self.assert_error(result, "ambiguous_target", False)
                    self.assertEqual(result["state"]["matches"], matches)
                    self.assertEqual(len(result["state"]["candidates"]), min(matches, 5))
        # Every other action is strict on the matches a click takes as one.
        for endpoint, body in (("fill", {"selector": "input", "value": "x"}),
                               ("double-click", {"selector": 'a[href="/jobs/46/"]'}),
                               ("keypress", {"selector": "text=View Student Schedule", "key": "Enter"})):
            with self.subTest(endpoint=endpoint):
                result = self.call(f"/api/{endpoint}", {"tabId": tab, **body})
                self.assert_error(result, "ambiguous_target", False)
                self.assertEqual(result["state"]["matches"], 2)
                self.assertIn("first: true", result["hint"])
        self.assertEqual(self.equivalent_state(tab), {"clicked": [], "hovered": [], "values": ["", ""]})

    def test_script_clicks_equivalent_matches_and_its_hint_names_the_python_argument(self):
        tab = self.open_tab(self.page.origin + "/equivalent")

        def run(code):
            return asyncio.run(script_runner.run_python(code, _SuiteBridge(self.call), tab_id=tab))

        done = run("job = tab.click('a[href=\"/jobs/46/\"]')\n"
                   "schedule = tab.click('text=View Student Schedule')\n"
                   "result = [[job['matches'], job['same_href']], [schedule['matches'], schedule['preferred']]]")
        self.assertEqual(done.get("result"), [[2, True], [2, ["exact_text", "interactive"]]], done)
        self.assertEqual(self.equivalent_state(tab)["clicked"], ["job-title", "schedule-link"])
        for call in ("tab.fill('input', 'x')", "tab.click('h3 a')"):
            with self.subTest(call):
                stopped = run(call + "\ntab.fill('#first-name', 'must not run')")
                self.assertEqual(stopped.get("code"), "script_operation_failed", stopped)
                failure = stopped["failed_operation"]
                self.assert_error(failure, "ambiguous_target", False)
                self.assertIn("first=True acts on the first match.", failure["hint"])
                self.assertNotIn("first: true", json.dumps(stopped))
        self.assertEqual(self.equivalent_state(tab)["values"], ["", ""])

    def test_script_waits_for_the_selector_it_then_clicks(self):
        # #723 (wap-171): a wait-then-click pair with one role= selector, for a button that renders later.
        tab = self.open_tab(self.page.origin + "/")
        self.call("/api/js", {"tabId": tab, "code": RESET + "; setTimeout(() => document.body.insertAdjacentHTML("
                                                     "'beforeend', '<button id=\"new\">New</button>'), 300); 1"})
        done = asyncio.run(script_runner.run_python(
            "waited = tab.wait_for(target=\"role=button[name='New']\", timeout=5000)\n"
            "tab.click(\"role=button[name='New']\")\n"
            "result = [waited['found'], waited['tag'], waited['elapsed'] > 0]", _SuiteBridge(self.call), tab_id=tab))
        self.assertEqual(done.get("result"), [True, "button", True], done)
        self.assertEqual(self.state(tab)["clicked"], ["new"])

    def test_ask_before_act_checks_the_equivalent_match_the_click_acts_on(self):
        tab = self.open_tab(self.page.origin + "/equivalent")
        self.assert_ok(self.call("/api/set-policy", {"ask": True}))
        self.addCleanup(self.call, "/api/set-policy", {"ask": False})
        clicked = self.assert_ok(self.call("/api/click", {
            "tabId": tab, "selector": 'a[href="/jobs/46/"]', "includeSnapshot": False}))
        self.assertEqual((clicked["matches"], clicked["same_href"]), (2, True))
        headers = {**self.bridge.auth(), "Content-Type": "application/json"}

        def post(path):
            body = json.dumps({"tabId": tab, "selector": 'a[href="/account/delete"]'})
            status, _, text = harness._request(self.bridge.http_port, "POST", path, headers, self.bridge.host, body)
            return status, json.loads(text)

        status, held = post("/api/click")
        self.assertEqual(status, 403, held)
        self.assert_needs_approval(held, "confirmation_required")
        self.assertEqual(held["state"]["holdReason"], "consequential_label", held)
        # The inspection of an action that stays strict fails as the action would.
        self.assert_error(post("/api/double-click")[1], "ambiguous_target", False)
        # Reading the page's log with /api/js is itself held in ask mode.
        self.assert_ok(self.call("/api/set-policy", {"ask": False}))
        self.assertEqual(self.equivalent_state(tab)["clicked"], ["job-title"])

    def test_unsupported_syntax_is_reported_not_retried(self):
        tab = self.open_tab(self.page.origin + "/")
        # This page has a password field with a value attribute, which XPath would read.
        for selector in ("xpath=//button", "text=/(/", 'button:near(#p1)', 'checkbox "마이크 선택"', "저장",
                         "div[", "button >> "):
            with self.subTest(selector):
                result = self.call("/api/click", {"tabId": tab, "selector": selector})
                self.assert_error(result, "unsupported_selector", False)
                self.assertIn("text=", result["hint"])
        snapshot = self.call("/api/snapshot", {"tabId": tab, "selector": "xpath=//ul"})
        self.assert_error(snapshot, "unsupported_selector", False)
        self.assertEqual(self.state(tab)["clicked"], [])
        # A subtree snapshot resolves Playwright forms as targets do.
        listbox = self.call("/api/snapshot", {"tabId": tab, "selector": "role=listbox"})
        self.assertIn("캐나다", listbox.get("snapshot", ""), listbox)

    def test_remaining_playwright_forms_resolve(self):
        tab = self.open_tab(self.page.origin + "/gallery")
        cases = [
            ('role=img[name="왜곡된 문자 퍼즐"]', "img"),
            ('role=img[name="2번 칸 그림"]', "img"),
            ("xpath=//h2[text()='재고 표']/..", "section"),
            ("xpath=//button[@aria-label='1번 칸']/..", "div"),
            ('#grid >> xpath=//h2', None),
            ('internal:label="마이크 선택"i', "input"),
            ("text=/#7\\d/", "span"),
            ("role=button[name=/#66 저장/]", "button"),
            ('button[aria-label="회의록 #68 저장"], button:has-text("회의록 #68 저장")', "button"),
        ]
        for selector, tag in cases:
            with self.subTest(selector):
                result = self.call("/api/hover", {"tabId": tab, "selector": selector})
                if tag:
                    self.assertEqual(self.assert_ok(result)["tag"], tag)
                else:
                    self.assert_error(result, "not_found", True)
        observed = self.call("/api/snapshot", {"tabId": tab})
        ref = re.search(r'- img "2번 칸 그림" \[ref=(e\d+)\]', observed.get("snapshot", "")).group(1)
        parent = self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": f"{ref} >> xpath=.."}))
        self.assertEqual(parent["tag"], "button")
        missing = 'button[aria-label="회의록 #69 저장"], button:has-text("회의록 #69 저장")'
        self.assert_error(self.call("/api/snapshot", {"tabId": tab, "selector": missing}), "not_found", True)

    def test_xpath_in_a_shadow_root_is_refused_when_the_root_holds_a_password_value(self):
        probe = "css=form.in-shadow >> xpath=.//input"
        tab = self.open_tab(self.page.origin + "/shadow")
        self.assertEqual(self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": probe}))["tag"], "input")
        tab = self.open_tab(self.page.origin + "/shadow?value")
        for selector in (probe, "css=form.in-shadow >> xpath=.//input[starts-with(@value,'h')]", "xpath=//h2"):
            with self.subTest(selector):
                self.assert_error(self.call("/api/hover", {"tabId": tab, "selector": selector}),
                                  "unsupported_selector", False)

    def test_hover_scrolls_nested_containers_so_more_items_load(self):
        tab = self.open_tab(self.page.origin + "/")
        self.assertEqual(self.state(tab)["items"], 10)
        result = self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": "#item10"}))
        self.assertEqual(result["tag"], "li")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.state(tab)["items"] < 20:
            time.sleep(0.1)
        state = self.state(tab)
        self.assertGreater(state["feedTop"], 0, "the inner list scrolled")
        self.assertGreaterEqual(state["items"], 20, "the list loaded more once its end was in view")
        # The point is measured after the scroll, so it lies on the hovered element.
        self.assertEqual(state["hovered"][-1], {"id": "item10", "inside": True})
        # Repeating on the new last item keeps loading, as an agent scrolling the list would.
        self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": 'li:has-text("계약서 #20")'}))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.state(tab)["items"] < 30:
            time.sleep(0.1)
        self.assertGreaterEqual(self.state(tab)["items"], 30)


if __name__ == "__main__":
    unittest.main()
