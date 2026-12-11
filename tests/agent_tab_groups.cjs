// Run with: node tests/agent_tab_groups.cjs (no browser or npm dependencies).
// #742: a tab that becomes the agent's joins its owner's collapsed tab group in its window. Group
// changes run one after another, each client gets its own title and color, the user's tabs and
// groups are never touched, a failure turns grouping off for that window, and after a restart the
// owner's group is found again. tabs.group and tabGroups behave as Firefox's do: a tab added to a
// group moves to the group's end, and a group whose last tab leaves is removed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const KEY = 'kitsune.owned';
const flush = () => new Promise(resolve => setImmediate(resolve));
const settle = async () => { for (let i = 0; i < 30; i++) await flush(); };
const copy = value => JSON.parse(JSON.stringify(value));

function event() {
  const listeners = new Set();
  return {
    addListener: fn => listeners.add(fn),
    removeListener: fn => listeners.delete(fn),
    emit: (...args) => [...listeners].forEach(fn => fn(...args)),
  };
}

// The browser outlives each load of background.js. Window 1 is the user's focused window; its
// tab 1 is the one the user sees. order: tab ids in tab strip order, across windows.
function browserState() {
  const state = {
    tabs: new Map(), order: [], groups: new Map(), values: new Map(), storage: {},
    windows: { 1: { type: 'normal' }, 2: { type: 'normal' } },
    focusedWindowId: 1, nextTabId: 100, nextGroupId: 500,
    zen: false, groupFails: false,
    calls: [], // tabs.group, tabGroups.update and every call that could show a tab or focus a window
    logs: [],
  };
  addTab(state, { id: 1, windowId: 1, active: true });
  return state;
}
function addTab(state, tab) {
  state.tabs.set(tab.id, { windowId: 1, active: false, pinned: false, groupId: -1, url: `https://user.example/${tab.id}`,
    title: '', status: 'complete', ...tab });
  state.order.push(tab.id);
}
function addGroup(state, group, tabIds) {
  state.groups.set(group.id, { collapsed: false, ...group });
  for (const id of tabIds) state.tabs.get(id).groupId = group.id;
}
const windowTabs = (state, windowId) => state.order.map(id => state.tabs.get(id)).filter(t => t.windowId === windowId);
const withIndex = (state, tab) => ({ ...tab, index: windowTabs(state, tab.windowId).indexOf(tab) });
// The tab ids of windowId in strip order, with their group's title.
const strip = (state, windowId = 1) => windowTabs(state, windowId).map(tab =>
  tab.groupId === -1 ? tab.id : `${tab.id}:${state.groups.get(tab.groupId).title}`);

