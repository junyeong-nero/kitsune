"""Trusted keyboard input (#346, #347): browser_trusted_type and browser_trusted_press_key.

The OS layer (focus, the window check and click, the frontmost app, posted key events) is
mocked; tests/test_real_browser_trusted_keys.py sends real keys to an isolated browser.
"""
import asyncio
import ctypes
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from kitsune import bridge

POINT = {"screenX": 760, "screenY": 604, "viewportX": 700, "viewportY": 562, "tabId": 396, "previousTabId": 324,
         "window": {"left": 0, "top": 0, "width": 1920, "height": 1080}}


class Extension:
    """send_to_extension: screenPoint answers POINT, focusState answers from `focused` (one
    value per call), every call is recorded with the posted keys in one timeline."""

    def __init__(self, timeline, focused=None, point=None):
        self.timeline, self.focused, self.point = timeline, list(focused or []), point or POINT

    async def __call__(self, action, params=None, timeout=30):
        self.timeline.append((action, dict(params or {})))
        if action == "screenPoint":
            return self.point
        if action == "focusState":
            return {"ok": True, "focused": self.focused.pop(0) if self.focused else True}
        return {"ok": True}


class TrustedKeysTestCase(unittest.TestCase):
    def setUp(self):
        self.timeline = []
        self.extension = Extension(self.timeline)
        self.frontmost = [42]
        targets = [
            patch.object(bridge.sys, "platform", "darwin"),
            patch.object(bridge, "_mac_keyboard_unavailable", return_value=None),
            patch.object(bridge, "send_to_extension", new=lambda *a, **k: self.extension(*a, **k)),
            patch.object(bridge, "_focus_check_click", return_value=(True, {"ok": True, "backend": "quartz"})),
            patch.object(bridge, "_mac_window_at", return_value=(42, "Zen", (0, 0, 1920, 1080))),
            patch.object(bridge, "_mac_frontmost_pid", side_effect=lambda: self.frontmost[0]
                         if len(self.frontmost) == 1 else self.frontmost.pop(0)),
            patch.object(bridge, "_mac_post_char", side_effect=lambda c: self.timeline.append(("char", c))),
            patch.object(bridge, "_mac_post_key", side_effect=lambda code, flags=0, text=None:
                         self.timeline.append(("key", code))),
            patch.object(bridge, "_mac_post_chord", side_effect=lambda mods, key:
                         self.timeline.append(("chord", "+".join((*mods, key))))),
            patch.object(bridge.asyncio, "sleep", new_callable=AsyncMock),
        ]
        for target in targets:
            target.start()
            self.addCleanup(target.stop)

    def posted(self):
        return [entry for entry in self.timeline if entry[0] in ("char", "key", "chord")]

    def actions(self):
        return [entry[0] for entry in self.timeline if entry[0] not in ("char", "key", "chord")]


