"""Navigation domains (#745): KITSUNE_ALLOWED_DOMAINS / KITSUNE_DENIED_DOMAINS on the bridge.

The in-process tests patch bridge._policy. The owned-bridge tests run `python -m kitsune.bridge` in a
temporary KITSUNE_HOME/HOME on spare ports (test_bridge_security.Bridge) with a scripted extension
on the real WebSocket; no browser, profile or user bridge is touched. The extension's blocking is
tested in tests/navigation_domains.cjs and tests/test_real_browser_navigation_domains.py.
"""
import json
import tempfile
import time
import unittest
from unittest.mock import patch

from kitsune import bridge, tools

from test_bridge_security import Bridge, _request
from test_history_lookup import HistoryExtension


class NavigationDomainPolicyTests(unittest.TestCase):
    def setUp(self):
        policy = patch.dict(bridge._policy, {"allowedDomains": ["example.com"], "deniedDomains": ["bank.example.com"]})
        policy.start()
        self.addCleanup(policy.stop)

    def test_a_domain_covers_its_subdomains_and_deny_wins(self):
        for url, allowed in [
            ("https://example.com/", True), ("http://docs.example.com:8080/a?b", True),
            ("https://EXAMPLE.com./", True), ("https://bank.example.com/", False),
            ("https://login.bank.example.com/", False), ("https://bank.example.com./", False),
            ("https://other.test/", False), ("https://notexample.com/", False),
            ("about:blank", True), ("data:text/html,x", True), ("moz-extension://x/page.html", True),
            ("file:///tmp/a.html", True), (None, True),
        ]:
            with self.subTest(url=url):
                self.assertIs(bridge._navigation_allowed(url), allowed)
        bridge._policy.update(allowedDomains=[], deniedDomains=["xn--bcher-kva.example"])
        self.assertFalse(bridge._navigation_allowed("https://bücher.example/"), "hosts compare as punycode")
        self.assertTrue(bridge._navigation_allowed("https://other.test/"), "no allow list: every other domain")

    def test_only_explicit_navigations_are_refused(self):
        error = bridge._navigation_domain_error("newTab", {"url": "https://other.test/x"})
        self.assertEqual((error["code"], error["retryable"]), ("domain_not_allowed", False))
        self.assertEqual(error["state"], {"url": "https://other.test/x", "allowedDomains": ["example.com"],
                                          "deniedDomains": ["bank.example.com"]})
        self.assertIn("KITSUNE_ALLOWED_DOMAINS", error["hint"])
        for action in ("navigate", "createWindow"):
            self.assertIsNotNone(bridge._navigation_domain_error(action, {"url": "https://other.test/"}))
        for action in ("cookies", "downloads", "saveSession"):
            self.assertIsNone(bridge._navigation_domain_error(action, {"url": "https://other.test/"}))
        self.assertIsNone(bridge._navigation_domain_error("navigate", {"url": "https://docs.example.com/"}))
        # A bare image URL is opened in the bridge's /view page: the image's URL decides.
        wrapped = bridge._wrap_image_url({"url": "https://other.test/cat.png"})
        self.assertEqual(bridge._navigation_domain_error("newTab", wrapped)["state"]["url"], "https://other.test/cat.png")
        self.assertIsNone(bridge._navigation_domain_error("newTab", bridge._wrap_image_url(
            {"url": "https://example.com/cat.png"})))
        self.assertIsNotNone(bridge._navigation_domain_error(
            "newTab", {"url": "https://other.test/", "wrappedImage": "https://example.com/cat.png"}), "url decides")
        view = f"http://127.0.0.1:{bridge.HTTP_PORT}/view?"
        self.assertEqual(bridge._navigation_domain_error("newTab", {"url": view})["state"]["url"], view,
                         "without src the /view page itself decides")
        # createWindow takes a list of URLs.
        self.assertEqual(bridge._navigation_domain_error(
            "createWindow", {"url": ["https://example.com/", "https://other.test/"]})["state"]["url"], "https://other.test/")
        self.assertEqual(bridge._check_policy("navigate", {"url": "https://other.test/"})["code"], "domain_not_allowed")

    def test_policy_updates_only_tighten(self):
        tighter = {"deniedDomains": ["bank.example.com", "mail.example.com"], "allowedDomains": ["docs.example.com"]}
        self.assertEqual(bridge._domain_lists_update(tighter, "allowedDomains", "deniedDomains"), (tighter, []))
        for body, problem in [
            ({"deniedDomains": []}, "cannot drop bank.example.com"),
            ({"allowedDomains": []}, "cannot be emptied"),
            ({"allowedDomains": ["example.com", "other.test"]}, "cannot add other.test"),
        ]:
            with self.subTest(body=body):
                updates, problems = bridge._domain_lists_update(body, "allowedDomains", "deniedDomains")
                self.assertIn(problem, "; ".join(problems))
        with self.assertRaises(ValueError):
            bridge._domain_lists_update({"allowedDomains": ["https://x.test/"]}, "allowedDomains", "deniedDomains")

    def test_set_policy_tool_sends_the_lists(self):
        with patch.object(tools, "_post", return_value={"ok": True}) as post:
            tools.browser_set_policy(allowed_domains=["example.com"], denied_domains=["bank.example.com"])
            post.assert_called_with("/api/set-policy", {"allowedDomains": ["example.com"],
                                                        "deniedDomains": ["bank.example.com"]})


