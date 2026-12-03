// Run with: node tests/new_tab_window.cjs (no browser or npm dependencies).
// #705: createTab opens its tab in the normal window the user focused last. Left to itself, Zen 1.25b
// puts it in its first window, apart from the window the user looks at.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const WINDOW_ID_NONE = -1;
const listeners = () => {
  const added = [];
  return { added, addListener(fn) { added.push(fn); }, removeListener() {} };
};
const flush = () => new Promise(resolve => setImmediate(resolve));

// windows: { id: { type, incognito } }; state.lastFocused: what windows.getLastFocused resolves to
// (an Error rejects with it); state.closedWindowIds: windows tabs.create rejects as closed.
function harness(windows, lastFocused) {
  const state = { lastFocused, closedWindowIds: new Set() };
  const creates = [];
  const onFocusChanged = listeners();
  const onWindowRemoved = listeners();
  const describe = id => ({ id, type: 'normal', incognito: false, focused: false, ...windows[id] });
  const browser = {
    tabs: {
      onCreated: listeners(), onUpdated: listeners(), onRemoved: listeners(), onActivated: listeners(),
      create: async props => {
        creates.push(JSON.parse(JSON.stringify(props)));
        if (state.closedWindowIds.has(props.windowId)) throw new Error(`Invalid window ID: ${props.windowId}`);
        return { id: 9, windowId: props.windowId ?? 1, url: 'about:blank', status: 'loading', active: false };
      },
    },
    windows: {
      WINDOW_ID_NONE,
      onFocusChanged, onRemoved: onWindowRemoved,
      getLastFocused: async () => {
        if (state.lastFocused instanceof Error) throw state.lastFocused;
        return state.lastFocused;
      },
      get: async id => {
        if (!windows[id]) throw new Error(`Invalid window ID: ${id}`);
        return describe(id);
      },
      getAll: async () => Object.keys(windows).map(id => describe(Number(id))),
      create: async () => {
        windows[40] = { type: 'normal' };
        return { id: 40, tabs: [{ id: 41, windowId: 40, url: 'about:blank', discarded: false }] };
      },
      update: async () => ({}),
    },
    permissions: { contains: async () => true },
    storage: { local: { get: async () => ({}), set: async () => {} } },
    runtime: { onMessage: listeners(), onStartup: listeners(), onInstalled: listeners() },
  };
  const context = vm.createContext({
    browser, URL, console: { log() {}, error() {} },
    WebSocket: class { static OPEN = 1; readyState = 0; close() {} },
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  });
  vm.runInContext(fs.readFileSync('extension/background/background.js', 'utf8'), context);
  const newTab = async command => JSON.parse(JSON.stringify(
    await context.handleCommand({ includeSnapshot: false, action: 'newTab', ...command })));
  const focus = windowId => onFocusChanged.added.forEach(fn => fn(windowId));
  const removeWindow = windowId => {
    delete windows[windowId];
    onWindowRemoved.added.forEach(fn => fn(windowId));
  };
  return { state, creates, newTab, focus, removeWindow, createWindow: () => context.createWindow('about:blank') };
}

async function opensInTheLastFocusedNormalWindow() {
  const h = harness({ 29: {} }, { id: 29, type: 'normal', focused: true });
  assert.deepEqual(await h.newTab({ url: 'https://example.com/a' }), { ok: true, tabId: 9 });
  assert.deepEqual(h.creates, [{ url: 'https://example.com/a', active: false, windowId: 29 }]);
}

async function opensThereWhileTheUserIsInAnotherApp() {
  const h = harness({ 13: {} }, { id: 13, type: 'normal', focused: false });
  await h.newTab({ url: 'https://example.com/a' });
  assert.equal(h.creates[0].windowId, 13);
}

async function leavesThePopupOrMissingWindowCaseToTheBrowser() {
  for (const lastFocused of [{ id: 5, type: 'popup', focused: true }, new Error('No browser windows are open')]) {
    const h = harness({ 5: { type: 'popup' } }, lastFocused);
    assert.deepEqual(await h.newTab({ url: 'https://example.com/a' }), { ok: true, tabId: 9 });
    assert.deepEqual(h.creates, [{ url: 'https://example.com/a', active: false }]);
  }
}

// Session and pool temp tabs read the tab's storage; a private window's is not the default cookie store's.
async function leavesALastFocusedPrivateWindowToTheBrowser() {
  const h = harness({ 7: { incognito: true } }, { id: 7, type: 'normal', incognito: true, focused: true });
  assert.deepEqual(await h.newTab({ url: 'https://example.com/a' }), { ok: true, tabId: 9 });
  assert.deepEqual(h.creates, [{ url: 'https://example.com/a', active: false }]);
}

// Zen focuses the window createWindow made while the user is in another app; later tabs go to the
// user's normal window focused before it, not into the agent window closeWindow closes.
async function skipsAnAgentWindowForTheUsersWindowFocusedBeforeIt() {
  const h = harness({ 12: {}, 13: {} }, { id: 13, type: 'normal', focused: false });
  await flush();
  h.focus(12);
  h.focus(13);
  h.focus(WINDOW_ID_NONE);
  assert.equal((await h.createWindow()).windowId, 40);
  h.focus(40);
  h.state.lastFocused = { id: 40, type: 'normal', focused: false };
  await h.newTab({ url: 'https://example.com/a' });
  assert.equal(h.creates[0].windowId, 13);

  // A closed user window is skipped for the one focused before it.
  h.removeWindow(13);
  await h.newTab({ url: 'https://example.com/b' });
  assert.equal(h.creates[1].windowId, 12);

  // Without a user window focused before it, the browser picks.
  h.removeWindow(12);
  await h.newTab({ url: 'https://example.com/c' });
  assert.deepEqual(h.creates[2], { url: 'https://example.com/c', active: false });
}

async function retriesWithoutTheWindowWhenItClosedBeforeTabsCreate() {
  const h = harness({ 29: {} }, { id: 29, type: 'normal', focused: true });
  h.state.closedWindowIds.add(29);
  assert.deepEqual(await h.newTab({ url: 'https://example.com/a' }), { ok: true, tabId: 9 });
  assert.deepEqual(h.creates, [
    { url: 'https://example.com/a', active: false, windowId: 29 },
    { url: 'https://example.com/a', active: false },
  ]);
}

(async () => {
  await opensInTheLastFocusedNormalWindow();
  await opensThereWhileTheUserIsInAnotherApp();
  await leavesThePopupOrMissingWindowCaseToTheBrowser();
  await leavesALastFocusedPrivateWindowToTheBrowser();
  await skipsAnAgentWindowForTheUsersWindowFocusedBeforeIt();
  await retriesWithoutTheWindowWhenItClosedBeforeTabsCreate();
  console.log('new_tab_window: ok');
})().catch(error => {
  console.error(error);
  process.exit(1);
});