@unittest.skipUnless(shutil.which("node"), "Node is required for background/bridge integration")
class NativeInputRestoreTests(TrustedKeysTestCase):
    """Actual Python native-input loop and JS background dispatch; only OS/page APIs are mocked."""

    def setUp(self):
        super().setUp()
        root = Path(__file__).resolve().parents[1]
        self.background = subprocess.Popen(
            ["node", "tests/native_input_restore.cjs", "--bridge"], cwd=root,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1)
        self.addCleanup(self.close_background)
        self.target = self.request({"op": "setup"})
        self.busy_kind = None
        self.interrupted = False

        async def extension(action, params=None, timeout=30):
            if action == "focusState" and self.busy_kind and self.posted() and not self.interrupted:
                self.request({"op": "input", "kind": self.busy_kind})
                self.interrupted = True
            return self.request({"op": "command", "command": {"action": action, **(params or {})}})

        self.extension = extension

    def request(self, message):
        self.background.stdin.write(json.dumps(message) + "\n")
        self.background.stdin.flush()
        line = self.background.stdout.readline()
        self.assertTrue(line, "background test driver exited without a reply")
        result = json.loads(line)
        self.assertNotIn("testError", result)
        return result

    def close_background(self):
        self.background.stdin.close()
        try:
            self.background.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.background.kill()
            self.background.wait()
        self.background.stdout.close()
        self.background.stderr.close()

    def type_text(self):
        return asyncio.run(bridge.trusted_type({"tabId": self.target["tabId"],
                                               "selector": "#field", "text": "abc"}))

    def assert_interruption_keeps_user_view(self, kind):
        self.busy_kind = kind
        result = self.type_text()
        self.assertEqual(result["code"], "user_active")
        self.assertTrue(result["retryable"])
        self.assertEqual(result["state"]["keysSent"], 1)
        self.assertEqual(self.posted(), [("char", "a")])
        tab_id = self.target["tabId"]
        state = self.request({"op": "state"})
        self.assertEqual(state["shown"], [tab_id], "native finally cleanup must leave the busy tab displayed")
        self.assertTrue(next(tab for tab in state["tabs"] if tab["id"] == tab_id)["owned"])
        self.request({"op": "release"})
        stale_restore = {"op": "command", "command": {"action": "restoreActiveTab",
                         "tabId": self.target["previousTabId"], "from": tab_id}}
        self.assertFalse(self.request(stale_restore)["restored"], "busy cleanup consumed the transition")
        self.request({"op": "activate", "tabId": 2})
        self.assertFalse(self.request(stale_restore)["restored"])
        self.assertEqual(self.request({"op": "state"})["shown"], [2])

    def test_top_input_interruption_and_finally_cleanup(self):
        self.assert_interruption_keeps_user_view("top")

    def test_frame_input_interruption_and_finally_cleanup(self):
        self.assert_interruption_keeps_user_view("frame")

    def test_navigation_interruption_and_finally_cleanup(self):
        self.assert_interruption_keeps_user_view("navigation")

    def test_idle_native_completion_restores_previous_view(self):
        result = self.type_text()
        self.assertTrue(result["ok"])
        self.assertEqual(result["keysSent"], 3)
        self.assertEqual(self.request({"op": "state"})["shown"], [self.target["previousTabId"]])