class NavigationDomainExtension(HistoryExtension):
    """Records the navigationDomains messages the bridge sends besides commands."""

    HELLO = {"navigationDomains": True}

    def __init__(self, bridge_process):
        self.messages = []
        super().__init__(bridge_process, {"newTab": {"ok": True, "tabId": 5}, "navigate": {"ok": True}})

    def _on_message(self, message):
        with self.lock:
            self.messages.append(message)

    def domain_messages(self):
        with self.lock:
            return [m for m in self.messages if m.get("type") == "navigationDomains"]


class OwnedBridgeNavigationDomainTests(unittest.TestCase):
    ENV = {"KITSUNE_ALLOWED_DOMAINS": " Example.com, *.docs.test", "KITSUNE_DENIED_DOMAINS": "bank.example.com"}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bridge = Bridge(temp.name)
        self.bridge.env.update(self.ENV)
        self.bridge.start()
        self.addCleanup(self.bridge.stop)
        self.extension = NavigationDomainExtension(self.bridge)
        self.addCleanup(self.extension.close)

    def call(self, path, body=None, status=200):
        headers = self.bridge.auth()
        if body is not None:
            headers["Content-Type"] = "application/json"
        code, _, text = _request(self.bridge.http_port, "GET" if body is None else "POST", path, headers,
                                 self.bridge.host, None if body is None else json.dumps(body), timeout=20)
        self.assertEqual(code, status, text)
        return json.loads(text)

    def wait_for_messages(self, count):
        deadline = time.monotonic() + 5
        while len(self.extension.domain_messages()) < count:
            self.assertLess(time.monotonic(), deadline, self.extension.messages)
            time.sleep(0.02)
        return self.extension.domain_messages()

    def test_the_extension_gets_the_lists_when_it_connects_and_when_they_narrow(self):
        first = self.wait_for_messages(1)[0]
        self.assertEqual((first["allowedDomains"], first["deniedDomains"]),
                         (["example.com", "docs.test"], ["bank.example.com"]))
        self.assertEqual(first["viewPage"], f"http://127.0.0.1:{self.bridge.http_port}/view")
        status = self.call("/api/status")
        self.assertEqual((status["allowedDomains"], status["deniedDomains"]),
                         (["example.com", "docs.test"], ["bank.example.com"]))
        self.assertTrue(self.call("/api/set-policy", {"allowedDomains": ["docs.example.com"]})["ok"])
        self.assertEqual(self.wait_for_messages(2)[1]["allowedDomains"], ["docs.example.com"])
        self.assertTrue(self.call("/api/set-policy", {"readonly": False})["ok"])
        time.sleep(0.2)
        self.assertEqual(len(self.extension.domain_messages()), 2, "other policy changes send nothing")

    def test_set_policy_cannot_widen_the_lists(self):
        for body in [{"allowedDomains": ["example.com", "other.test"]}, {"allowedDomains": []},
                     {"deniedDomains": []}, {"readonly": True, "deniedDomains": []}]:
            with self.subTest(body=body):
                refused = self.call("/api/set-policy", body, status=403)
                self.assertEqual(refused["code"], "policy_locked")
                self.assertIn("KITSUNE_ALLOWED_DOMAINS", refused["error"])
        policy = self.call("/api/get-policy")
        self.assertEqual((policy["allowedDomains"], policy["deniedDomains"], policy["readonly"]),
                         (["example.com", "docs.test"], ["bank.example.com"], False), "a refused call changes nothing")
        self.assertEqual(self.call("/api/set-policy", {"deniedDomains": ["x y"]}, status=400)["code"], "invalid_policy")

    def test_explicit_navigations_are_refused_before_dispatch(self):
        for path, body in [("/api/new-tab", {"url": "https://other.test/"}),
                           ("/api/navigate", {"url": "https://bank.example.com/", "tabId": 5}),
                           ("/api/create-window", {"url": "https://other.test/"})]:
            with self.subTest(path=path):
                refused = self.call(path, body, status=403)
                self.assertEqual(refused["code"], "domain_not_allowed")
        batch = self.call("/api/batch", {"commands": [{"action": "newTab", "url": "https://other.test/"}]})
        self.assertEqual(batch["results"][0]["code"], "domain_not_allowed")
        self.assertTrue(self.call("/api/new-tab", {"url": "https://docs.example.com/"})["ok"])
        with self.extension.lock:
            sent = [c for c in self.extension.commands if c["action"] in ("newTab", "navigate", "createWindow")]
        self.assertEqual([c["url"] for c in sent], ["https://docs.example.com/"])


class InvalidNavigationDomainEnvironmentTests(unittest.TestCase):
    def test_an_invalid_value_stops_the_bridge_with_the_variable_name(self):
        with tempfile.TemporaryDirectory() as home:
            process = Bridge(home, env={"KITSUNE_ALLOWED_DOMAINS": "https://example.com/"}).spawn()
            try:
                process.process.wait(timeout=30)
            finally:
                process.stop()
            self.assertNotEqual(process.process.returncode, 0)
            self.assertIn("KITSUNE_ALLOWED_DOMAINS", process.log())


if __name__ == "__main__":
    unittest.main()
