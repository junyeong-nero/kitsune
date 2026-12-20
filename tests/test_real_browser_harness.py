"""Real-browser launch guard (#96) and extension readiness (#795); runs without a browser."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

import real_browser_harness as harness


class ExtensionCopyGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def prepared_browser(self, ws_port=40000):
        # Prepares the copy and profile only; nothing is launched.
        return harness.RealBrowser("unused-binary", self.root, ws_port, harness.POPUPS_ALLOWED,
                                   {"extra.js": "'use strict';\n"})

    def test_prepared_copy_targets_the_test_bridge_and_passes(self):
        browser = self.prepared_browser()
        background = (browser.extension / "background" / "background.js").read_text(encoding="utf-8")
        self.assertIn("'ws://127.0.0.1:40000'", background)
        self.assertIn("background/extra.js", (browser.extension / "manifest.json").read_text(encoding="utf-8"))
        prefs = (browser.profile / "user.js").read_text(encoding="utf-8")
        self.assertIn('user_pref("dom.disable_open_during_load", false);', prefs)
        harness.check_extension_copy(browser.extension, 40000)

    def test_unmodified_extension_is_refused(self):
        with self.assertRaisesRegex(AssertionError, "unmodified extension"):
            harness.check_extension_copy(harness.REPO / "extension", 40000)

    def test_copy_still_naming_the_default_port_is_refused(self):
        extension = self.root / "extension"
        shutil.copytree(harness.REPO / "extension", extension)
        with self.assertRaisesRegex(AssertionError, "default bridge port"):
            harness.check_extension_copy(extension, 40000)

    def test_any_script_naming_the_default_port_is_refused(self):
        browser = self.prepared_browser()
        (browser.extension / "content" / "late.js").write_text("fetch('http://127.0.0.1:47652')", encoding="utf-8")
        with self.assertRaisesRegex(AssertionError, "late.js still names the default bridge port"):
            harness.check_extension_copy(browser.extension, 40000)

    def test_bridge_on_the_default_port_is_refused_before_launch(self):
        browser = self.prepared_browser(ws_port=47652)
        with self.assertRaisesRegex(AssertionError, "test bridge must not use the default bridge port"):
            browser.start()
        self.assertIsNone(browser.process)


class WaitForExtensionTests(unittest.TestCase):
    def setUp(self):
        class Suite(harness.RealBrowserTestCase):
            bridge = Mock(http_port=1234, host="owned")
            browser = Mock()

        self.wait = Suite.wait_for_extension
        self.connected = {"extension_connected": True, "extension_generation": 2}
        self.status = Suite.bridge.status
        self.status.return_value = self.connected
        Suite.bridge.log.return_value = "owned bridge output"
        Suite.browser.log.return_value = "owned browser output"
        self.now = 0.0
        clock = Mock(monotonic=lambda: self.now, sleep=self.advance)
        self.tabs = Mock(return_value=(200, {}, '{"tabs": []}'))
        for target in (patch.object(harness, "time", clock), patch.object(harness, "_request", self.tabs)):
            target.start()
            self.addCleanup(target.stop)

    def advance(self, seconds):
        self.now += seconds

    def assert_failed_start(self, probe, message):
        with self.assertRaises(AssertionError) as failure:
            self.wait()
        for text in (probe, message, "owned bridge output", "owned browser output"):
            self.assertIn(text, str(failure.exception))
        self.assertIsInstance(failure.exception.__cause__, TimeoutError)

    def test_slow_tabs_reply_gets_the_remaining_budget_in_one_request(self):
        def status(timeout):
            self.assertEqual(timeout, harness.START_TIMEOUT)
            self.advance(3)
            return self.connected

        def tabs(port, method, path, headers, host, timeout):
            self.assertEqual((method, path), ("GET", "/api/tabs"))
            self.assertEqual(timeout, harness.START_TIMEOUT - 3)
            self.advance(8)  # Beyond the old socket timeout, within getTabs' command timeout.
            return 200, {}, '{"tabs": []}'

        self.status.side_effect = status
        self.tabs.side_effect = tabs
        self.assertEqual(self.wait(), self.connected)
        self.tabs.assert_called_once()

    def test_unanswered_tabs_is_not_replayed_and_keeps_both_logs(self):
        self.tabs.side_effect = TimeoutError("socket timed out")
        self.assert_failed_start("/api/tabs", "socket timed out")
        self.tabs.assert_called_once()

    def test_bridge_command_timeout_is_not_replayed(self):
        self.tabs.return_value = (200, {}, '{"code":"timeout","error":"Command timed out after 30s"}')
        self.assert_failed_start("/api/tabs", "Command timed out after 30s")
        self.tabs.assert_called_once()

    def test_unanswered_status_keeps_both_logs(self):
        self.status.side_effect = TimeoutError("status timed out")
        self.assert_failed_start("/api/status", "status timed out")
        self.tabs.assert_not_called()

    def test_status_that_consumes_the_budget_leaves_no_time_for_tabs(self):
        def late_status(timeout):
            self.advance(timeout)
            return self.connected

        self.status.side_effect = late_status
        self.assert_failed_start("/api/status", "deadline")
        self.tabs.assert_not_called()

    def test_late_tabs_reply_cannot_pass_the_deadline(self):
        def late(*args, **kwargs):
            self.advance(harness.START_TIMEOUT + 1)
            return 200, {}, '{"tabs": []}'

        self.tabs.side_effect = late
        self.assert_failed_start("/api/tabs", "deadline")
        self.tabs.assert_called_once()

    def test_disconnected_polling_stops_at_the_deadline(self):
        self.status.return_value = {"extension_connected": False}
        with patch.object(harness, "START_TIMEOUT", 0.125):
            self.assert_failed_start("/api/status", "deadline")
        self.assertEqual(self.now, 0.125)
        self.tabs.assert_not_called()

    def test_waits_for_a_new_generation_that_answers(self):
        self.status.side_effect = [{**self.connected, "extension_generation": 1}, self.connected, self.connected]
        self.tabs.side_effect = [(200, {}, '{"code":"extension_disconnected"}'), (200, {}, '{"tabs": []}')]
        self.assertEqual(self.wait(after_generation=1), self.connected)
        self.assertEqual(self.status.call_count, 3)
        self.assertEqual(self.tabs.call_count, 2)


if __name__ == "__main__":
    unittest.main()