function load(state, { tabGroups = true, browserInfo = true } = {}) {
  const tabs = state.tabs;
  const onCreated = event(), onRemovedGroup = event(), onUpdatedGroup = event();
  const place = (tab, index) => {
    state.order.splice(state.order.indexOf(tab.id), 1);
    const inWindow = windowTabs(state, tab.windowId);
    const before = inWindow[Math.min(index, inWindow.length)];
    state.order.splice(before ? state.order.indexOf(before.id) : state.order.length, 0, tab.id);
  };
  const dropEmptyGroup = groupId => {
    if (groupId === -1 || [...tabs.values()].some(t => t.groupId === groupId)) return;
    const group = state.groups.get(groupId);
    state.groups.delete(groupId);
    onRemovedGroup.emit({ ...group });
  };
  const browser = {
    tabs: {
      onCreated, onUpdated: event(), onRemoved: event(), onActivated: event(),
      get: async id => {
        if (!tabs.has(id)) throw new Error(`Invalid tab ID: ${id}`);
        return withIndex(state, tabs.get(id));
      },
      query: async (filter = {}) => [...state.order].map(id => tabs.get(id))
        .filter(tab => Object.entries(filter).every(([key, value]) => tab[key] === value))
        .map(tab => withIndex(state, tab)),
      create: async ({ url, windowId = state.focusedWindowId, index, active }) => {
        state.calls.push(['tabs.create', { windowId, index }]);
        if (active !== false) throw new Error('agent tabs open in the background');
        const tab = { id: state.nextTabId++, windowId, active: false, pinned: false, groupId: -1,
          url: url || 'about:blank', title: '', status: 'loading' };
        tabs.set(tab.id, tab);
        state.order.push(tab.id);
        if (index != null) place(tab, index);
        onCreated.emit(withIndex(state, tab));
        return withIndex(state, tab);
      },
      duplicate: async (id, { index, active } = {}) => {
        assert.equal(active, false);
        assert.equal(index, undefined);
        const source = tabs.get(id);
        const tab = { ...source, id: state.nextTabId++, active: false };
        tabs.set(tab.id, tab);
        state.order.splice(state.order.indexOf(id) + 1, 0, tab.id);
        onCreated.emit(withIndex(state, tab));
        return withIndex(state, tab);
      },
      update: async (id, props) => { state.calls.push(['tabs.update', id, props]); return withIndex(state, tabs.get(id)); },
      sendMessage: async () => null,
      remove: async id => {
        const tab = tabs.get(id);
        tabs.delete(id);
        state.order.splice(state.order.indexOf(id), 1);
        dropEmptyGroup(tab.groupId);
      },
    },
    windows: {
      WINDOW_ID_NONE: -1,
      onFocusChanged: event(), onRemoved: event(), onCreated: event(),
      getLastFocused: async () => ({ id: state.focusedWindowId, type: 'normal', focused: true, incognito: false }),
      get: async id => {
        if (!state.windows[id]) throw new Error(`Invalid window ID: ${id}`);
        return { id, focused: id === state.focusedWindowId, incognito: false, ...state.windows[id] };
      },
      getAll: async () => Object.keys(state.windows).map(id => ({ id: Number(id), ...state.windows[id] })),
      create: async ({ url }) => {
        state.calls.push(['windows.create']);
        state.windows[3] = { type: 'normal' };
        const tab = { id: state.nextTabId++, windowId: 3, active: true, pinned: false, groupId: -1,
          url: url?.[0] || 'about:blank', title: '', discarded: false };
        tabs.set(tab.id, tab);
        state.order.push(tab.id);
        return { id: 3, tabs: [withIndex(state, tab)] };
      },
      update: async (id, props) => { state.calls.push(['windows.update', id, props]); return {}; },
    },
    storage: { local: {
      get: async key => (key in state.storage ? { [key]: state.storage[key] } : {}),
      set: async values => { Object.assign(state.storage, values); },
    } },
    runtime: {
      id: 'kitsune@test', onMessage: event(), onStartup: event(), onInstalled: event(),
      getBrowserInfo: async () => ({ name: 'Firefox', version: '162.0', ...(state.zen ? { zen: { version: '1.25b' } } : {}) }),
    },
    permissions: { contains: async () => true, onAdded: event(), onRemoved: event() },
    sessions: {
      setTabValue: async (tabId, key, value) => { state.values.set(`${tabId}|${key}`, JSON.stringify(value)); },
      removeTabValue: async (tabId, key) => { state.values.delete(`${tabId}|${key}`); },
      getTabValue: async (tabId, key) => {
        const value = state.values.get(`${tabId}|${key}`);
        return value === undefined ? undefined : JSON.parse(value);
      },
    },
  };
  // The Chrome build has no getBrowserInfo.
  if (!browserInfo) delete browser.runtime.getBrowserInfo;
  if (tabGroups) {
    browser.tabs.group = async ({ tabIds, groupId, createProperties }) => {
      state.calls.push(['tabs.group', copy({ tabIds, groupId, createProperties })]);
      if (state.groupFails) throw new Error('tab groups are not available');
      if (!tabs.has(tabIds[0])) throw new Error(`Invalid tab ID: ${tabIds[0]}`);
      const first = tabs.get(tabIds[0]);
      if (groupId == null) {
        groupId = state.nextGroupId++;
        state.groups.set(groupId, { id: groupId, windowId: createProperties?.windowId ?? state.focusedWindowId,
          title: '', color: 'grey', collapsed: false });
        const old = first.groupId;
        first.groupId = groupId;
        dropEmptyGroup(old);
        return groupId;
      }
      const group = state.groups.get(groupId);
      if (!group) throw new Error(`No group with id: ${groupId}`);
      for (const id of tabIds) {
        const tab = tabs.get(id);
        const old = tab.groupId;
        tab.groupId = groupId;
        const members = windowTabs(state, group.windowId).filter(t => t.groupId === groupId && t !== tab);
        place(tab, windowTabs(state, group.windowId).indexOf(members.at(-1)) + 1);
        dropEmptyGroup(old);
      }
      return groupId;
    };
    browser.tabGroups = {
      onRemoved: onRemovedGroup, onCreated: event(), onUpdated: onUpdatedGroup, onMoved: event(),
      get: async id => {
        if (!state.groups.has(id)) throw new Error(`No group with id: ${id}`);
        return { ...state.groups.get(id) };
      },
      query: async ({ windowId } = {}) => [...state.groups.values()]
        .filter(group => windowId == null || group.windowId === windowId).map(group => ({ ...group })),
      update: async (id, props) => {
        state.calls.push(['tabGroups.update', id, copy(props)]);
        if (state.groupFails) throw new Error('tab groups are not available');
        Object.assign(state.groups.get(id), props);
        onUpdatedGroup.emit({ ...state.groups.get(id) });
        return { ...state.groups.get(id) };
      },
    };
  }
  const context = vm.createContext({
    browser, URL, crypto: require('node:crypto').webcrypto,
    console: { log: (...args) => state.logs.push(args.join(' ')), error() {} },
    WebSocket: class { static OPEN = 1; readyState = 0; close() {} },
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  });
  vm.runInContext(fs.readFileSync('extension/background/background.js', 'utf8'), context);
  const command = async (action, params = {}) => copy(await context.handleCommand({ includeSnapshot: false, action, ...params }));
  const newTab = async (ownerId, url = 'https://agent.example/') => {
    const result = await command('newTab', { url, ownerId });
    assert.equal(result.ok, true, JSON.stringify(result));
    await settle();
    return result.tabId;
  };
  // A page of tab openerTabId opens a tab (target=_blank), as Firefox does: next to its opener, in
  // its opener's group, which it expands.
  const pageOpens = async (openerTabId, { active = false } = {}) => {
    const opener = tabs.get(openerTabId);
    const tab = { id: state.nextTabId++, windowId: opener.windowId, active, pinned: false,
      groupId: opener.groupId, url: 'https://agent.example/opened', title: '', openerTabId };
    const group = state.groups.get(opener.groupId);
    if (group?.collapsed) {
      group.collapsed = false;
      onUpdatedGroup.emit({ ...group });
    }
    tabs.set(tab.id, tab);
    state.order.splice(state.order.indexOf(openerTabId) + 1, 0, tab.id);
    onCreated.emit(withIndex(state, tab));
    await settle();
    return tab.id;
  };
  return { context, command, newTab, pageOpens, browser,
    evaluate: code => vm.runInContext(code, context),
    userInput: (tabId, at) => browser.runtime.onMessage.emit({ action: 'trustedTabInput', at },
      { id: browser.runtime.id, tab: { id: tabId } }) };
}
const groupOf = (state, tabId) => state.groups.get(state.tabs.get(tabId).groupId);
const shows = (state, calls = state.calls) => calls.filter(([name, , props]) =>
  name === 'windows.update' || (name === 'tabs.update' && props?.active));

