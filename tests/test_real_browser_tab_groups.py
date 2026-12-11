"""Issue #742 in a real browser: agent tabs go into a collapsed tab group per client and window.

Opt-in and built on tests/real_browser_harness.py, which documents how to run it. The browser,
not the agent, opens the user's tabs and makes the user's groups (privileged scripts on
gBrowser, as a click in the tab strip would); the tab strip is read the same way. A second client
is a second owner id (OWNER_HEADER). The options page is opened in a tab and its checkbox clicked
through a frame script, so options.js stores the setting as it does for the user.

Zen groups nothing (#742: collapsing there hides no tab, and a group across spaces breaks its
tabs, zen-browser/desktop#16518): on Zen the Firefox checks are skipped, and the Zen checks
confirm the agent's tabs open as before.
"""
from http.server import BaseHTTPRequestHandler
import json
import time
from unittest.mock import patch

import real_browser_harness as harness
from kitsune.task_modes import OWNER_HEADER

OWNER_ID = "e2e-groups-owner"
OTHER_OWNER_ID = "e2e-groups-other"


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = (f'<title>{self.path}</title><a id="new" href="{self.path}-opened" target="_blank">new tab</a>'
                .encode())
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


# Every browser window's tabs (url, group id) and groups, the selected tab of each, and which
# window is focused. Zen's empty tab is left out.
STRIP = """(async () => {
  const windows = [...Services.wm.getEnumerator('navigator:browser')];
  const url = tab => tab.linkedBrowser.currentURI.spec;
  return {
    focused: windows.indexOf(Services.focus.activeWindow), mostRecent: windows.indexOf(Services.wm.getMostRecentWindow('navigator:browser')),
    windows: windows.map(win => ({
      selected: url(win.gBrowser.selectedTab),
      tabs: win.gBrowser.tabs.filter(tab => !tab.hasAttribute('zen-empty-tab'))
        .map(tab => ({ url: url(tab), group: tab.group?.id ?? null, pinned: tab.pinned })),
      groups: (win.gBrowser.tabGroups || []).map(group => ({ id: group.id, label: group.label, color: group.color,
        collapsed: group.collapsed, urls: group.tabs.map(url) })),
    })),
  };
})()"""
# The user opens url in a background tab of the first window.
USER_OPENS = """(async () => {
  const win = [...Services.wm.getEnumerator('navigator:browser')][0];
  const tab = win.gBrowser.addTab(%s, {triggeringPrincipal: Services.scriptSecurityManager.getSystemPrincipal(),
                                       inBackground: true});
  for (let i = 0; i < 100 && tab.linkedBrowser.currentURI.spec !== %s; i++) await new Promise(r => win.setTimeout(r, 100));
  return true;
})()"""
# The user groups the tabs at urls, collapses the group if asked, and shows the tab at selected.
USER_GROUPS = """(async () => {
  const win = Services.wm.getMostRecentWindow('navigator:browser');
  const urls = %s;
  const tabs = win.gBrowser.tabs.filter(tab => urls.includes(tab.linkedBrowser.currentURI.spec));
  const group = win.gBrowser.addTabGroup(tabs, {label: %s, color: 'blue', insertBefore: tabs[0]});
  const selected = %s;
  if (selected) win.gBrowser.selectedTab = tabs.find(tab => tab.linkedBrowser.currentURI.spec === selected);
  group.collapsed = %s;
  return group.id;
})()"""
CLOSE_TABS_STARTING = """(async () => {
  for (const win of Services.wm.getEnumerator('navigator:browser')) {
    for (const tab of [...win.gBrowser.tabs]) {
      if (tab.linkedBrowser.currentURI.spec.startsWith(%s)) win.gBrowser.removeTab(tab);
    }
  }
  return true;
})()"""
# A second browser window, focused; answers its index.
OPEN_WINDOW = """(async () => {
  const {BrowserWindowTracker} = ChromeUtils.importESModule('resource:///modules/BrowserWindowTracker.sys.mjs');
  const win = await BrowserWindowTracker.promiseOpenWindow();
  win.focus();
  return [...Services.wm.getEnumerator('navigator:browser')].indexOf(win);
})()"""
CLOSE_WINDOW = """(async () => {
  const windows = [...Services.wm.getEnumerator('navigator:browser')];
  const win = windows[%s];
  const closed = new Promise(resolve => win.addEventListener('unload', resolve, {once: true}));
  // Closing it from this evaluation directly does not return.
  Services.tm.dispatchToMainThread(() => win.close());
  await closed;
  windows[0].focus();
  return true;
})()"""
# Opens the options page in a background tab, reads its tab-group setting, clicks the checkbox
# when click is true, and closes the tab.
OPTIONS = """(async () => {
  const policy = WebExtensionPolicy.getByID(%(extension)s);
  const url = `moz-extension://${policy.mozExtensionHostname}/options/options.html`;
  const win = Services.wm.getMostRecentWindow('navigator:browser');
  const sleep = ms => new Promise(resolve => win.setTimeout(resolve, ms));
  const tab = win.gBrowser.addTab(url, {triggeringPrincipal: Services.scriptSecurityManager.getSystemPrincipal(),
                                        inBackground: true});
  try {
    for (let i = 0; i < 100 && tab.linkedBrowser.currentURI.spec !== url; i++) await sleep(100);
    const name = 'kitsune-e2e-options-' + Math.random();
    const frame = (name, click) => {
      const read = () => {
        const box = content.document.getElementById('group-agent-tabs');
        const hint = content.document.getElementById('group-agent-tabs-hint');
        return box && { checked: box.checked, disabled: box.disabled, hint: hint.hidden ? null : hint.textContent };
      };
      const answer = () => {
        const state = read();
        // options.js fills in the box once it has read the browser and the stored setting.
        if (content.document.readyState !== 'complete' || !state) return content.setTimeout(answer, 50);
        content.setTimeout(() => {
          if (click) content.document.getElementById('group-agent-tabs').click();
          content.setTimeout(() => sendAsyncMessage(name, { before: state, after: read() }), 300);
        }, 300);
      };
      answer();
    };
    let listener;
    const reply = new Promise((resolve, reject) => {
      listener = message => resolve(message.data);
      win.setTimeout(() => reject(new Error('the options page frame script did not answer')), 10000);
    });
    tab.linkedBrowser.messageManager.addMessageListener(name, listener);
    tab.linkedBrowser.messageManager.loadFrameScript('data:,' + encodeURIComponent(
      `(${frame})(${JSON.stringify(name)}, ${JSON.stringify(%(click)s)})`), false);
    try {
      return await reply;
    } finally {
      tab.linkedBrowser.messageManager.removeMessageListener(name, listener);
    }
  } finally {
    win.gBrowser.removeTab(tab);
  }
})()"""


