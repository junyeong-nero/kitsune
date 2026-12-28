"""browser_click's synthetic events match a primary-button click, in a real browser (#201).

Opt-in and built on tests/real_browser_harness.py, which documents how to run it. The
fixture page records the properties of every pointer and mouse event it receives, and
counts clicks in sessionStorage so the count survives a link's navigation. Its server
records every link visit and form submission, which proves activation server-side.
"""
from http.server import BaseHTTPRequestHandler
import json
import sys
import threading
import time
import unittest
from urllib.parse import urlparse

import kitsune
import real_browser_harness as harness

PAGE = """<!doctype html><title>click events</title>
<style>body { margin: 0 } #go { position: absolute; left: 40px; top: 30px; width: 120px; height: 40px }</style>
<button id="go" type="button">Go</button>
<form method="post" action="/submitted" style="margin-top: 100px">
  <input type="hidden" name="field" value="sent"><button id="submit">Send</button>
</form>
<input type="checkbox" id="box"> <input type="checkbox" id="labelled"><label id="label" for="labelled">Agree</label>
<a id="link" href="/landed">Next</a> <button id="off" type="button" disabled>Off</button>
<pre id="log"></pre>
<script>
  const props = ['type', 'isTrusted', 'clientX', 'clientY', 'button', 'buttons', 'detail',
                 'pointerId', 'pointerType', 'altKey', 'ctrlKey', 'metaKey', 'shiftKey'];
  for (const type of ['pointerover', 'pointerenter', 'mouseover', 'mouseenter', 'pointermove', 'mousemove',
                      'pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click', 'dblclick']) {
    document.addEventListener(type, event => {
      const entry = Object.fromEntries(props.map(name => [name, name in event ? event[name] : null]));
      entry.target = event.target.id;
      log.textContent += JSON.stringify(entry) + '\\n';
      if (type === 'click') sessionStorage.clicks = Number(sessionStorage.clicks || 0) + 1;
    }, true);
  }
</script>"""

# #205: the notice ignores untrusted clicks, as CHZZK's did in #200; #vanish removes itself.
NOTICE = """<!doctype html><title>notice</title>
<div id="notice" role="alertdialog">Ad blocker notice <button id="ok" type="button">OK</button></div>
<button id="vanish" type="button">Vanish</button>
<script>
  ok.addEventListener('click', event => { if (event.isTrusted) notice.remove(); });
  vanish.addEventListener('click', () => vanish.remove());
</script>"""

EVENTS = ["pointerover", "pointerenter", "mouseover", "mouseenter", "pointermove", "mousemove",
          "pointerdown", "mousedown", "pointerup", "mouseup", "click"]
STATE = """JSON.stringify({events: (document.getElementById('log')?.textContent || '').trim().split('\\n')
    .filter(Boolean).map(line => JSON.parse(line)), clicks: Number(sessionStorage.clicks || 0),
    box: document.getElementById('box')?.checked, labelled: document.getElementById('labelled')?.checked,
    path: location.pathname})"""