class TrustedTypeTests(TrustedKeysTestCase):
    def test_activity_before_next_key_stops_native_input_and_reports_partial_count(self):
        extension = self.extension
        busy = {"error": "user busy", "code": "user_active", "retryable": True,
                "state": {"reason": "input", "input": "wheel"}}

        async def activity(action, params=None, timeout=30):
            if action == "focusState" and self.posted():
                return busy
            return await extension(action, params, timeout)

        self.extension = activity
        result = asyncio.run(bridge.trusted_type({"tabId": 396, "selector": "#field", "text": "abc"}))
        self.assertEqual(result["code"], "user_active")
        self.assertTrue(result["retryable"])
        self.assertEqual(result["state"], {"reason": "input", "input": "wheel", "keysSent": 1})
        self.assertEqual(self.posted(), [("char", "a")])
        self.assertEqual(self.actions()[-1], "restoreActiveTab")

    def test_tab_anywhere_in_trusted_text_is_rejected_before_typing(self):
        for text in ("\t", "prefix\tsuffix", "ordinary\ntext\t"):
            with self.subTest(text=text):
                result = asyncio.run(bridge.trusted_type({"tabId": 396, "selector": "#otp", "text": text, "clear": True}))
                self.assertEqual((result["code"], result["retryable"]), ("key_denied", False))
        self.assertEqual(self.timeline, [])

    def test_types_each_character_after_checking_the_browser_and_the_field(self):
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821\n9"}))
        self.assertEqual(result, {"ok": True, "trusted": True, "keysSent": 6, "focused": True,
                                  "clickBackend": "quartz", "typed": 6})
        self.assertNotIn("4821", repr(result))
        self.assertEqual(self.posted(), [("char", c) for c in "4821\n9"])
        # Each key is preceded by a focus check; the user's tab comes back after the last key.
        self.assertEqual(self.actions(), ["screenPoint", "agentInput"] + ["focusState"] * 6 + ["restoreActiveTab"])
        self.assertEqual(self.timeline[0][1], {"selector": "#otp", "click": True})
        self.assertEqual(self.timeline[-1], ("restoreActiveTab", {"tabId": 324, "from": 396}))
        self.assertTrue(all(params.get("tabId") == 396 for action, params in self.timeline
                            if action in ("focusState", "agentInput")), "the keys stay with the clicked tab")

    def test_clear_and_submit(self):
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "12", "clear": True, "submit": True}))
        self.assertEqual((result["keysSent"], result["typed"]), (5, 2))
        self.assertEqual(self.posted(), [("chord", "Meta+a"), ("key", bridge._MAC_KEY_CODES["Backspace"]),
                                         ("char", "1"), ("char", "2"), ("key", bridge._MAC_KEY_CODES["Enter"])])

    def test_stops_when_another_app_comes_to_the_front(self):
        self.frontmost[:] = [42, 42, 4515]
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821"}))
        self.assertEqual((result["code"], result["state"]), ("keyboard_focus_lost",
                                                             {"reason": "not_frontmost", "keysSent": 2}))
        self.assertEqual(self.posted(), [("char", "4"), ("char", "8")])
        self.assertEqual(self.actions()[-1], "restoreActiveTab")

    def test_stops_when_the_field_loses_the_pages_focus(self):
        self.extension.focused = [True, False]
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821"}))
        self.assertEqual(result["state"], {"reason": "target_not_focused", "keysSent": 1})
        self.assertEqual(self.posted(), [("char", "4")])
        self.assertEqual(self.actions()[-1], "restoreActiveTab")

    def test_a_refused_click_types_nothing(self):
        refused = {"error": "Another browser window or panel ...", "code": "browser_not_at_point", "retryable": True}
        with patch.object(bridge, "_focus_check_click", return_value=(True, refused)):
            self.assertEqual(asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821"})), refused)
        self.assertEqual(self.posted(), [])
        self.assertEqual(self.actions(), ["screenPoint", "restoreActiveTab"])

    def test_an_unknown_browser_pid_types_nothing(self):
        with patch.object(bridge, "_mac_window_at", return_value=None):
            result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821"}))
        self.assertEqual(result["state"]["reason"], "not_frontmost")
        self.assertEqual(self.posted(), [])

    def test_invalid_requests_send_nothing(self):
        for params, error in (({"selector": "#otp"}, "non-empty text"), ({"text": "1"}, "selector or ref"),
                              ({"selector": "#otp", "text": "x" * 1001}, "1000 characters"),
                              ({"selector": "#otp", "text": "1", "delayMs": 5000}, "delayMs")):
            with self.subTest(error=error):
                self.assertIn(error, asyncio.run(bridge.trusted_type(params))["error"])
        self.assertEqual(self.timeline, [])

    def test_other_platforms_and_missing_permission_type_nothing(self):
        with patch.object(bridge.sys, "platform", "linux"):
            self.assertEqual(KEYBOARD_UNAVAILABLE()["code"], "unsupported_platform")
        # Windows needs no extra package or permission (#718).
        with patch.object(bridge.sys, "platform", "win32"), \
             patch.object(bridge, "_mac_keyboard_unavailable", return_value={"error": "mac"}):
            self.assertIsNone(bridge._keyboard_unavailable())
        # pyobjc is there (faked: the check only imports it), the permission is not.
        with patch.dict("sys.modules", {"AppKit": object(), "Quartz": object()}), \
             patch.object(bridge, "_mac_accessibility_trusted", return_value=False), \
             patch.object(bridge, "_mac_accessibility_prompt"), \
             patch.object(bridge, "_mac_responsible_app", return_value=None):
            refused = KEYBOARD_UNAVAILABLE()
        with patch.dict("sys.modules", {"AppKit": None}):
            self.assertEqual(KEYBOARD_UNAVAILABLE()["code"], "unsupported_platform")
        self.assertEqual((refused["code"], refused["retryable"]), ("permission_required", False))

    def test_the_text_is_kept_out_of_the_audit_log(self):
        self.assertEqual(bridge._audit_params("trustedType", {"selector": "#otp", "text": "482193"}),
                         {"selector": "#otp", "text": bridge.AUDIT_REDACTED})

    def test_the_request_timeout_covers_every_key(self):
        self.assertGreater(bridge._trusted_keys_timeout({"text": "x" * 1000, "delayMs": 30}), 35 + 1000 * 0.03)
        self.assertEqual(bridge._trusted_keys_timeout({"text": "", "delayMs": 30}), 35)


# The real check, captured before TrustedKeysTestCase patches it.
KEYBOARD_UNAVAILABLE = bridge._mac_keyboard_unavailable


class TrustedPressKeyTests(TrustedKeysTestCase):
    def test_browser_target_shortcuts_cannot_escape_an_owned_tab(self):
        for keys in ("Tab", "Shift+Tab", "Meta+1", "Control+9", "Alt+2", "Shift+Meta+1", "Control+Tab", "Shift+Control+Tab",
                     "Control+PageDown", "Control+PageUp", "Meta+Alt+ArrowLeft", "Meta+[", "Meta+]",
                     "Meta+L", "Control+L", "Meta+K", "Control+K", "Alt+D", "F6", "Shift+F6",
                     "Meta+N", "Control+N", "Shift+Meta+N", "Meta+T", "Shift+Meta+T", "Control+Shift+T",
                     "Meta+R", "Control+R", "F5", "Control+F5", "Alt+Home", "Alt+ArrowRight",
                     "Meta+Alt+I", "Control+Shift+I", "Control+Shift+M", "Control+Shift+P", "Meta+Shift+P",
                     "Control+Shift+A", "Control+U", "F12", "Meta+`", "Control+F4", "Alt+F4", "Meta+Q"):
            with self.subTest(keys=keys):
                result = asyncio.run(bridge.trusted_press_key({"tabId": 396, "selector": "#otp", "keys": keys}))
                self.assertEqual(result.get("code"), "key_denied", result)
                self.assertIs(result["retryable"], False)
        self.assertEqual(self.timeline, [], "refuse before showing, focusing or posting keys")

    def test_find_and_editing_chords_still_use_the_owned_field_focus_checks(self):
        for keys in ("Meta+F", "Control+F", "Meta+A", "Meta+C", "Meta+V", "Meta+X", "Meta+Z",
                     "Control+ArrowLeft", "Shift+ArrowRight", "Backspace"):
            with self.subTest(keys=keys):
                self.timeline.clear()
                result = asyncio.run(bridge.trusted_press_key({"tabId": 396, "selector": "#otp", "keys": keys}))
                self.assertTrue(result["ok"], result)
                self.assertEqual(len(self.posted()), 1)
                self.assertIn("focusState", self.actions())
        self.timeline.clear()
        self.extension.focused = [False]
        self.assertEqual(asyncio.run(bridge.trusted_press_key({"tabId": 396, "selector": "#otp", "keys": "Meta+F"}))["code"],
                         "keyboard_focus_lost")
        self.assertEqual(self.posted(), [])

    def test_unrecognized_modifier_and_key_aliases_fail_without_input(self):
        for keys in ("Cmd+1", "Command+1", "Ctrl+Tab", "Option+ArrowLeft", "ControlOrMeta+L",
                     "Meta+Digit1", "Meta+Return", "meta+1", "Meta+1 Meta+2", "Meta+C Tab", "Meta+C,Shift+Tab", ["Meta+C", "Tab"]):
            with self.subTest(keys=keys):
                self.assertIn("error", asyncio.run(bridge.trusted_press_key({"tabId": 396, "selector": "#otp", "keys": keys})))
        self.assertEqual(self.timeline, [])

    def test_explicit_writable_retains_tab_shortcuts_but_not_always_denied_escapes(self):
        token = bridge._user_tabs_writable.set(True)
        self.addCleanup(bridge._user_tabs_writable.reset, token)
        self.assertTrue(asyncio.run(bridge.trusted_press_key({"tabId": 396, "selector": "#otp", "keys": "Meta+1"}))["ok"])
        self.assertEqual(self.posted(), [("chord", "Meta+1")])
        self.timeline.clear()
        self.assertEqual(asyncio.run(bridge.trusted_press_key({"tabId": 396, "selector": "#otp", "keys": "Meta+Q"}))["code"],
                         "key_denied")
        self.assertEqual(self.timeline, [])

    def test_presses_the_chord_once_the_target_is_focused(self):
        result = asyncio.run(bridge.trusted_press_key({"selector": "#otp", "keys": "Meta+V"}))
        self.assertEqual((result["ok"], result["keys"], result["keysSent"]), (True, "Meta+v", 1))
        self.assertEqual(self.posted(), [("chord", "Meta+v")])
        self.assertEqual(self.actions(), ["screenPoint", "agentInput", "focusState", "restoreActiveTab"])

    def test_chords_that_close_quit_or_leave_the_browser_are_refused_in_any_order(self):
        for keys in ("Meta+Q", "Meta+W", "Shift+Meta+W", "Meta+Shift+w", "Alt+Meta+Escape", "Meta+Tab",
                     "Control+W", "Alt+F4", "Meta+Space"):
            with self.subTest(keys=keys):
                refused = asyncio.run(bridge.trusted_press_key({"selector": "#otp", "keys": keys}))
                self.assertEqual((refused["code"], refused["retryable"]), ("key_denied", False))
        self.assertEqual(self.timeline, [])

    def test_chord_parsing(self):
        self.assertEqual(bridge._parse_trusted_chord("Control+Shift+T"), (("Shift", "Control"), "t", "Shift+Control+t"))
        self.assertEqual(bridge._parse_trusted_chord("Enter"), ((), "Enter", "Enter"))
        for keys in ("", "Hyper+x", "Meta+Meta+v", "Meta+NotAKey", None):
            with self.subTest(keys=keys):
                self.assertIn("error", bridge._parse_trusted_chord(keys))


VK_SHIFT, VK_CONTROL, VK_LWIN, VK_RETURN, VK_BACK, VK_LEFT = 0x10, 0x11, 0x5B, 0x0D, 0x08, 0x25
UNICODE, KEYUP, EXTENDED = bridge.KEYEVENTF_UNICODE, bridge.KEYEVENTF_KEYUP, bridge.KEYEVENTF_EXTENDEDKEY
TAB_WINDOW, OTHER_FIREFOX_WINDOW, OTHER_APP_WINDOW = 1042, 2042, 9042


class WindowsTrustedKeysTests(unittest.TestCase):
    """#718: SendInput keys on Windows, with user32 mocked. Each key needs the foreground window
    to be the tab's own window, the one at the click point (WindowFromPoint's root)."""

    def setUp(self):
        self.timeline, self.inserted = [], []
        self.extension = Extension(self.timeline)
        self.foreground = [TAB_WINDOW]
        # Child windows 42 and 77 belong to the tab's window; 2077 to another window of the browser.
        roots = {42: TAB_WINDOW, 77: TAB_WINDOW, 2077: OTHER_FIREFOX_WINDOW}
        self.user32 = Mock(
            WindowFromPoint=Mock(return_value=42),
            GetAncestor=Mock(side_effect=lambda hwnd, flag: roots.get(hwnd, hwnd)),
            GetForegroundWindow=Mock(side_effect=lambda: self.foreground[0] if len(self.foreground) == 1
                                     else self.foreground.pop(0)),
            MapVirtualKeyW=Mock(side_effect=lambda code, kind: 0x100 + code),
            SendInput=Mock(side_effect=self.send_input))
        targets = [
            patch.object(bridge.sys, "platform", "win32"),
            patch.object(bridge.ctypes, "windll", SimpleNamespace(user32=self.user32), create=True),
            patch.object(bridge, "send_to_extension", new=lambda *a, **k: self.extension(*a, **k)),
            patch.object(bridge, "_focus_check_click", return_value=(True, {"ok": True, "backend": "win32"})),
            patch.object(bridge.asyncio, "sleep", new_callable=AsyncMock),
        ]
        for target in targets:
            target.start()
            self.addCleanup(target.stop)

    def send_input(self, count, inputs, size):
        self.assertEqual(size, ctypes.sizeof(bridge._Win32Input))
        events = [(item.type, item.u.ki.wVk, item.u.ki.wScan, item.u.ki.dwFlags) for item in inputs[:count]]
        self.assertTrue(all(kind == bridge.INPUT_KEYBOARD for kind, *_ in events))
        self.timeline.append(("SendInput", [event[1:] for event in events]))
        return self.inserted.pop(0) if self.inserted else count

    def sent(self):
        return [entry[1] for entry in self.timeline if entry[0] == "SendInput"]

    def test_input_struct_has_the_size_send_input_checks(self):
        # sizeof(INPUT) on 64-bit Windows; SendInput inserts nothing when cbSize differs.
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(bridge._Win32Input), 40)
        self.assertEqual(set(bridge._WIN32_KEY_CODES), set(bridge._MAC_KEY_CODES))

    def test_types_unicode_characters_after_checking_the_window_and_the_field(self):
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4é\n😀"}))
        self.assertEqual(result, {"ok": True, "trusted": True, "keysSent": 4, "focused": True,
                                  "clickBackend": "win32", "typed": 4})
        self.assertEqual(self.sent(), [
            [(0, ord("4"), UNICODE), (0, ord("4"), UNICODE | KEYUP)],
            [(0, 0xE9, UNICODE), (0, 0xE9, UNICODE | KEYUP)],
            [(VK_RETURN, 0x100 + VK_RETURN, 0), (VK_RETURN, 0x100 + VK_RETURN, KEYUP)],
            # One event pair per UTF-16 unit, whatever the keyboard layout.
            [(0, 0xD83D, UNICODE), (0, 0xD83D, UNICODE | KEYUP), (0, 0xDE00, UNICODE), (0, 0xDE00, UNICODE | KEYUP)],
        ])
        self.assertEqual([entry[0] for entry in self.timeline if entry[0] != "SendInput"],
                         ["screenPoint", "agentInput"] + ["focusState"] * 4 + ["restoreActiveTab"])
        point = self.user32.WindowFromPoint.call_args.args[0]
        self.assertEqual((point.x, point.y), (760, 604))

    def test_clear_selects_all_with_control_and_submit_presses_enter(self):
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "1", "clear": True, "submit": True}))
        self.assertEqual((result["keysSent"], result["typed"]), (4, 1))
        a = ord("A")
        self.assertEqual(self.sent(), [
            [(VK_CONTROL, 0x100 + VK_CONTROL, 0), (a, 0x100 + a, 0), (a, 0x100 + a, KEYUP),
             (VK_CONTROL, 0x100 + VK_CONTROL, KEYUP)],
            [(VK_BACK, 0x100 + VK_BACK, 0), (VK_BACK, 0x100 + VK_BACK, KEYUP)],
            [(0, ord("1"), UNICODE), (0, ord("1"), UNICODE | KEYUP)],
            [(VK_RETURN, 0x100 + VK_RETURN, 0), (VK_RETURN, 0x100 + VK_RETURN, KEYUP)],
        ])

    def test_presses_a_chord_with_virtual_key_codes(self):
        result = asyncio.run(bridge.trusted_press_key({"selector": "#otp", "keys": "Control+Shift+ArrowLeft"}))
        self.assertEqual((result["ok"], result["keys"], result["keysSent"]), (True, "Shift+Control+ArrowLeft", 1))
        self.assertEqual(self.sent(), [[
            (VK_SHIFT, 0x110, 0), (VK_CONTROL, 0x111, 0), (VK_LEFT, 0x125, EXTENDED),
            (VK_LEFT, 0x125, EXTENDED | KEYUP), (VK_CONTROL, 0x111, KEYUP), (VK_SHIFT, 0x110, KEYUP)]])
        self.assertTrue(asyncio.run(bridge.trusted_press_key({"selector": "#otp", "keys": "Control+V"}))["ok"])

    def test_stops_when_another_window_comes_to_the_front(self):
        # Another app's window, another window of the same browser (the pid would match), or none.
        for window in (OTHER_APP_WINDOW, 2077, 0):
            with self.subTest(window=window):
                self.timeline.clear()
                # Before focusState and at SendInput for each of the first two keys.
                self.foreground[:] = [TAB_WINDOW, 77, TAB_WINDOW, 77, window]
                result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821"}))
                self.assertEqual((result["code"], result["state"]),
                                 ("keyboard_focus_lost", {"reason": "not_frontmost", "keysSent": 2}))
                self.assertEqual(len(self.sent()), 2)
                self.assertEqual(self.timeline[-1][0], "restoreActiveTab")

    def test_window_changes_while_focus_state_is_pending(self):
        extension = self.extension

        async def switch_window(action, params=None, timeout=30):
            reply = await extension(action, params, timeout)
            if action == "focusState" and self.sent():
                # The page's positive answer is already stale when it reaches the bridge.
                self.foreground[:] = [OTHER_APP_WINDOW]
            return reply

        self.extension = switch_window
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821"}))
        self.assertEqual((result["code"], result["state"]),
                         ("keyboard_focus_lost", {"reason": "not_frontmost", "keysSent": 1}))
        self.assertEqual(self.sent(), [[(0, ord("4"), UNICODE), (0, ord("4"), UNICODE | KEYUP)]])
        self.assertEqual(self.timeline[-1][0], "restoreActiveTab")

    def test_window_changes_while_preparing_a_chord(self):
        def map_key(code, kind):
            self.foreground[:] = [OTHER_FIREFOX_WINDOW]
            return 0x100 + code

        self.user32.MapVirtualKeyW.side_effect = map_key
        result = asyncio.run(bridge.trusted_press_key({"selector": "#otp", "keys": "Control+V"}))
        self.assertEqual((result["code"], result["state"]),
                         ("keyboard_focus_lost", {"reason": "not_frontmost", "keysSent": 0}))
        self.user32.SendInput.assert_not_called()
        self.assertEqual(self.timeline[-1][0], "restoreActiveTab")

    def test_no_window_at_the_point_types_nothing(self):
        self.user32.WindowFromPoint.return_value = 0
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821"}))
        self.assertEqual(result["state"], {"reason": "not_frontmost", "keysSent": 0})
        self.user32.SendInput.assert_not_called()

    def test_another_window_at_the_point_or_a_failed_focus_types_nothing(self):
        # The real focusing click and its window check (#720), with only its OS calls mocked.
        for focused, window, reason in ((True, (9000, "Code", (0, 0, 1920, 1080)), "other_window"),
                                        (True, (4242, "firefox", (1920, 0, 1920, 1080)), "other_browser_window"),
                                        (False, (4242, "firefox", (0, 0, 1920, 1080)), "not_frontmost")):
            with self.subTest(reason=reason), \
                 patch.object(bridge, "_focus_check_click", new=FOCUS_CHECK_CLICK), \
                 patch.object(bridge, "_focus_browser_window", return_value=focused), \
                 patch.object(bridge, "_windows_window_at", return_value=window), \
                 patch.object(bridge, "_native_click_screen") as click, \
                 patch.object(bridge.time, "sleep"):
                self.timeline.clear()
                result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "4821"}))
            self.assertEqual((result["code"], result["state"]["reason"]), ("browser_not_at_point", reason))
            click.assert_not_called()
            self.user32.SendInput.assert_not_called()
            self.assertEqual([entry[0] for entry in self.timeline], ["screenPoint", "restoreActiveTab"])

    def test_a_short_send_input_count_is_an_error(self):
        # UIPI: SendInput inserts fewer events than asked, here none of the second key's.
        self.inserted[:] = [2, 0]
        result = asyncio.run(bridge.trusted_type({"selector": "#otp", "text": "48"}))
        self.assertEqual((result["code"], result["retryable"]), ("keyboard_input_blocked", False))
        self.assertEqual(result["state"], {"reason": "send_input_short", "inserted": 0, "requested": 2,
                                           "keysSent": 1})
        self.assertNotIn("48", repr(result))
        # The key-up events go again, so no key stays down; then the user's tab comes back.
        self.assertEqual(self.sent()[1:], [[(0, ord("8"), UNICODE), (0, ord("8"), UNICODE | KEYUP)],
                                           [(0, ord("8"), UNICODE | KEYUP)]])
        self.assertEqual(self.timeline[-1][0], "restoreActiveTab")

    def test_windows_shortcuts_are_refused_before_anything_is_sent(self):
        token = bridge._user_tabs_writable.set(True)
        self.addCleanup(bridge._user_tabs_writable.reset, token)
        for keys in ("Meta+V", "Meta+L", "Meta+D", "Meta+R", "Shift+Meta+S", "Alt+Tab", "Shift+Alt+Tab",
                     "Alt+Escape", "Control+Escape", "Alt+Space", "Control+Shift+Escape", "Alt+F4", "Control+W"):
            with self.subTest(keys=keys):
                result = asyncio.run(bridge.trusted_press_key({"tabId": 396, "selector": "#otp", "keys": keys}))
                self.assertEqual((result.get("code"), result.get("retryable")), ("key_denied", False), result)
        self.assertEqual(self.timeline, [], "refuse before showing, focusing or posting keys")
        self.user32.SendInput.assert_not_called()
        # The same chords are not Windows shortcuts on macOS.
        with patch.object(bridge.sys, "platform", "darwin"):
            self.assertIsNone(bridge._trusted_key_refusal({"keys": "Meta+V"}))
            self.assertIsNone(bridge._trusted_key_refusal({"keys": "Alt+Space"}))


# The real focusing click, captured before WindowsTrustedKeysTests patches it.
FOCUS_CHECK_CLICK = bridge._focus_check_click


class AskBeforeActTests(unittest.TestCase):
    def held(self, action, params):
        async def describe(action, params, inspect):
            return {"tabId": 7, "url": "https://shop.example/"}

        with patch.object(bridge, "_describe_target", new=describe):
            return asyncio.run(bridge._held_reason(action, params))

    def test_submit_and_outside_page_chords_are_held_others_follow_the_page(self):
        self.assertEqual(self.held("trustedType", {"selector": "#q", "text": "1", "submit": True})[0], "submit")
        self.assertEqual(self.held("trustedPressKey", {"selector": "#q", "keys": "Meta+S"})[0], "outside_page_keys")
        self.assertIsNone(self.held("trustedType", {"selector": "#q", "text": "1"}))
        self.assertIsNone(self.held("trustedPressKey", {"selector": "#q", "keys": "Meta+V"}))


if __name__ == "__main__":
    unittest.main()