async function theFirstAgentTabMakesACollapsedKitsuneGroupAtTheEndOfTheWindow() {
  const state = browserState();
  addTab(state, { id: 2 });
  addTab(state, { id: 3 });
  addGroup(state, { id: 7, windowId: 1, title: 'Work', color: 'blue', collapsed: true }, [3]);
  const h = load(state);
  const tabId = await h.newTab('owner-a');
  assert.deepEqual(state.calls[0], ['tabs.create', { windowId: 1, index: 3 }]);
  assert.deepEqual(strip(state), [1, 2, '3:Work', `${tabId}:Kitsune`]);
  const group = groupOf(state, tabId);
  assert.deepEqual([group.title, group.color, group.collapsed, group.windowId], ['Kitsune', 'orange', true, 1]);
  assert.deepEqual(state.calls.find(([name]) => name === 'tabs.group'),
    ['tabs.group', { tabIds: [tabId], createProperties: { windowId: 1 } }]);
  // The user's group and view stay as they were.
  assert.deepEqual(state.groups.get(7), { id: 7, windowId: 1, title: 'Work', color: 'blue', collapsed: true });
  assert.equal(state.tabs.get(1).active, true);
  assert.deepEqual(shows(state), []);

  // The next tab goes right after the group and joins it; the group stays collapsed.
  addTab(state, { id: 4 });
  const second = await h.newTab('owner-a');
  assert.deepEqual(state.calls.filter(([name]) => name === 'tabs.create')[1], ['tabs.create', { windowId: 1, index: 4 }]);
  assert.deepEqual(strip(state), [1, 2, '3:Work', `${tabId}:Kitsune`, `${second}:Kitsune`, 4]);
  assert.equal(groupOf(state, second).collapsed, true);
  assert.equal(state.calls.filter(([name]) => name === 'tabGroups.update').length, 1, 'one update, at creation');
}