class _TabGroupChecks:
    @classmethod
    def setUpClass(cls):
        cls.page = harness.FixtureServer(_Page)
        cls.addClassCleanup(cls.page.stop)
        super().setUpClass()
        cls.auth = cls.bridge.auth
        owner = patch.object(cls.bridge, "auth", side_effect=lambda: {**cls.auth(), OWNER_HEADER: OWNER_ID})
        owner.start()
        cls.addClassCleanup(owner.stop)
        cls.zen = cls.parent_once("Services.appinfo.name") == "Zen"

    @classmethod
    def parent_once(cls, script):
        debugger = harness.RemoteDebugger(cls.browser.rdp_port)
        try:
            return debugger.evaluate_in_parent(script)
        finally:
            debugger.close()

    def parent(self, script, *args, **named):
        """Runs script with args (%s) or named (%(name)s) filled in as JSON."""
        if named:
            script %= {key: json.dumps(value) for key, value in named.items()}
        elif args:
            script %= tuple(json.dumps(arg) for arg in args)
        return self.parent_once(script)

    def setUp(self):
        self.prefix = f"{self.page.origin}/{self._testMethodName}"
        self.addCleanup(self.parent, CLOSE_TABS_STARTING, self.prefix)

    def skip_on_zen(self):
        if self.zen:
            self.skipTest("Zen groups no agent tabs (#742)")

    def strip(self):
        return self.parent(STRIP)

    def as_owner(self, owner):
        return patch.object(self.bridge, "auth", return_value={**self.auth(), OWNER_HEADER: owner})

    def agent_tab(self, name, owner=OWNER_ID):
        """The agent of owner opens prefix-name; closed after the test. Answers its URL."""
        url = f"{self.prefix}-{name}"
        with self.as_owner(owner):
            tab_id = self.assert_ok(self.call("/api/new-tab", {"url": url, "wait": True, "timeout": 15000}))["tabId"]
        self.addCleanup(self.close_agent_tab, tab_id, owner)
        return url

    def close_agent_tab(self, tab_id, owner):
        with self.as_owner(owner):
            self.call("/api/close-tab", {"tabId": tab_id})

    def tab_id(self, url):
        return next(t["id"] for t in self.call("/api/tabs")["tabs"] if t["url"] == url)

    def user_tab(self, name):
        url = f"{self.prefix}-{name}"
        self.assertTrue(self.parent(USER_OPENS, url, url))
        return url

    def group_of(self, url, strip=None):
        """The group of the tab at url ({id, label, color, collapsed, urls}), or None."""
        strip = strip or self.strip()
        tab = next((tab for win in strip["windows"] for tab in win["tabs"] if tab["url"] == url), None)
        if tab is None:
            raise AssertionError(f"no tab at {url}: {strip}")
        return self.group_of_tab(tab, strip)

    def group_of_tab(self, tab, strip):
        return next((g for win in strip["windows"] for g in win["groups"] if g["id"] == tab["group"]), None)

    def wait_for_group(self, url, label="Kitsune"):
        deadline = time.monotonic() + 10
        while True:
            group = self.group_of(url)
            if group and group["label"] == label or time.monotonic() > deadline:
                self.assertIsNotNone(group, self.strip())
                self.assertEqual(group["label"], label, self.strip())
                return group
            time.sleep(0.1)

    def view(self, strip):
        """What the user sees: the focused window and each window's selected tab."""
        return strip["focused"], strip["mostRecent"], [win["selected"] for win in strip["windows"]]

    def set_grouping(self, on):
        state = self.parent(OPTIONS, extension=harness.EXTENSION_ID, click=False)
        if state["before"]["checked"] != on:
            state = self.parent(OPTIONS, extension=harness.EXTENSION_ID, click=True)
        self.assertEqual(state["after"]["checked"], on, state)