class ClickSite:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = urlparse(self.path).path
                with site.lock:
                    site.requests.append(("GET", path))
                self.reply(PAGE if path == "/" else NOTICE if path == "/notice"
                           else "<!doctype html><title>landed</title>landed")

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                with site.lock:
                    site.requests.append(("POST", urlparse(self.path).path))
                self.reply("<!doctype html><title>submitted</title>submitted")

            def reply(self, text):
                data = text.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = harness.FixtureServer(Handler)
        self.origin = self.server.origin

    def visits(self, method, path, count, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.count(method, path) < count:
            time.sleep(0.1)
        time.sleep(0.5)  # a second activation would arrive by now
        return self.count(method, path)

    def count(self, method, path):
        with self.lock:
            return self.requests.count((method, path))

    def stop(self):
        self.server.stop()


class RealBrowserClickEventTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = ClickSite()
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def state(self, tab):
        return json.loads(self.call("/api/js", {"tabId": tab, "code": STATE})["result"])

    def click(self, tab, target):
        return self.assert_ok(self.call("/api/click", {"tabId": tab, "includeSnapshot": False, **target}))

    def test_click_events_match_a_primary_button_click(self):
        tab = self.open_tab(self.site.origin + "/")
        ref = self.call("/api/find", {"tabId": tab, "query": "#go"})["results"][0]["ref"]
        for name, target, point in [("selector", {"selector": "#go"}, (100, 50)),
                                    ("ref", {"ref": ref}, (100, 50)),
                                    ("coordinates", {"coords": {"x": 60, "y": 45}}, (60, 45))]:
            with self.subTest(name):
                self.call("/api/js", {"tabId": tab, "code": "document.getElementById('log').textContent = ''"})
                self.click(tab, target)
                recorded = self.state(tab)["events"]
                # Non-bubbling enters are dispatched to html/body too (seen in capture).
                ancestors = [event for event in recorded if event["target"] != "go"]
                self.assertEqual([event["type"] for event in ancestors],
                                 ["pointerenter", "pointerenter", "mouseenter", "mouseenter"])
                events = [event for event in recorded if event["target"] == "go"]
                self.assertEqual([event["type"] for event in events], EVENTS)
                for event in events:
                    pressed = event["type"] in ("pointerdown", "mousedown")
                    self.assertEqual(event["target"], "go", event)
                    self.assertIs(event["isTrusted"], False, event)
                    self.assertEqual((event["clientX"], event["clientY"]), point, event)
                    self.assertEqual(event["button"], 0, event)
                    self.assertEqual(event["buttons"], 1 if pressed else 0, event)
                    if event["type"].startswith("pointer"):
                        self.assertEqual((event["pointerType"], event["pointerId"]), ("mouse", 1), event)
                click = events[-1]
                # Firefox dispatches a mouse click as a PointerEvent.
                self.assertEqual((click["detail"], click["pointerType"], click["pointerId"]), (1, "mouse", 1), click)

    def test_each_click_activates_once(self):
        tab = self.open_tab(self.site.origin + "/")
        self.click(tab, {"selector": "#box"})
        self.assertEqual(self.state(tab)["clicks"], 1)
        self.assertIs(self.state(tab)["box"], True)
        self.click(tab, {"selector": "#box"})
        self.assertEqual(self.state(tab)["clicks"], 2)
        self.assertIs(self.state(tab)["box"], False)

        self.call("/api/js", {"tabId": tab, "code": "document.getElementById('log').textContent = ''"})
        self.click(tab, {"selector": "#label"})
        state = self.state(tab)
        self.assertIs(state["labelled"], True, "the label forwards one click to its control")
        self.assertEqual([(event["type"], event["target"]) for event in state["events"] if event["type"] == "click"],
                         [("click", "label"), ("click", "labelled")])

        # As el.click() does, a disabled control gets no click.
        self.click(tab, {"selector": "#off"})
        self.assertEqual(self.state(tab)["clicks"], 4)

        self.click(tab, {"selector": "#submit"})
        self.assertEqual(self.site.visits("POST", "/submitted", 1), 1, "one form submission")
        self.assertEqual(self.state(tab)["clicks"], 5)  # sessionStorage outlives the page

        tab = self.open_tab(self.site.origin + "/")
        self.click(tab, {"selector": "#link"})
        self.assertEqual(self.site.visits("GET", "/landed", 1), 1, "one link navigation")
        state = self.state(tab)
        self.assertEqual((state["path"], state["clicks"]), ("/landed", 1))

    def test_unmet_click_suggests_a_trusted_click_only_while_the_target_is_visible(self):
        tab = self.open_tab(self.site.origin + "/notice")
        expect = {"text_gone": "Ad blocker notice", "timeout": 300}
        ignored = self.call("/api/click", {"tabId": tab, "selector": "#ok", "expect": expect})
        self.assertEqual(ignored.get("code"), "outcome_not_observed", ignored)
        self.assertIs(ignored["dispatched"], True)
        self.assertIn("browser_trusted_click", ignored["hint"], ignored)

        ref = self.call("/api/find", {"tabId": tab, "query": "#ok"})["results"][0]["ref"]
        by_ref = self.call("/api/click", {"tabId": tab, "ref": ref, "expect": expect})
        self.assertIn("browser_trusted_click", by_ref.get("hint", ""), by_ref)

        gone = self.call("/api/click", {"tabId": tab, "selector": "#vanish", "expect": expect})
        self.assertEqual(gone.get("code"), "outcome_not_observed", gone)
        self.assertNotIn("browser_trusted_click", gone["hint"], gone)

        plain = self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#ok"}))
        self.assertNotIn("hint", plain)

    def test_mouse_modifiers_reject_invalid_lists_with_zero_events_and_dispatch_valid_flags(self):
        # #843: valid clicks/double-clicks carry exact modifier flags; invalid lists dispatch zero events.
        tab_id = self.open_tab(self.site.origin + "/")
        is_mac = sys.platform == "darwin"

        def clear_log():
            self.call("/api/js", {"tabId": tab_id, "code": "document.getElementById('log').textContent = ''"})

        # Valid unmodified, single, combined, and platform-specific ControlOrMeta clicks via bridge & extension.
        valid_cases = [
            ([], False, False, False, False),
            (["Shift"], False, False, False, True),
            (["Shift", "Control"], False, True, False, True),
            (["Alt", "Meta"], True, False, True, False),
            (["ControlOrMeta"], False, not is_mac, is_mac, False),
        ]
        for modifiers, alt, ctrl, meta, shift in valid_cases:
            with self.subTest(valid_click=modifiers):
                clear_log()
                self.assert_ok(self.call("/api/click", {
                    "tabId": tab_id, "selector": "#go", "includeSnapshot": False, "modifiers": modifiers,
                }))
                events = [e for e in self.state(tab_id)["events"] if e["target"] == "go"]
                clicks = [e for e in events if e["type"] == "click"]
                self.assertEqual(len(clicks), 1, events)
                click = clicks[0]
                self.assertEqual((click["altKey"], click["ctrlKey"], click["metaKey"], click["shiftKey"]),
                                 (alt, ctrl, meta, shift))

        # Valid modified double-click.
        clear_log()
        self.assert_ok(self.call("/api/double-click", {
            "tabId": tab_id, "selector": "#go", "includeSnapshot": False, "modifiers": ["Shift", "Control"],
        }))
        dbl_events = [e for e in self.state(tab_id)["events"] if e["target"] == "go"]
        dblclicks = [e for e in dbl_events if e["type"] == "dblclick"]
        self.assertEqual(len(dblclicks), 1, dbl_events)
        self.assertEqual((dblclicks[0]["shiftKey"], dblclicks[0]["ctrlKey"]), (True, True))

        # Invalid modifier lists rejected before any pointerdown/mousedown/click/dblclick event.
        invalid_cases = [
            ["shift"],
            ["Shfit"],
            ["Shift", "ctrl"],
            ["Shift", 123],
            "Shift",
            {"shift": True},
            123,
            False,
        ]
        for route in ("/api/click", "/api/double-click"):
            for bad in invalid_cases:
                with self.subTest(route=route, invalid=bad):
                    clear_log()
                    result = self.call(route, {
                        "tabId": tab_id, "selector": "#go", "includeSnapshot": False, "modifiers": bad,
                    })
                    self.assertNotIn("ok", result, result)
                    self.assertEqual(result.get("code"), "invalid_argument", result)
                    self.assertIs(result.get("retryable"), False, result)
                    for canonical in ("Alt", "Control", "ControlOrMeta", "Meta", "Shift"):
                        self.assertIn(canonical, result.get("hint", ""), result)
                    events = self.state(tab_id)["events"]
                    dispatched = [e["type"] for e in events
                                  if e["type"] in ("pointerdown", "mousedown", "click", "dblclick")]
                    self.assertEqual(dispatched, [], f"unexpected events for {route} {bad!r}: {events}")
                    self.assertEqual(events, [], f"expected zero events for {route} {bad!r}: {events}")

        # Python API Tab.click path against the live browser: valid succeeds, invalid raises with zero events.
        # Use the same bridge client identity that opened the fixture tab.
        class SuiteClient:
            def request(_, method, route, *, json, timeout):
                return self.call(route, json)

        py_tab = kitsune.Browser(SuiteClient()).tab(tab_id)
        clear_log()
        with self.assertRaises(ValueError):
            py_tab.click("#go", modifiers=["shift"])
        with self.assertRaises(TypeError):
            py_tab.click("#go", modifiers={"shift": True})
        self.assertEqual(self.state(tab_id)["events"], [])
        py_tab.click("#go", modifiers=["Shift", "Control"])
        clicks = [e for e in self.state(tab_id)["events"] if e["target"] == "go" and e["type"] == "click"]
        self.assertEqual([(e["shiftKey"], e["ctrlKey"]) for e in clicks], [(True, True)])


if __name__ == "__main__":
    unittest.main()
