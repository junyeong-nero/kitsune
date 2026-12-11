"""#745 in a real browser: KITSUNE_ALLOWED_DOMAINS limits where agent tabs load pages.

Opt-in via real_browser_harness.py. The bridge allows only 127.0.0.1, where the fixture site
serves; localhost reaches the same site under a host the list excludes. Every request the site
receives is recorded with its Host header, so a test can tell that a blocked load sent nothing.
"""
from http.server import BaseHTTPRequestHandler
import json
import threading
import time

import real_browser_harness as harness

USER_OPENS_TAB = """(async () => {
  const win = Services.wm.getMostRecentWindow('navigator:browser');
  win.gBrowser.addTrustedTab(%s);
  return true;
})()"""
USER_CLOSES_TAB = """(async () => {
  const win = Services.wm.getMostRecentWindow('navigator:browser');
  for (const tab of [...win.gBrowser.tabs]) {
    if (tab.linkedBrowser.currentURI.spec === %s) win.gBrowser.removeTab(tab);
  }
  return true;
})()"""


class _Site(BaseHTTPRequestHandler):
    requests = []  # (host, path)
    lock = threading.Lock()

    def do_GET(self):
        host = self.headers.get("Host", "")
        with self.lock:
            self.requests.append((host.split(":")[0], self.path))
        port = self.server.server_address[1]
        other = f"http://localhost:{port}"
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", f"{other}/redirected")
            self.end_headers()
            return
        body = {
            "/page": f"<title>page</title><a id=away href='{other}/away'>away</a>"
                     f"<a id=popup target=_blank href='{other}/popup'>popup</a>"
                     f"<button id=script onclick=\"location.href='{other}/script'\">go</button>"
                     "<a id=local href='/next'>next</a>",
            "/later": f"<title>later</title><script>setTimeout(() => location.href = '{other}/later', 1000)</script>",
        }.get(self.path, f"<title>{self.path}</title><h1>{self.path}</h1>")
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class _NavigationDomainCase(harness.RealBrowserTestCase):
    BRIDGE_ENV = {"KITSUNE_ALLOWED_DOMAINS": "127.0.0.1"}

    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Site)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()
        cls.other = cls.site.origin.replace("127.0.0.1", "localhost")

    def setUp(self):
        with _Site.lock:
            _Site.requests.clear()

    def post(self, path, body):
        """(HTTP status, reply) of a bridge request that may be refused with 403."""
        headers = {**self.bridge.auth(), "Content-Type": "application/json"}
        status, _, text = harness._request(self.bridge.http_port, "POST", path, headers, self.bridge.host,
                                           json.dumps(body), timeout=90)
        return status, json.loads(text)

    def localhost_requests(self):
        with _Site.lock:
            return [path for host, path in _Site.requests if host == "localhost"]

    def tab(self, tab_id):
        return next((t for t in self.call("/api/tabs")["tabs"] if t["id"] == tab_id), None)

    def assert_blocked(self, result, path):
        self.assert_error(result, "domain_not_allowed", False)
        state = result["state"]
        self.assertEqual(state["url"], self.other + path, result)
        self.assertEqual((state["allowedDomains"], state["deniedDomains"]), (["127.0.0.1"], []), result)
        self.assertIn("KITSUNE_ALLOWED_DOMAINS", result["hint"])

    def parent(self, script, *args):
        debugger = harness.RemoteDebugger(self.browser.rdp_port)
        try:
            return debugger.evaluate_in_parent(script % tuple(json.dumps(a) for a in args))
        finally:
            debugger.close()

    def assert_popup_opens_nothing(self):
        tab = self.open_tab(self.site.origin + "/page")
        before = {t["id"] for t in self.call("/api/tabs")["tabs"]}
        result = self.call("/api/click", {"tabId": tab, "selector": "#popup"})
        self.assert_blocked(result, "/popup")
        opened = {t["id"]: t for t in self.call("/api/tabs")["tabs"] if t["id"] not in before}
        for tab_id, opened_tab in opened.items():
            self.addCleanup(self.call, "/api/close-tab", {"tabId": tab_id})
            self.assertNotIn("localhost", opened_tab["url"], opened)
        self.assertEqual(self.localhost_requests(), [])
        return tab, result