async function twoFirstTabsMakeOneGroup() {
  const state = browserState();
  const h = load(state);
  const [a, b] = await Promise.all([h.command('newTab', { url: 'https://agent.example/a', ownerId: 'owner-a' }),
    h.command('newTab', { url: 'https://agent.example/b', ownerId: 'owner-a' })]);
  await settle();
  assert.equal(state.groups.size, 1);
  assert.equal(groupOf(state, a.tabId), groupOf(state, b.tabId));
  assert.equal(state.calls.filter(([name, props]) => name === 'tabs.group' && props.createProperties).length, 1);
}

async function eachClientGetsItsOwnGroupTitleAndColor() {
  const state = browserState();
  addTab(state, { id: 2 });
  // The user's orange and blue groups do not count: only Kitsune's groups do.
  addGroup(state, { id: 7, windowId: 1, title: 'Kitsune', color: 'orange' }, [2]);
  addTab(state, { id: 3 });
  addGroup(state, { id: 8, windowId: 1, title: 'Shopping', color: 'blue' }, [3]);
  const h = load(state);
  const a = await h.newTab('owner-a');
  const b = await h.newTab('claude-code-48213-with-a-very-long-name');
  const c = await h.newTab(null);
  const style = tabId => [groupOf(state, tabId).title, groupOf(state, tabId).color];
  assert.deepEqual(style(a), ['Kitsune', 'orange']);
  assert.deepEqual(style(b), ['Kitsune · claude-code-48213-with-a', 'blue']);
  assert.deepEqual(style(c), ['Kitsune · agent', 'purple']);
  // In another window the first client is again plain Kitsune.
  state.focusedWindowId = 2;
  const other = await h.newTab('claude-code-48213-with-a-very-long-name');
  assert.deepEqual(style(other), ['Kitsune', 'orange']);
  assert.equal(state.tabs.get(other).windowId, 2);
  assert.deepEqual(state.groups.get(7).title, 'Kitsune');
  assert.deepEqual(state.calls.filter(([name, id]) => name === 'tabGroups.update' && [7, 8].includes(id)), []);
}

async function tabsAnAgentTabOpensJoinItsGroupButTheUsersDoNot() {
  const state = browserState();
  const h = load(state);
  const agent = await h.newTab('owner-a');
  const opened = await h.pageOpens(agent);
  assert.equal(groupOf(state, opened)?.title, 'Kitsune');
  assert.equal(state.tabs.get(opened).groupId, state.tabs.get(agent).groupId);
  // Firefox expanded the group as it put the tab there: it is collapsed again.
  assert.equal(groupOf(state, opened).collapsed, true);
  // A group the user expanded before the tab opened stays expanded, also when the browser reports
  // it again (a rename, say) as the tab opens.
  groupOf(state, agent).collapsed = false;
  h.browser.tabGroups.onUpdated.emit({ ...groupOf(state, agent) });
  await new Promise(resolve => setTimeout(resolve, 300));
  h.browser.tabGroups.onUpdated.emit({ ...groupOf(state, agent) });
  await h.pageOpens(agent);
  assert.equal(groupOf(state, agent).collapsed, false);
  groupOf(state, agent).collapsed = true;
  h.browser.tabGroups.onUpdated.emit({ ...groupOf(state, agent) });

  // An opened tab the user is shown, which Kitsune does not show the user's tab again for.
  h.evaluate('agentTouches.clear()');
  const shown = await h.pageOpens(agent, { active: true });
  assert.equal(state.tabs.get(shown).groupId, state.tabs.get(agent).groupId);
  assert.equal(groupOf(state, agent).collapsed, false);
  groupOf(state, agent).collapsed = true;
  h.browser.tabGroups.onUpdated.emit({ ...groupOf(state, agent) });

  // The user dragged the agent tab into the user's group: it stays there, and keeps its owner. A
  // tab its page opens lands in the user's group too, and moves to the agent's.
  addTab(state, { id: 2 });
  addGroup(state, { id: 7, windowId: 1, title: 'Work', color: 'blue' }, [2]);
  state.tabs.get(agent).groupId = 7;
  const child = await h.pageOpens(agent);
  assert.equal(groupOf(state, child).title, 'Kitsune');
  assert.equal(state.tabs.get(agent).groupId, 7);
  assert.deepEqual((await h.command('getTabs', { ownerId: 'owner-a' })).tabs.find(t => t.id === agent)?.owned, true);
  assert.deepEqual(state.calls.filter(([name, id]) => name === 'tabGroups.update' && id === 7), []);

  // A tab the user opens from the user's own tab stays where the browser put it.
  const users = await h.pageOpens(2);
  assert.equal(state.tabs.get(users).groupId, 7);
  assert.ok(!state.calls.some(([name, props]) => name === 'tabs.group' && props.tabIds.includes(users)));
}

