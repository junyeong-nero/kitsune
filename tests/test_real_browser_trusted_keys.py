"""Real OS keyboard and pointer input into an isolated, visible browser (issues #346, #347, #351).

Opt-in twice: besides KITSUNE_E2E_BROWSER (see tests/real_browser_harness.py), it runs only on
macOS and Windows with KITSUNE_E2E_TRUSTED_INPUT=1, because it sends real key events and clicks
with the real pointer. Run it while nobody uses the machine; on macOS with Quartz and
Accessibility permission:

    KITSUNE_E2E_BROWSER=/path/to/Firefox.app/Contents/MacOS/firefox KITSUNE_E2E_TRUSTED_INPUT=1 \\
        uv run --extra macos python -m unittest discover -s tests -p test_real_browser_trusted_keys.py -v

On Windows (#718) the `Bridge platforms` workflow runs it in the hosted runner's desktop session.

On a fresh headed profile, Zen's first-run welcome screen hides every page, so tabs report
about:blank and have no size (#360). The harness sets zen.welcome-screen.seen; the suite passes on
Zen 1.23.4b and on Firefox.

The suite's browser runs headed on a temporary profile. Before each command the test brings that
browser process (by pid, not by name, so another browser of the same name is left alone) to the
front, and the requests pass focus=false. The paste test saves the clipboard's text and puts it
back; other clipboard content (an image) is not kept.
"""
from http.server import BaseHTTPRequestHandler
import json
import os
import subprocess
import sys
import threading
import time
import unittest

import real_browser_harness as harness
from test_real_browser_trusted_click import TRUSTED_INPUT, WINDOWS, front, other_window, windows_front
from test_bridge_security import _request

OTP = "482193"
PASTED = "KITSUNE_FAKE_PASTE_314159"

PAGES = {
    # A slider whose knob captures the pointer like the benchmark's pointer-capture-drag (#351).
    "/capture": """<!doctype html><title>capture</title>
<style>body{margin:40px} #track{position:relative;width:400px;height:40px;background:#ddd}
#knob{position:absolute;left:0;top:0;width:40px;height:40px;background:#36c;touch-action:none}
#mark{position:absolute;left:320px;top:0;width:40px;height:40px;outline:2px dashed #c33}</style>
<div id=track><div id=mark aria-label="80% mark"></div><div id=knob></div></div>
<script>
window.errors = []; window.dropped = null; window.captured = false;
const knob = document.getElementById('knob'), track = document.getElementById('track');
let dragging = false;
knob.addEventListener('pointerdown', e => {
  try { knob.setPointerCapture(e.pointerId); window.captured = true; dragging = true; }
  catch (err) { window.errors.push(String(err.message || err)); }
});
knob.addEventListener('pointermove', e => {
  if (!dragging || !knob.hasPointerCapture(e.pointerId)) return;
  const x = Math.max(0, Math.min(360, e.clientX - track.getBoundingClientRect().left - 20));
  knob.style.left = x + 'px';
});
knob.addEventListener('pointerup', e => {
  if (!dragging) return;
  dragging = false;
  window.dropped = Math.round(parseFloat(knob.style.left || '0') / 360 * 100);
});
</script>""",
    # Rejects synthetic input like the #346 sign-in field: an untrusted key or input event clears it.
    "/otp": """<!doctype html><title>otp</title><input id=otp autocomplete=one-time-code>
<script>
window.events = [];
const otp = document.getElementById('otp');
for (const type of ['keydown', 'beforeinput', 'input']) otp.addEventListener(type, e => {
  window.events.push([type, e.isTrusted]);
  if (!e.isTrusted) otp.value = '';
});
</script>""",
    # The page moves the focus away after the second character.
    "/blur": """<!doctype html><title>blur</title><input id=field><button id=other>other</button>
<script>
const field = document.getElementById('field');
field.addEventListener('input', () => { if (field.value.length >= 2) document.getElementById('other').focus(); });
</script>""",
    "/paste": """<!doctype html><title>paste</title><textarea id=box></textarea>
<script>
window.pastes = [];
document.getElementById('box').addEventListener('paste', e => window.pastes.push(e.isTrusted));
</script>""",
    # A field whose suggestions open in a popup of the browser's while it is typed into.
    "/suggest": """<!doctype html><title>suggest</title><input id=city list=cities>
<datalist id=cities><option value="Seoul"><option value="Sejong"><option value="Suwon"></datalist>""",
    # The user's tab: records every key it receives.
    "/user": """<!doctype html><title>user</title><p>The user's page</p>
<script>window.keys = []; addEventListener('keydown', e => window.keys.push(e.key), true);</script>""",
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        page = PAGES.get(self.path.split("?")[0])
        if page is None:
            self.send_error(404)
            return
        data = page.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


# A small window of another app away from the page's fields. Count keydowns in its title
# without copying any key's content, even if the key does not produce a character.
ASIDE = ("$form.StartPosition = 'Manual'; $area = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea; "
         "$form.SetBounds($area.Right - 260, $area.Bottom - 160, 240, 140); "
         "$form.KeyPreview = $true; $form.Add_KeyDown({ $form.Text += '!' })")
# The chord that pastes: Meta is the Windows key there, which trusted keys never send.
PASTE = "Control+V" if WINDOWS else "Meta+V"


def clipboard(text=None):
    """The clipboard's text, or set it to text."""
    if text is None:
        if not WINDOWS:
            return subprocess.run(["pbpaste"], capture_output=True, text=True).stdout
        read = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                              capture_output=True, text=True)
        return read.stdout.removesuffix("\n")  # the line end PowerShell prints after the text
    subprocess.run(["clip"] if WINDOWS else ["pbcopy"], input=text, text=True, check=True)