class RealBrowserNavigationDomainTests(_NavigationDomainCase):
    def test_allowed_new_tab_loads_and_status_shows_the_lists(self):
        tab = self.open_tab(self.site.origin + "/page")
        self.assertEqual(self.tab(tab)["url"], self.site.origin + "/page")
        self.assertEqual(self.call("/api/status")["allowedDomains"], ["127.0.0.1"])
        self.assertEqual(self.call("/api/get-policy")["allowedDomains"], ["127.0.0.1"])

    def test_disallowed_new_tab_and_navigate_are_refused_before_dispatch(self):
        before = {t["id"] for t in self.call("/api/tabs")["tabs"]}
        status, result = self.post("/api/new-tab", {"url": self.other + "/new", "wait": True})
        self.assertEqual(status, 403)
        self.assert_blocked(result, "/new")
        self.assertEqual({t["id"] for t in self.call("/api/tabs")["tabs"]}, before, "no tab opened")
        tab = self.open_tab(self.site.origin + "/page")
        status, result = self.post("/api/navigate", {"url": self.other + "/nav", "tabId": tab})
        self.assertEqual(status, 403)
        self.assert_blocked(result, "/nav")
        self.assertEqual(self.tab(tab)["url"], self.site.origin + "/page")
        self.assertEqual(self.localhost_requests(), [])

    def test_link_click_to_a_disallowed_host_is_blocked(self):
        tab = self.open_tab(self.site.origin + "/page")
        started = time.monotonic()
        result = self.call("/api/click", {"tabId": tab, "selector": "#away"})
        self.assert_blocked(result, "/away")
        self.assertEqual(result["state"]["tabId"], tab)
        self.assertLess(time.monotonic() - started, 8, "the click does not wait for a load that never comes")
        self.assertEqual(self.tab(tab)["url"], self.site.origin + "/page")
        # An allowed link still loads.
        self.assert_ok(self.call("/api/click", {"tabId": tab, "selector": "#local"}))
        self.assertEqual(self.localhost_requests(), [])

    def test_script_navigation_to_a_disallowed_host_is_blocked(self):
        tab = self.open_tab(self.site.origin + "/page")
        self.assert_blocked(self.call("/api/click", {"tabId": tab, "selector": "#script"}), "/script")
        self.assertEqual(self.tab(tab)["url"], self.site.origin + "/page")
        self.assertEqual(self.localhost_requests(), [])

    def test_target_blank_link_to_a_disallowed_host_opens_nothing(self):
        # The popup blocker drops the synthetic click's tab; Kitsune does not open the link itself.
        tab, result = self.assert_popup_opens_nothing()
        self.assertEqual(result["state"]["tabId"], tab)

    def test_server_redirect_to_a_disallowed_host_is_blocked(self):
        started = time.monotonic()
        result = self.call("/api/new-tab", {"url": self.site.origin + "/redirect", "wait": True, "timeout": 15000})
        tab = result.get("state", {}).get("tabId")
        if tab is not None:
            self.addCleanup(self.call, "/api/close-tab", {"tabId": tab})
        self.assert_blocked(result, "/redirected")
        self.assertLess(time.monotonic() - started, 8, "new_tab does not wait out its timeout")
        self.assertNotIn("localhost", self.tab(tab)["url"])

        page = self.open_tab(self.site.origin + "/page")
        self.assert_blocked(self.call("/api/navigate", {"url": self.site.origin + "/redirect", "tabId": page}),
                            "/redirected")
        self.assertNotIn("localhost", self.tab(page)["url"])
        self.assertEqual(self.localhost_requests(), [])

    def test_a_later_page_navigation_is_reported_by_the_next_call(self):
        tab = self.open_tab(self.site.origin + "/later")
        deadline = time.monotonic() + 10
        while not any(path == "/later" for host, path in _Site.requests if host == "127.0.0.1"):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.1)
        time.sleep(2.5)  # the page's timer fires after 1 s, in a background tab after about 1 s more
        result = self.call("/api/page-info", {"tabId": tab})
        self.assertNotIn("error", result)
        warning = result.get("warning") or {}
        self.assertEqual(warning.get("code"), "domain_not_allowed", result)
        self.assertEqual(warning["state"]["url"], self.other + "/later")
        self.assertNotIn("warning", self.call("/api/page-info", {"tabId": tab}), "reported once")
        self.assertEqual(self.tab(tab)["url"], self.site.origin + "/later")
        self.assertEqual(self.localhost_requests(), [])

    def test_the_users_own_tab_navigates_freely(self):
        url = self.other + "/users-own"
        self.parent(USER_OPENS_TAB, url)
        self.addCleanup(self.parent, USER_CLOSES_TAB, url)
        deadline = time.monotonic() + 15
        while not any(t["url"] == url and t["title"] == "/users-own" for t in self.call("/api/tabs")["tabs"]):
            self.assertLess(time.monotonic(), deadline, "the user's tab did not load")
            time.sleep(0.1)
        self.assertIn("/users-own", self.localhost_requests())
        # The agent cannot copy the user's tab there: the copy would be its own (review B1).
        user_tab = next(t["id"] for t in self.call("/api/tabs")["tabs"] if t["url"] == url)
        before = {t["id"] for t in self.call("/api/tabs")["tabs"]}
        refused = self.call("/api/duplicate-tab", {"tabId": user_tab})
        self.assert_blocked(refused, "/users-own")
        self.assertEqual({t["id"] for t in self.call("/api/tabs")["tabs"]}, before, "no copy opened")

    def test_set_policy_cannot_widen_the_lists(self):
        for body in ({"allowedDomains": ["127.0.0.1", "localhost"]}, {"allowedDomains": []}):
            with self.subTest(body=body):
                status, result = self.post("/api/set-policy", body)
                self.assertEqual((status, result["code"]), (403, "policy_locked"), result)
                self.assertIn("KITSUNE_ALLOWED_DOMAINS", result["error"])
        self.assertEqual(self.call("/api/get-policy")["allowedDomains"], ["127.0.0.1"])
        tab = self.open_tab(self.site.origin + "/page")
        self.assert_blocked(self.call("/api/click", {"tabId": tab, "selector": "#away"}), "/away")