async function aTabTheUserOpenedFromAnAgentTabIsNotMoved() {
  const state = browserState();
  const h = load(state);
  const agent = await h.newTab('owner-a');
  const groupCalls = () => state.calls.filter(([name]) => name === 'tabs.group').length;
  const before = groupCalls();
  // The user's click in the agent tab arrives before the browser reports its tab.
  h.userInput(agent, Date.now());
  await settle();
  const tab = { id: state.nextTabId++, windowId: 1, active: false, pinned: false, groupId: -1,
    url: 'https://user.example/clicked', openerTabId: agent };
  state.tabs.set(tab.id, tab);
  state.order.push(tab.id);
  h.browser.tabs.onCreated.emit(withIndex(state, tab));
  await settle();
  assert.equal(groupCalls(), before);
  assert.equal(state.tabs.get(tab.id).groupId, -1);

  // The other order: the browser reports the tab before the click's message.
  const clickedAt = Date.now();
  await new Promise(resolve => setTimeout(resolve, 5));
  const later = { ...tab, id: state.nextTabId++ };
  state.tabs.set(later.id, later);
  state.order.push(later.id);
  h.browser.tabs.onCreated.emit(withIndex(state, later));
  h.userInput(agent, clickedAt);
  await settle();
  assert.equal(groupCalls(), before);
  assert.equal(state.tabs.get(later.id).groupId, -1);
}

// The user's click in an agent tab of a collapsed group opens a tab there, which Firefox shows and
// expands the group for. The click's message comes after the browser reports the tab, while the
// tab waits for its turn to be grouped: the group stays expanded.
async function theUsersTabInTheAgentsGroupKeepsItExpanded() {
  for (const [api, method] of [['tabGroups', 'get'], ['tabs', 'query']]) {
    const state = browserState();
    const h = load(state);
    const agent = await h.newTab('owner-a');
    const groupId = state.tabs.get(agent).groupId;
    const updates = () => state.calls.filter(([name, id]) => name === 'tabGroups.update' && id === groupId).length;
    const before = updates();
    const clickedAt = Date.now();
    await new Promise(resolve => setTimeout(resolve, 5));
    const original = h.browser[api][method];
    h.browser[api][method] = async (...args) => {
      h.browser[api][method] = original;
      h.userInput(agent, clickedAt);
      return original(...args);
    };
    const opened = await h.pageOpens(agent, { active: true });
    assert.equal(h.browser[api][method], original, `${api}.${method} was called`);
    assert.equal(state.tabs.get(opened).groupId, groupId);
    assert.equal(state.groups.get(groupId).collapsed, false);
    assert.equal(updates(), before);
    assert.equal((await h.command('getTabs', { ownerId: 'owner-a' })).tabs.find(t => t.id === opened)?.owned, false);
  }
}