class RealBrowserTabGroupTests(_TabGroupChecks, harness.RealBrowserTestCase):
    # A synthetic click on a target=_blank link opens its tab only with popups allowed.
    PROFILE_PREFS = harness.POPUPS_ALLOWED

    def test_agent_tabs_join_one_collapsed_group_without_changing_the_view(self):
        self.skip_on_zen()
        before = self.view(self.strip())
        first = self.agent_tab("first")
        group = self.wait_for_group(first)
        self.assertEqual((group["color"], group["collapsed"]), ("orange", True), group)
        second = self.agent_tab("second")
        self.wait_for_group(second)
        strip = self.strip()
        group = self.group_of(second, strip)
        self.assertEqual(group["urls"], [first, second])
        # Adding a tab keeps it collapsed.
        self.assertTrue(group["collapsed"], group)
        self.assertEqual(self.view(strip), before)
        self.assertEqual(sum(g["label"].startswith("Kitsune") for g in strip["windows"][0]["groups"]), 1, strip)

    def test_a_tab_the_agents_page_opens_joins_its_group(self):
        self.skip_on_zen()
        url = self.agent_tab("opener")
        group = self.wait_for_group(url)
        before = self.view(self.strip())
        self.assert_ok(self.call("/api/click", {"tabId": self.tab_id(url), "selector": "#new"}))
        opened = url + "-opened"
        deadline = time.monotonic() + 10
        while not any(t["url"] == opened for t in self.call("/api/tabs")["tabs"]) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.wait_for_group(opened)["id"], group["id"])
        self.addCleanup(self.close_agent_tab, self.tab_id(opened), OWNER_ID)
        strip = self.strip()
        self.assertTrue(self.group_of(opened, strip)["collapsed"])
        # Firefox showed the opened tab; Kitsune showed the user's tab again.
        self.assertEqual(self.view(strip), before)

    def test_a_group_the_user_expanded_stays_expanded(self):
        self.skip_on_zen()
        url = self.agent_tab("opener")
        group = self.wait_for_group(url)
        self.parent("""(async () => {
          const win = Services.wm.getMostRecentWindow('navigator:browser');
          win.gBrowser.tabGroups.find(g => g.id === %s).collapsed = false;
          return true;
        })()""", group["id"])
        # Longer than the slack Kitsune allows before a tab's creation (AGENT_GROUP_EXPAND_SLACK_MS).
        time.sleep(0.5)
        self.assert_ok(self.call("/api/click", {"tabId": self.tab_id(url), "selector": "#new"}))
        opened = url + "-opened"
        deadline = time.monotonic() + 10
        while not any(t["url"] == opened for t in self.call("/api/tabs")["tabs"]) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.addCleanup(self.close_agent_tab, self.tab_id(opened), OWNER_ID)
        self.assertEqual(self.wait_for_group(opened)["id"], group["id"])
        time.sleep(1)
        self.assertFalse(self.group_of(opened)["collapsed"], self.strip())

    def test_two_clients_get_two_groups(self):
        self.skip_on_zen()
        mine = self.agent_tab("mine")
        theirs = self.agent_tab("theirs", OTHER_OWNER_ID)
        self.wait_for_group(mine)
        group = self.wait_for_group(theirs, f"Kitsune · {OTHER_OWNER_ID}")
        self.assertEqual((group["color"], group["collapsed"], group["urls"]), ("blue", True, [theirs]), group)
        self.assertEqual(self.group_of(mine)["urls"], [mine])

    def test_the_users_groups_and_tabs_stay_as_they_are(self):
        self.skip_on_zen()
        users = [self.user_tab("user-a"), self.user_tab("user-b")]
        group_id = self.parent(USER_GROUPS, users, "Work", None, True)
        work = self.group_of(users[0])
        before = self.strip()
        agent = self.agent_tab("agent")
        self.wait_for_group(agent)
        strip = self.strip()
        self.assertEqual(self.group_of(users[0], strip), work)
        self.assertEqual(work["id"], group_id)
        self.assertEqual([t for t in strip["windows"][0]["tabs"] if t["url"] != agent],
                         before["windows"][0]["tabs"])
        self.assertEqual(self.view(strip), self.view(before))

    def test_a_copy_of_a_tab_in_the_users_group_goes_to_the_agents_group(self):
        self.skip_on_zen()
        users = [self.user_tab("user-a"), self.user_tab("user-b")]
        self.parent(USER_GROUPS, users, "Work", None, True)
        before = self.strip()
        work = self.group_of(users[0], before)
        copy = self.assert_ok(self.call("/api/duplicate-tab", {"tabId": self.tab_id(users[0])}))["tabId"]
        self.addCleanup(self.close_agent_tab, copy, OWNER_ID)
        deadline = time.monotonic() + 10
        while True:
            strip = self.strip()
            copies = [t for t in strip["windows"][0]["tabs"] if t["url"] == users[0]]
            if len(copies) == 2 and all(t["group"] for t in copies) or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        # Firefox opens the copy in its source's group and expands that group (#742), even with an index.
        self.assertEqual(self.group_of(users[0], strip), {**work, "collapsed": False}, strip)
        self.assertEqual([self.group_of_tab(t, strip)["label"] for t in copies], ["Work", "Kitsune"], strip)
        self.assertEqual(self.view(strip), self.view(before))

    def test_a_dragged_out_tab_keeps_its_owner_and_stays_out(self):
        self.skip_on_zen()
        first = self.agent_tab("first")
        self.wait_for_group(first)
        users = [self.user_tab("user")]
        self.parent(USER_GROUPS, users, "Work", None, False)
        # The user drags the agent tab into the user's group.
        self.parent("""(async () => {
          const win = Services.wm.getMostRecentWindow('navigator:browser');
          const tab = win.gBrowser.tabs.find(t => t.linkedBrowser.currentURI.spec === %s);
          const user = win.gBrowser.tabs.find(t => t.linkedBrowser.currentURI.spec === %s);
          win.gBrowser.moveTabToExistingGroup(tab, user.group);
          return true;
        })()""", first, users[0])
        self.assertEqual(self.group_of(first)["label"], "Work")
        second = self.agent_tab("second")
        self.wait_for_group(second)
        self.assertEqual(self.group_of(first)["label"], "Work")
        self.assertIs(next(t for t in self.call("/api/tabs")["tabs"] if t["url"] == first)["owned"], True)

    def test_each_window_has_its_own_group(self):
        self.skip_on_zen()
        first = self.agent_tab("window-one")
        group = self.wait_for_group(first)
        index = self.parent(OPEN_WINDOW)
        self.addCleanup(self.parent, CLOSE_WINDOW, index)
        before = self.view(self.strip())
        second = self.agent_tab("window-two")
        strip = self.strip()
        windows = [i for i, win in enumerate(strip["windows"]) if any(t["url"] == second for t in win["tabs"])]
        self.assertEqual(windows, [index], strip)
        other = self.wait_for_group(second)
        self.assertNotEqual(other["id"], group["id"])
        self.assertTrue(other["collapsed"], other)
        self.assertEqual(self.view(self.strip()), before)

    def test_a_reloaded_extension_finds_its_group_again(self):
        self.skip_on_zen()
        first = self.agent_tab("before-reload")
        group = self.wait_for_group(first)
        generation = self.bridge.status()["extension_generation"]
        self.assert_ok(self.call("/api/reload-extension", {}))
        self.wait_for_extension(after_generation=generation)
        second = self.agent_tab("after-reload")
        self.assertEqual(self.wait_for_group(second)["id"], group["id"])
        self.assertEqual(self.group_of(second)["urls"], [first, second])

    def test_turned_off_new_tabs_are_not_grouped(self):
        self.skip_on_zen()
        first = self.agent_tab("grouped")
        self.wait_for_group(first)
        self.set_grouping(False)
        self.addCleanup(self.set_grouping, True)
        later = self.agent_tab("ungrouped")
        time.sleep(1)
        strip = self.strip()
        self.assertIsNone(self.group_of(later, strip))
        # The group that exists stays.
        self.assertEqual(self.group_of(first, strip)["urls"], [first])
        self.assertEqual(strip["windows"][0]["tabs"][-1]["url"], later)

    def test_options_page_offers_the_setting(self):
        state = self.parent(OPTIONS, extension=harness.EXTENSION_ID, click=False)["before"]
        if self.zen:
            self.assertEqual((state["checked"], state["disabled"]), (False, True), state)
            self.assertIn("Zen", state["hint"])
        else:
            self.assertEqual(state, {"checked": True, "disabled": False, "hint": None})

    def test_on_zen_agent_tabs_open_as_before(self):
        if not self.zen:
            self.skipTest("Zen only")
        before = self.strip()
        url = self.agent_tab("zen")
        self.assert_ok(self.call("/api/click", {"tabId": self.tab_id(url), "selector": "#new"}))
        opened = url + "-opened"
        deadline = time.monotonic() + 10
        while not any(t["url"] == opened for t in self.call("/api/tabs")["tabs"]) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.addCleanup(self.close_agent_tab, self.tab_id(opened), OWNER_ID)
        time.sleep(1)
        strip = self.strip()
        self.assertIsNone(self.group_of(url, strip))
        self.assertIsNone(self.group_of(opened, strip))
        self.assertEqual([g["id"] for win in strip["windows"] for g in win["groups"]],
                         [g["id"] for win in before["windows"] for g in win["groups"]])
        self.assertEqual(self.view(strip), self.view(before))