@unittest.skipUnless(TRUSTED_INPUT and os.environ.get("KITSUNE_E2E_TRUSTED_INPUT") == "1",
                     "sends real OS keys: set KITSUNE_E2E_TRUSTED_INPUT=1 on macOS or Windows")
class RealBrowserTrustedKeysTests(harness.RealBrowserTestCase):
    HEADED = True

    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(Handler)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def front(self):
        front(self.browser.process.pid)

    def post(self, path, body):
        """(status, reply) of a bridge request, without call()'s 200 assertion."""
        headers = {**self.bridge.auth(), "Content-Type": "application/json"}
        status, _, text = _request(self.bridge.http_port, "POST", path, headers, self.bridge.host,
                                   json.dumps(body), timeout=60)
        return status, json.loads(text)

    def js(self, tab, code):
        """code's value in the tab, as JSON. browser_js runs in the content script, which reaches
        the page's own globals (page.events, ...) through `page`."""
        reply = self.call("/api/js", {"tabId": tab, "code": f"(page => JSON.stringify({code}))(window.wrappedJSObject)"})
        self.assertIn("result", reply, reply)
        return json.loads(reply["result"])

    def user_and_agent_tabs(self, agent_path):
        user = self.open_tab(f"{self.site.origin}/user")
        self.assert_ok(self.call("/api/switch-tab", {"tabId": user}))
        agent = self.open_tab(f"{self.site.origin}{agent_path}")
        self.front()
        return user, agent

    def test_types_with_the_os_keyboard_where_synthetic_input_is_rejected(self):
        user, agent = self.user_and_agent_tabs("/otp")
        # The control: Kitsune's synthetic typing is rejected by the field.
        self.call("/api/type", {"tabId": agent, "selector": "#otp", "text": OTP})
        self.assertEqual(self.js(agent, "document.getElementById('otp').value"), "")
        self.js(agent, "page.events.length = 0")

        self.front()
        status, result = self.post("/api/trusted-type", {"tabId": agent, "selector": "#otp", "text": OTP,
                                                         "focus": False})
        self.assertEqual(status, 200, result)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual((result["keysSent"], result["typed"]), (6, 6))
        self.assertNotIn(OTP, json.dumps(result))
        self.assertEqual(self.js(agent, "document.getElementById('otp').value"), OTP)
        events = self.js(agent, "page.events")
        self.assertTrue(events and all(trusted for _, trusted in events), events)
        # The user's tab was shown again and received no key.
        time.sleep(0.5)
        self.assertEqual(self.js(user, "page.keys"), [])
        tabs = {tab["id"]: tab for tab in self.call("/api/tabs")["tabs"]}
        self.assertTrue(tabs[user]["active"], tabs[user])

    def test_stops_when_the_page_moves_the_focus(self):
        _, agent = self.user_and_agent_tabs("/blur")
        status, result = self.post("/api/trusted-type", {"tabId": agent, "selector": "#field", "text": "abcdef",
                                                         "focus": False, "delayMs": 100})
        self.assertEqual(result.get("code"), "keyboard_focus_lost", result)
        self.assertEqual(result["state"], {"reason": "target_not_focused", "keysSent": 2})
        self.assertEqual(self.js(agent, "document.getElementById('field').value"), "ab")

    def test_stops_when_another_window_comes_to_the_front(self):
        if sys.platform != "win32":
            self.skipTest("brings a Windows Forms window to the front")
        from ctypes import windll, wintypes

        user, agent = self.user_and_agent_tabs("/paste")
        other = other_window(self, ASIDE)
        self.front()
        user32 = windll.user32
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        title_length = user32.GetWindowTextLengthW(other)
        self.assertGreater(title_length, 0)
        text = "abcdef" * 10
        timer = threading.Timer(3.0, windows_front, [other])
        timer.start()
        self.addCleanup(timer.cancel)
        status, result = self.post("/api/trusted-type", {"tabId": agent, "selector": "#box", "text": text,
                                                         "focus": False, "delayMs": 150})
        timer.join()
        self.assertEqual(result.get("code"), "keyboard_focus_lost", result)
        # The page reports the lost focus first when the window changes between the two checks.
        self.assertIn(result["state"]["reason"], ("not_frontmost", "target_not_focused"), result)
        sent = result["state"]["keysSent"]
        self.assertTrue(0 < sent < len(text), result)
        # Observe all three recipients together: a short field alone cannot show where the key went.
        self.assertEqual(user32.GetForegroundWindow(), other)
        field = self.js(agent, "document.getElementById('box').value")
        other_keys = user32.GetWindowTextLengthW(other) - title_length
        self.assertEqual((field, other_keys, self.js(user, "page.keys")), (text[:sent], 0, []))

    def test_types_into_a_field_with_suggestions(self):
        # Suggestions open in a popup window of the browser's; the tab's window stays the one in front.
        _, agent = self.user_and_agent_tabs("/suggest")
        status, result = self.post("/api/trusted-type", {"tabId": agent, "selector": "#city", "text": "Seo",
                                                         "focus": False, "delayMs": 150})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["keysSent"], 3)
        self.assertEqual(self.js(agent, "document.getElementById('city').value"), "Seo")

    def test_pastes_with_a_real_key_chord(self):
        saved = clipboard()
        self.addCleanup(clipboard, saved)
        clipboard(PASTED)
        _, agent = self.user_and_agent_tabs("/paste")
        status, result = self.post("/api/trusted-press-key", {"tabId": agent, "selector": "#box", "keys": PASTE,
                                                              "focus": False})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.js(agent, "document.getElementById('box').value"), PASTED)
        self.assertEqual(self.js(agent, "page.pastes"), [True])

    def test_a_denied_chord_presses_nothing(self):
        user, agent = self.user_and_agent_tabs("/paste")
        status, result = self.post("/api/trusted-press-key", {"tabId": agent, "selector": "#box", "keys": "Meta+W",
                                                              "focus": False})
        self.assertEqual(result.get("code"), "key_denied", result)
        tabs = {tab["id"] for tab in self.call("/api/tabs")["tabs"]}
        self.assertIn(agent, tabs, "the tab is still open")
        self.assertEqual(self.js(user, "page.keys"), [])

    @unittest.skipUnless(sys.platform == "darwin", "browser_trusted_drag is macOS only")
    def test_drags_a_pointer_capture_knob_with_the_os_pointer(self):
        user, agent = self.user_and_agent_tabs("/capture")
        self.front()
        status, result = self.post("/api/trusted-drag", {"tabId": agent, "selector": "#knob", "to": "#mark",
                                                         "focus": False})
        self.assertEqual(status, 200, result)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.js(agent, "page.errors"), [])
        self.assertTrue(self.js(agent, "page.captured"))
        self.assertGreaterEqual(self.js(agent, "page.dropped"), 75)
        # The user's tab was shown again.
        time.sleep(0.5)
        tabs = {tab["id"]: tab for tab in self.call("/api/tabs")["tabs"]}
        self.assertTrue(tabs[user]["active"], tabs[user])

if __name__ == "__main__":
    unittest.main()
