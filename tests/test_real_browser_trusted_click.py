"""Real OS clicks into an isolated browser, and the window check before them (issues #322, #336, #720,
#731).

Opt-in twice, as tests/test_real_browser_trusted_keys.py is: besides KITSUNE_E2E_BROWSER it runs
only with KITSUNE_E2E_TRUSTED_INPUT=1, on macOS, Windows or Linux (an X11 session with a window
manager and xdotool), because it clicks with the real pointer. Run it while nobody uses the
machine: a window check that failed to refuse would click whatever the desktop shows at that point.

    KITSUNE_E2E_BROWSER=/path/to/firefox KITSUNE_E2E_TRUSTED_INPUT=1 \\
        uv run python -m unittest discover -s tests -p test_real_browser_trusted_click.py -v

One class runs a visible browser, which the test brings to the front (by pid) before each click.
The other runs a headless one, which has no window: every click there must be refused.
"""
from http.server import BaseHTTPRequestHandler
import ctypes
import json
import os
import subprocess
import sys
import time
import unittest

import real_browser_harness as harness
from test_bridge_security import _request

WINDOWS = sys.platform.startswith("win")
LINUX = sys.platform.startswith("linux")
TRUSTED_INPUT = sys.platform == "darwin" or WINDOWS
# Linux has OS clicks, but no OS keys.
TRUSTED_CLICK = TRUSTED_INPUT or LINUX


def windows_browser_window(pid):
    """The visible top-level window (HWND) of the browser started as pid. Firefox's launcher
    process starts the browser as a child, so the window may belong to a child process."""
    import psutil
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    process = psutil.Process(pid)
    pids = {pid, *(child.pid for child in process.children(recursive=True))}
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if (owner.value in pids and user32.IsWindowVisible(hwnd) and name.value == "MozillaWindowClass"
                and user32.GetWindowTextLengthW(hwnd)):
            found.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    if not found:
        raise AssertionError(f"the browser started as {pid} shows no window")
    return found[0]


def windows_front(hwnd):
    """Make hwnd the foreground window. Windows lets a process do that only in some states, so this
    joins the input queue of the thread that has the foreground while it asks."""
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    for name in ("SetForegroundWindow", "BringWindowToTop", "IsIconic"):
        getattr(user32, name).argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    for _ in range(20):
        if user32.GetForegroundWindow() == hwnd:
            return
        mine = kernel32.GetCurrentThreadId()
        front = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        attached = front and front != mine and user32.AttachThreadInput(mine, front, True)
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(mine, front, False)
        time.sleep(0.25)
    raise AssertionError("the browser window did not come to the foreground")


def front(pid):
    """Bring the browser started as pid to the front, as a user would show it."""
    if WINDOWS:
        windows_front(windows_browser_window(pid))
    elif LINUX:
        # Every visible window of the process: the window manager activates the one it manages.
        found = subprocess.run(["xdotool", "search", "--onlyvisible", "--pid", str(pid)], capture_output=True,
                               text=True, timeout=10)
        for window in found.stdout.split():
            subprocess.run(["xdotool", "windowactivate", window], capture_output=True, timeout=10)
    else:
        script = f'tell application "System Events" to set frontmost of (first process whose unix id is {pid}) to true'
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True, timeout=10)
    time.sleep(0.8)


# The title names no other window: focus=True looks the browser window up by it on Windows.
PAGE = b"""<!doctype html><title>Kitsune OS pointer fixture</title><style>body{margin:40px}</style>
<button id=go style="width:200px;height:80px">Go</button>
<script>
window.clicks = [];
document.getElementById('go').addEventListener('click', e => window.clicks.push(e.isTrusted));
</script>"""

# The layout of a window of another app (other_window) over the whole screen, above every other window.
COVERING = "$form.TopMost = $true; $form.WindowState = 'Maximized'"


def other_window(test, layout):
    """Open a window of another process (a Windows Forms window of PowerShell) for the test and
    return its HWND once it is shown."""
    from ctypes import wintypes

    title = f"kitsune-test-window-{os.getpid()}-{time.monotonic_ns()}"
    script = ("Add-Type -AssemblyName System.Windows.Forms; $form = New-Object System.Windows.Forms.Form; "
              f"$form.Text = '{title}'; {layout}; [System.Windows.Forms.Application]::Run($form)")
    process = subprocess.Popen(["powershell", "-NoProfile", "-Command", script])
    test.addCleanup(process.wait)
    test.addCleanup(process.kill)
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    deadline = time.monotonic() + 30
    while not (hwnd := user32.FindWindowW(None, title)):
        test.assertLess(time.monotonic(), deadline, "the other app's window did not open")
        time.sleep(0.2)
    time.sleep(1)
    return hwnd


# A window of another app over the whole screen, above every other window, on X11: a Tk window
# of another Python process.
X11_COVERING = ("import tkinter; root = tkinter.Tk(); root.title('{title}'); "
                "root.geometry('%dx%d+0+0' % (root.winfo_screenwidth(), root.winfo_screenheight())); "
                "root.attributes('-topmost', True); root.mainloop()")