// The user moves the agent's group to another window, or the tab while Kitsune groups it.
async function aMovedGroupOrTabIsFollowed() {
  const state = browserState();
  const h = load(state);
  const first = await h.newTab('owner-a');
  const groupId = state.tabs.get(first).groupId;
  state.groups.get(groupId).windowId = 2;
  state.tabs.get(first).windowId = 2;
  h.browser.tabGroups.onMoved.emit({ ...state.groups.get(groupId) });
  state.focusedWindowId = 2;
  const second = await h.newTab('owner-a');
  assert.equal(state.tabs.get(second).groupId, groupId);
  assert.equal(state.groups.size, 1);

  state.focusedWindowId = 1;
  const query = h.browser.tabGroups.query;
  h.browser.tabGroups.query = async (...args) => {
    h.browser.tabGroups.query = query;
    const moved = [...state.tabs.values()].find(tab => tab.url === 'https://agent.example/dragged');
    moved.windowId = 2;
    return query(...args);
  };
  const groupCalls = state.calls.filter(([name]) => name === 'tabs.group').length;
  const dragged = await h.newTab('owner-a', 'https://agent.example/dragged');
  assert.equal(h.browser.tabGroups.query, query);
  assert.equal(state.tabs.get(dragged).groupId, -1);
  assert.equal(state.calls.filter(([name]) => name === 'tabs.group').length, groupCalls);
}

async function aHandedOverTabAndPinnedOrAgentWindowTabsAreNotGrouped() {
  const state = browserState();
  const h = load(state);
  // A tab the user handed over is in agentTabs, but stays the user's tab where it is.
  h.evaluate("handoffs.set(1, { sessionId: 's' }); agentTabs.add(1)");
  await h.context.groupAgentTab(1);
  // An agent window is the agent's already.
  const { tabIds } = await h.command('createWindow', { url: 'https://agent.example/w', ownerId: 'owner-a' });
  await settle();
  assert.equal(tabIds.length, 1);
  // A pinned agent tab would lose its pin.
  addTab(state, { id: 2, pinned: true });
  h.context.markAgentTab(2, 'owner-a');
  await settle();
  assert.deepEqual(state.calls.filter(([name]) => name.startsWith('tabGroups') || name === 'tabs.group'), []);
}

async function aFailureLeavesThatWindowAsBefore() {
  const state = browserState();
  const h = load(state);
  state.groupFails = true;
  await h.newTab('owner-a');
  await h.newTab('owner-b');
  assert.equal(state.logs.filter(line => line.includes('Not grouping agent tabs in window 1')).length, 1, state.logs);
  const creates = state.calls.filter(([name]) => name === 'tabs.create');
  assert.deepEqual(creates.map(([, props]) => props), [{ windowId: 1, index: 1 }, { windowId: 1, index: undefined }]);
  assert.equal(state.calls.filter(([name]) => name === 'tabs.group').length, 1, 'tried once');
  // Another window still groups, and a tab closed while it was grouped turns nothing off.
  state.groupFails = false;
  state.focusedWindowId = 2;
  // Closed after Kitsune first read it.
  const get = h.browser.tabs.get;
  h.browser.tabs.get = async id => {
    const tab = await get(id);
    if (tab.url === 'https://agent.example/closing') {
      h.browser.tabs.get = get;
      state.tabs.delete(id);
      state.order.splice(state.order.indexOf(id), 1);
    }
    return tab;
  };
  const before = state.calls.length;
  await h.command('newTab', { url: 'https://agent.example/closing', ownerId: 'owner-a' });
  await settle();
  assert.equal(h.browser.tabs.get, get);
  assert.ok(!state.calls.slice(before).some(([name]) => name === 'tabs.group'));
  const tabId = await h.newTab('owner-a');
  assert.equal(groupOf(state, tabId).title, 'Kitsune');
  assert.equal(state.logs.length, 1, state.logs);
}

async function aRestartFindsTheOwnersGroupAgain() {
  const state = browserState();
  // Before the restart: owner-a's group, and a Kitsune-titled group with a user tab in it.
  for (const id of [2, 3, 4]) addTab(state, { id });
  addGroup(state, { id: 7, windowId: 1, title: 'Kitsune', color: 'orange', collapsed: true }, [2, 3]);
  addGroup(state, { id: 8, windowId: 1, title: 'Kitsune · owner-a', color: 'blue' }, [4]);
  state.values.set(`2|${KEY}`, JSON.stringify({ v: 2, owner: 'owner-a' }));
  state.values.set(`3|${KEY}`, JSON.stringify({ v: 2, owner: 'owner-a' }));
  const h = load(state);
  const tabId = await h.newTab('owner-a');
  assert.equal(state.tabs.get(tabId).groupId, 7);
  assert.deepEqual(strip(state), [1, '2:Kitsune', '3:Kitsune', `${tabId}:Kitsune`, '4:Kitsune · owner-a']);
  assert.equal(state.groups.get(7).collapsed, true);
  assert.equal(state.groups.size, 2);
  // Another client gets a group of its own, named as a later client's.
  const other = await h.newTab('owner-b');
  assert.deepEqual([groupOf(state, other).title, groupOf(state, other).color], ['Kitsune · owner-b', 'blue']);
  assert.deepEqual(state.calls.filter(([name, id]) => name === 'tabGroups.update' && [7, 8].includes(id)), []);
}