class RealBrowserNavigationDomainHistoryTests(_NavigationDomainCase):
    """The lists start empty, so an agent tab can hold a page the user denies later."""

    BRIDGE_ENV = {}

    def wait_for_url(self, tab, url):
        deadline = time.monotonic() + 10
        while self.tab(tab)["url"] != url:
            self.assertLess(time.monotonic(), deadline, f"tab {tab} is at {self.tab(tab)['url']}, not {url}")
            time.sleep(0.1)

    def test_a_forward_step_onto_a_denied_page_is_stepped_back(self):
        first, cached = self.site.origin + "/first", self.other + "/cached"
        tab = self.open_tab(first)
        self.assert_ok(self.call("/api/navigate", {"url": cached, "tabId": tab}))
        self.assertTrue(self.call("/api/set-policy", {"deniedDomains": ["localhost"]})["ok"])
        self.assert_ok(self.call("/api/back", {"tabId": tab}))
        self.wait_for_url(tab, first)
        sent = len(self.localhost_requests())
        # The browser may show the denied page from its page cache, without a request to cancel.
        result = self.call("/api/forward", {"tabId": tab})
        self.assert_error(result, "domain_not_allowed", False)
        self.assertEqual((result["state"]["url"], result["state"]["deniedDomains"]), (cached, ["localhost"]))
        self.wait_for_url(tab, first)
        self.assertEqual(len(self.localhost_requests()), sent, "nothing was sent to the denied host")


class RealBrowserNavigationDomainPopupTests(_NavigationDomainCase):
    """With popups allowed, the page itself opens the tab, which inherits the agent's ownership."""

    PROFILE_PREFS = harness.POPUPS_ALLOWED

    def test_target_blank_popup_to_a_disallowed_host_loads_nothing(self):
        tab, result = self.assert_popup_opens_nothing()
        popup = result["state"]["tabId"]
        self.assertNotEqual(popup, tab, "the popup's own load was blocked")
        self.assertTrue(self.tab(popup)["owned"], result)


if __name__ == "__main__":
    import unittest
    unittest.main()