def x11_covering_window(test):
    """Open a window of another process over the whole screen for the test, once it is shown."""
    title = f"kitsune-test-window-{os.getpid()}-{time.monotonic_ns()}"
    process = subprocess.Popen([sys.executable, "-c", X11_COVERING.format(title=title)])
    test.addCleanup(process.wait)
    test.addCleanup(process.kill)
    deadline = time.monotonic() + 30
    search = ["xdotool", "search", "--onlyvisible", "--name", title]
    while not subprocess.run(search, capture_output=True, text=True, timeout=10).stdout.strip():
        test.assertIsNone(process.poll(), "the other app's window needs tkinter in this Python")
        test.assertLess(time.monotonic(), deadline, "the other app's window did not open")
        time.sleep(0.2)
    time.sleep(1)


# Maximizes or restores the browser window; answers its windowState (1 maximized, 3 normal).
MAXIMIZE = """(async () => {
  const win = Services.wm.getMostRecentWindow("navigator:browser");
  win.%s();
  await new Promise(resolve => win.setTimeout(resolve, 1000));
  return win.windowState;
})()"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


class _TrustedClickCase(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(Handler)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def click(self, tab, **options):
        """The bridge's reply to an OS click on the page's button, without call()'s 200 assertion."""
        headers = {**self.bridge.auth(), "Content-Type": "application/json"}
        _, _, text = _request(self.bridge.http_port, "POST", "/api/trusted-click", headers, self.bridge.host,
                              json.dumps({"tabId": tab, "selector": "#go", **options}), timeout=60)
        time.sleep(0.5)  # the OS delivers a click after the call returns
        return json.loads(text)

    def clicks(self, tab):
        reply = self.call("/api/js", {"tabId": tab, "code": "JSON.stringify(window.wrappedJSObject.clicks)"})
        self.assertIn("result", reply, reply)
        return json.loads(reply["result"])

    def assert_refused(self, result, tab):
        self.assertEqual(result.get("code"), "browser_not_at_point", result)
        self.assertNotIn("ok", result)
        self.assertEqual(self.clicks(tab), [], "a refused click reached the page")


@unittest.skipUnless(TRUSTED_CLICK and os.environ.get("KITSUNE_E2E_TRUSTED_INPUT") == "1",
                     "clicks with the real pointer: set KITSUNE_E2E_TRUSTED_INPUT=1 on macOS, Windows or Linux")
class RealBrowserTrustedClickTests(_TrustedClickCase):
    HEADED = True

    def parent(self, script):
        debugger = harness.RemoteDebugger(self.browser.rdp_port)
        try:
            return debugger.evaluate_in_parent(script)
        finally:
            debugger.close()

    def shown_tab(self):
        tab = self.open_tab(self.site.origin + "/")
        front(self.browser.process.pid)
        return tab

    def test_clicks_in_a_restored_window(self):
        tab = self.shown_tab()
        self.assertEqual(self.parent(MAXIMIZE % "restore"), 3, "the window is neither maximized nor minimized")
        front(self.browser.process.pid)
        result = self.click(tab, focus=False)
        self.assertTrue(result.get("ok") and result.get("trusted"), result)
        self.assertEqual(self.clicks(tab), [True])

    def test_clicks_with_a_focus_that_succeeded(self):
        tab = self.shown_tab()
        result = self.click(tab, focus=True)
        self.assertTrue(result.get("ok"), result)
        self.assertIs(result["focused"], True, result)
        self.assertEqual(self.clicks(tab), [True])

    def test_a_second_click_where_the_pointer_was_left_clicks_too(self):
        # #733: xdotool's mousemove --sync waited 10 s for a pointer already at the point, and the
        # click after it never came.
        tab = self.shown_tab()
        for count in (1, 2):
            started = time.monotonic()
            result = self.click(tab, focus=False, restorePointer=False)
            self.assertTrue(result.get("ok"), result)
            self.assertLess(time.monotonic() - started, 5, result)
            self.assertEqual(self.clicks(tab), [True] * count)

    def test_clicks_in_a_maximized_window(self):
        # The bounds the extension reports and the window at the point must agree there too: a
        # maximized Windows window reaches past the screen's edges by its invisible borders, and
        # an X11 window manager's frame changes with the window's state.
        tab = self.shown_tab()
        self.addCleanup(self.parent, MAXIMIZE % "restore")
        self.assertEqual(self.parent(MAXIMIZE % "maximize"), 1, "the window is maximized")
        front(self.browser.process.pid)
        result = self.click(tab, focus=False)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.clicks(tab), [True])

    @unittest.skipUnless(WINDOWS or LINUX, "covers the screen with a Windows Forms or a Tk window")
    def test_refuses_under_another_apps_window(self):
        tab = self.shown_tab()
        if WINDOWS:
            other_window(self, COVERING)
        else:
            x11_covering_window(self)
        for focus in (False, True):
            with self.subTest(focus=focus):
                result = self.click(tab, focus=focus)
                self.assert_refused(result, tab)
                self.assertIn(result["state"]["reason"], ("other_window", "not_frontmost"), result)


@unittest.skipUnless(TRUSTED_CLICK and os.environ.get("KITSUNE_E2E_TRUSTED_INPUT") == "1",
                     "clicks with the real pointer: set KITSUNE_E2E_TRUSTED_INPUT=1 on macOS, Windows or Linux")
class RealBrowserHeadlessTrustedClickTests(_TrustedClickCase):
    def test_a_headless_browser_has_no_window_to_click(self):
        # #720, #731: the click went to whatever the desktop showed at that point, and answered ok.
        tab = self.open_tab(self.site.origin + "/")
        for focus in (False, True):
            with self.subTest(focus=focus):
                self.assert_refused(self.click(tab, focus=focus), tab)


if __name__ == "__main__":
    unittest.main()
