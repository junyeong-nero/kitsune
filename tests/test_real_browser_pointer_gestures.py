"""Long-press and hover-intent controls accept browser_click hold_ms and browser_hover
duration_ms, in a real browser (#351), and a pointer-capture canvas takes a drag between two
points on it and a click (#721).

Opt-in and built on tests/real_browser_harness.py, which documents how to run it. Synthetic
input only: nothing here moves the OS pointer. The fixtures are like kitsune-benchmark's
hostile-UI long-press and hover-intent pages: one deletes after a 600 ms press, the other
reveals its Open button after the pointer has moved over the tile for 400 ms. The tabs stay in
the background, where page timers fire after 1 s at the earliest, so the timings also show that
the background times the pauses.
"""
from http.server import BaseHTTPRequestHandler
import json

import real_browser_harness as harness

LONG_PRESS = """<!doctype html><title>Trash</title>
<button id="b">Hold to delete</button><p id="status">Kept</p>
<script>
  // Hold for 600 ms, as touch-first UIs do.
  // Each press's duration goes to data-presses, which the test reads.
  const b = document.getElementById('b'); let t0 = null;
  const presses = [];
  b.addEventListener('pointerdown', () => { t0 = performance.now(); });
  b.addEventListener('pointerup', () => {
    const held = t0 ? performance.now() - t0 : 0; t0 = null;
    presses.push(held);
    document.body.dataset.presses = JSON.stringify(presses);
    if (held >= 600) document.getElementById('status').textContent = 'Deleted';
  });
</script>"""

HOVER_INTENT = """<!doctype html><title>Gallery</title>
<div id="tile" role="group" aria-label="Preview tile"
     style="width:260px;height:120px;border:1px solid #888;padding:8px">Preview tile
  <button id="o" hidden>Open</button></div><p id="status">Closed</p>
<script>
  // Hover intent: the button appears after the pointer has moved over the tile for 400 ms.
  const tile = document.getElementById('tile'), o = document.getElementById('o');
  let since = null, moves = 0;
  tile.addEventListener('mouseenter', () => { since = performance.now(); moves = 0; });
  tile.addEventListener('mousemove', () => {
    tile.dataset.moves = ++moves;
    if (since && moves >= 3 && performance.now() - since >= 400) o.hidden = false;
  });
  tile.addEventListener('mouseleave', () => { since = null; o.hidden = true; });
  o.addEventListener('click', () => { document.getElementById('status').textContent = 'Opened'; });
</script>"""

# A canvas editor's board tool, as Penpot draws a board (#721): pointerdown captures the pointer,
# the captured moves and up draw a rectangle between the press and the release. Page errors and
# the capture events are recorded for the test. {nonce} is the script's CSP nonce on /board-csp.
BOARD = """<!doctype html><title>Board</title>
<div id="board" style="position:absolute;left:20px;top:20px;width:600px;height:400px;border:0"></div>
<p id="status" style="position:absolute;top:440px">Empty</p>
<script nonce="{nonce}">
  const board = document.getElementById('board'), errors = [], events = [];
  const nativeCapture = Element.prototype.setPointerCapture;
  let start = null;
  window.addEventListener('error', event => errors.push(event.message));
  const at = event => [event.clientX - 20, event.clientY - 20];
  const note = event => events.push([event.type, event.pointerId, board.hasPointerCapture(event.pointerId)]);
  board.addEventListener('pointerdown', event => {{
    board.setPointerCapture(event.pointerId);  // threw "Invalid pointer id" for synthetic pointers
    start = at(event); note(event);
  }});
  for (const type of ['gotpointercapture', 'lostpointercapture']) board.addEventListener(type, note);
  board.addEventListener('pointermove', event => {{ if (start) note(event); }});
  board.addEventListener('pointerup', event => {{
    note(event);
    if (!start) return;
    const end = at(event);
    document.getElementById('status').textContent = 'Board ' + [...start, ...end].map(Math.round).join(',');
    start = null;
  }});
  window.report = () => JSON.stringify({{ errors, events, status: document.getElementById('status').textContent,
    native: Element.prototype.setPointerCapture === nativeCapture }});
  // What the page's own call with another pointer id gets: the native method's NotFoundError.
  window.probe = () => {{ try {{ board.setPointerCapture(7); return 'captured'; }} catch (e) {{ return e.name; }} }};
</script>"""

TEXT_SELECTION = '''<!doctype html><p>Before</p><p id="target">Two <b>bold</b> words.</p><p>After</p>
<div id="hidden">Public<span hidden>secret</span></div>
<div id="locked" style="user-select:none">Not selectable</div>
<div id="editor" contenteditable>Draft</div><textarea>Field</textarea>
<div id="long"></div><script>document.getElementById('long').textContent='x'.repeat(10001)</script>'''