class RealBrowserInsertAfterCurrentTests(_TabGroupChecks, harness.RealBrowserTestCase):
    """browser.tabs.insertAfterCurrent=true: Firefox puts a tab created without an index into the
    selected tab's group and expands it. The user's selected tab is in a collapsed group."""
    PROFILE_PREFS = {"browser.tabs.insertAfterCurrent": True}

    def users_collapsed_group(self):
        users = [self.user_tab("user-a"), self.user_tab("user-b")]
        self.parent(USER_GROUPS, users, "Work", users[0], True)
        before = self.strip()
        work = self.group_of(users[0], before)
        self.assertTrue(work["collapsed"], before)
        self.assertEqual(before["windows"][0]["selected"], users[0])
        return users, work, before

    def assert_users_group_unchanged(self, users, work, before, agent):
        strip = self.strip()
        self.assertEqual(self.group_of(users[0], strip), work)
        self.assertNotIn(agent, work["urls"])
        self.assertEqual(self.view(strip), self.view(before))
        self.assertEqual(strip["windows"][0]["tabs"][-1]["url"], agent, strip)
        return strip

    def test_an_agent_tab_stays_out_of_the_users_selected_group(self):
        self.skip_on_zen()
        users, work, before = self.users_collapsed_group()
        agent = self.agent_tab("agent")
        self.wait_for_group(agent)
        self.assert_users_group_unchanged(users, work, before, agent)

    def test_with_grouping_off_too(self):
        self.skip_on_zen()
        self.set_grouping(False)
        self.addCleanup(self.set_grouping, True)
        users, work, before = self.users_collapsed_group()
        agent = self.agent_tab("agent")
        time.sleep(1)
        strip = self.assert_users_group_unchanged(users, work, before, agent)
        self.assertIsNone(self.group_of(agent, strip))

    def test_on_zen_an_agent_tab_opens_as_before(self):
        if not self.zen:
            self.skipTest("Zen only")
        before = self.strip()
        agent = self.agent_tab("agent")
        time.sleep(1)
        strip = self.strip()
        self.assertIsNone(self.group_of(agent, strip))
        self.assertEqual(self.view(strip), self.view(before))