async function aRemovedGroupIsForgotten() {
  const state = browserState();
  const h = load(state);
  const first = await h.newTab('owner-a');
  const oldGroup = state.tabs.get(first).groupId;
  await h.browser.tabs.remove(first);
  const next = await h.newTab('owner-a');
  assert.notEqual(state.tabs.get(next).groupId, oldGroup);
  assert.equal(groupOf(state, next).title, 'Kitsune');
  assert.deepEqual(state.calls.filter(([name]) => name === 'tabs.create').at(-1), ['tabs.create', { windowId: 1, index: 1 }]);
}

// Firefox opens a copy in its source's group whatever index it is given: the copy moves to the agent's group.
async function aCopyOfATabInTheUsersGroupJoinsTheAgentsGroup() {
  const state = browserState();
  addTab(state, { id: 2 });
  addTab(state, { id: 3 });
  addGroup(state, { id: 7, windowId: 1, title: 'Work', color: 'blue' }, [2, 3]);
  const h = load(state);
  const result = await h.command('duplicateTab', { tabId: 2, ownerId: 'owner-a' });
  await settle();
  assert.equal(result.ok, true, JSON.stringify(result));
  assert.equal(groupOf(state, result.tabId).title, 'Kitsune');
  assert.deepEqual(windowTabs(state, 1).filter(tab => tab.groupId === 7).map(tab => tab.id), [2, 3]);
  assert.deepEqual(state.calls.filter(([name, id]) => name === 'tabGroups.update' && id === 7), []);
}

async function zenOrTheOptionOffLeavesTabsUngrouped() {
  // Zen: placed and grouped as before (no index, no group).
  const zen = browserState();
  zen.zen = true;
  const z = load(zen);
  await z.newTab('owner-a');
  assert.deepEqual(zen.calls, [['tabs.create', { windowId: 1, index: undefined }]]);

  // The option off: no group, but still placed outside the user's groups (#742's insertAfterCurrent case).
  const off = browserState();
  off.storage.groupAgentTabs = false;
  const o = load(off);
  await o.newTab('owner-a');
  assert.deepEqual(off.calls, [['tabs.create', { windowId: 1, index: 1 }]]);

  // The Chrome build: as before.
  const chrome = browserState();
  const c = load(chrome, { browserInfo: false });
  await c.newTab('owner-a');
  assert.deepEqual(chrome.calls, [['tabs.create', { windowId: 1, index: undefined }]]);

  // A browser without tabs.group: as before.
  const old = browserState();
  const n = load(old, { tabGroups: false });
  await n.newTab('owner-a');
  assert.deepEqual(old.calls, [['tabs.create', { windowId: 1, index: undefined }]]);
}

(async () => {
  await theFirstAgentTabMakesACollapsedKitsuneGroupAtTheEndOfTheWindow();
  await twoFirstTabsMakeOneGroup();
  await eachClientGetsItsOwnGroupTitleAndColor();
  await tabsAnAgentTabOpensJoinItsGroupButTheUsersDoNot();
  await aTabTheUserOpenedFromAnAgentTabIsNotMoved();
  await theUsersTabInTheAgentsGroupKeepsItExpanded();
  await aMovedGroupOrTabIsFollowed();
  await aHandedOverTabAndPinnedOrAgentWindowTabsAreNotGrouped();
  await aFailureLeavesThatWindowAsBefore();
  await aRestartFindsTheOwnersGroupAgain();
  await aRemovedGroupIsForgotten();
  await aCopyOfATabInTheUsersGroupJoinsTheAgentsGroup();
  await zenOrTheOptionOffLeavesTabsUngrouped();
  console.log('agent_tab_groups: ok');
})().catch(error => {
  console.error(error);
  process.exit(1);
});