TEXTAREA = '''<!doctype html><style>
textarea {display:block; width:100px; height:60px; box-sizing:border-box; resize:both}
</style><textarea id="native"></textarea><textarea id="custom"></textarea>
<textarea id="disabled" style="resize:none"></textarea><textarea id="rtl" dir="rtl"></textarea>
<div style="position:relative;width:100px"><textarea style="resize:none" id="field"></textarea>
<div id="grip" style="position:absolute;right:0;bottom:0;width:12px;height:12px;cursor:se-resize"></div></div>
<script>
document.querySelector('#custom').addEventListener('pointerup', e => e.target.style.width='70px');
document.querySelector('#grip').addEventListener('pointerdown', start => {
  const field = document.querySelector('#field');
  start.target.addEventListener('pointerup', end => {
    field.style.width = (field.offsetWidth + end.clientX - start.clientX) + 'px';
  }, {once:true});
});
</script>'''

PAGES = {"/textarea": TEXTAREA, "/selection": TEXT_SELECTION, "/long-press": LONG_PRESS,
         "/hover-intent": HOVER_INTENT, "/board": BOARD.format(nonce=""),
         "/board-csp": BOARD.format(nonce="board")}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = PAGES.get(self.path, "<!doctype html><title>missing</title>").encode()
        self.send_response(200 if self.path in PAGES else 404)
        if self.path == "/board-csp":
            # Blocks Kitsune's page script, so the capture shims are Firefox exports.
            self.send_header("Content-Security-Policy", "script-src 'nonce-board'")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class RealBrowserPointerGestureTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(Handler)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def js(self, tab, code):
        return json.loads(self.call("/api/js", {"tabId": tab, "code": f"JSON.stringify({code})"})["result"])

    def report(self, tab):
        """The board page's own record, read in the page's world."""
        return json.loads(self.js(tab, "window.wrappedJSObject.report()"))

    def test_select_text_changes_only_the_requested_range(self):
        tab = self.open_tab(self.site.origin + '/selection')

        def select(selector):
            return self.call('/api/select-text', {'tabId': tab, 'selector': selector})

        result = self.assert_ok(select('#target'))
        self.assertTrue(result['selected'])
        self.assertNotIn('Two', json.dumps(result))
        self.assertEqual(self.js(tab, 'getSelection().toString()'), 'Two bold words.')
        self.assert_error(select('p'), 'ambiguous_target', False)
        for selector in ('#hidden', '#locked', '#editor', 'textarea', '#long', 'body'):
            with self.subTest(selector=selector):
                self.assert_error(select(selector), 'unsupported_target', False)
                self.assertEqual(self.js(tab, 'getSelection().toString()'), 'Two bold words.')

    def test_resize_grip_distinguishes_dispatch_from_observed_bounds(self):
        tab = self.open_tab(self.site.origin + '/textarea')

        def drag(selector, x=96):
            return self.assert_ok(self.call('/api/drag', {
                'tabId': tab, 'from': selector, 'to': selector,
                'fromOffset': {'x': x, 'y': 56}, 'toOffset': {'x': 65, 'y': 56}}))

        native = drag('#native')
        size = {'width': 100, 'height': 60}
        self.assertEqual(native['resize'], {'before': size, 'after': size, 'changed': False})
        self.assertIn('native resize grip', native['hint'])
        self.assertIsNone(self.js(tab, "document.querySelector('#native').getAttribute('style')"))
        self.assertNotIn('resize', drag('#native', 50))
        self.assertNotIn('resize', drag('#disabled'))
        self.assertNotIn('resize', drag('#rtl'))
        self.assertFalse(drag('#rtl', 4)['resize']['changed'])
        custom = drag('#custom')
        self.assertEqual(custom['resize'], {'before': size, 'after': {'width': 70, 'height': 60}, 'changed': True})
        self.assertNotIn('hint', custom)

    def test_separate_resize_handle_is_offered_not_silently_dragged(self):
        tab = self.open_tab(self.site.origin + '/textarea')
        result = self.assert_ok(self.call('/api/drag', {
            'tabId': tab, 'from': '#field', 'to': '#field',
            'fromOffset': {'x': 96, 'y': 56}, 'toOffset': {'x': 65, 'y': 56}}))
        width = "document.querySelector('#field').offsetWidth"
        self.assertEqual(self.js(tab, width), 100)
        self.assertFalse(result['resize']['changed'])
        handle = result['resize']['handle']
        self.assertRegex(handle['ref'], r'^e\d+$')
        self.assertEqual(handle['from_offset'], [8, 8])
        self.assertEqual(handle['to_offset'], [-23, 8])
        self.assert_ok(self.call('/api/drag', {
            'tabId': tab, 'from': handle['ref'], 'to': handle['ref'],
            'fromOffset': dict(zip('xy', handle['from_offset'])), 'toOffset': dict(zip('xy', handle['to_offset']))}))
        self.assertEqual(self.js(tab, width), 69)

    def test_a_held_click_satisfies_a_long_press(self):
        tab = self.open_tab(self.site.origin + "/long-press")
        self.assertIs(self.js(tab, "document.hidden"), True, "the agent's tab is in the background")

        # A plain click is a 0 ms press: the page keeps the item.
        self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#b", "includeSnapshot": False}))
        self.assertEqual(self.js(tab, "document.getElementById('status').textContent"), "Kept")

        clicked = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#b", "holdMs": 700}))
        self.assertGreaterEqual(clicked["held_ms"], 700)
        state = self.js(tab, "{status: document.getElementById('status').textContent, "
                             "presses: JSON.parse(document.body.dataset.presses)}")
        self.assertEqual(state["status"], "Deleted")
        # Timed by the background: a page timer in this hidden tab would hold for 1 s or more.
        self.assertGreaterEqual(state["presses"][-1], 600)
        self.assertLess(state["presses"][-1], 1000, state)
        # The delta shows what the hold changed.
        self.assertIn("Deleted", clicked.get("snapshot", ""))

        refused = self.call("/api/click", {"tabId": tab, "selector": "#b", "holdMs": 10001})
        self.assertEqual(refused.get("error"), "holdMs must be an integer from 0 to 10000", refused)
        self.assertEqual(len(self.js(tab, "JSON.parse(document.body.dataset.presses)")), 2,
                         "a refused hold dispatches nothing")

    def test_a_sustained_hover_satisfies_hover_intent(self):
        tab = self.open_tab(self.site.origin + "/hover-intent")
        self.assertIs(self.js(tab, "document.hidden"), True, "the agent's tab is in the background")

        # One move does not reveal the button.
        self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": "#tile", "includeSnapshot": False}))
        self.assertIs(self.js(tab, "document.getElementById('o').hidden"), True)

        hovered = self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": "#tile", "durationMs": 500}))
        self.assertEqual(hovered["moves"], 6)
        self.assertGreaterEqual(hovered["hovered_ms"], 500)
        self.assertLess(hovered["hovered_ms"], 1000, "timed by the background, not 5 throttled page timers")
        self.assertEqual(self.js(tab, "{hidden: document.getElementById('o').hidden, "
                                      "moves: Number(document.getElementById('tile').dataset.moves)}"),
                         {"hidden": False, "moves": 6})
        # The revealed button comes back in the delta with a ref that a click can use.
        line = next((line for line in hovered.get("snapshot", "").split("\n") if 'button "Open"' in line), "")
        self.assertIn("[ref=", line, hovered.get("snapshot"))
        ref = line.split("[ref=")[1].split("]")[0]
        self.assert_ok(self.call("/api/click", {"tabId": tab, "ref": ref, "includeSnapshot": False}))
        self.assertEqual(self.js(tab, "document.getElementById('status').textContent"), "Opened")

    def test_a_pointer_capture_canvas_takes_a_point_to_point_drag_and_a_click(self):
        # #721: a drag between two points on one capturing element draws the board, without a page error.
        for path in ("/board", "/board-csp"):
            with self.subTest(path):
                tab = self.open_tab(self.site.origin + path)
                # Kitsune's page script installs the shims; where the CSP blocked it, Firefox exports them.
                self.assertEqual(self.js(tab, "typeof window.wrappedJSObject.__kitsunePointerCapture"),
                                 "undefined" if path == "/board-csp" else "function")
                dragged = self.assert_ok(self.call("/api/drag", {
                    "tabId": tab, "from": "#board", "to": "#board", "fromOffset": {"x": 100, "y": 50},
                    "toOffset": {"x": 300, "y": 250}, "includeSnapshot": False}))
                self.assertEqual(dragged["via"], "pointer")
                (x0, y0), (x1, y1) = dragged["points"]
                self.assertEqual((x1 - x0, y1 - y0), (200, 200))
                report = self.report(tab)
                self.assertEqual(report["errors"], [])
                self.assertEqual(report["status"], "Board 100,50,300,250")
                types = [event[0] for event in report["events"]]
                # The capture shows as a browser shows it: got before the first move, lost after the up.
                self.assertEqual(types[:2], ["pointerdown", "gotpointercapture"])
                self.assertEqual(types[-2:], ["pointerup", "lostpointercapture"])
                self.assertEqual(types.count("pointermove"), 10)
                self.assertTrue(all(captured for kind, _, captured in report["events"]
                                    if kind in ("pointerdown", "gotpointercapture", "pointermove", "pointerup")))
                self.assertIs(report["events"][-1][2], False, "released at the up")
                self.assertIs(report["native"], True, "the native method is back after the drag")

                # A click's pointerdown may capture too (#721 saw a click on Penpot's canvas fail the same way).
                self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#board", "includeSnapshot": False}))
                report = self.report(tab)
                self.assertEqual(report["errors"], [])
                self.assertEqual(report["status"], "Board 300,200,300,200")
                self.assertIs(report["native"], True)
                # Another pointer id still reaches the native method, which rejects an unknown one.
                self.assertEqual(self.js(tab, "window.wrappedJSObject.probe()"), "NotFoundError")
