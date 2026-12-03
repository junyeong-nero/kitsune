// Run with: node tests/new_tab_window.cjs (no browser or npm dependencies).
// #705: createTab opens its tab in the normal window the user focused last. Left to itself, Zen 1.25b
// puts it in its first window, apart from the window the user looks at.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const event = () => ({ addListener() {}, removeListener() {} });

// lastFocused: what windows.getLastFocused resolves to; an Error rejects with it.
function harness(lastFocused) {
  const creates = [];
  const browser = {
    tabs: {
      onCreated: event(), onUpdated: event(), onRemoved: event(), onActivated: event(),
      create: async props => {
        creates.push(JSON.parse(JSON.stringify(props)));
        return { id: 9, windowId: props.windowId ?? 1, url: 'about:blank', status: 'loading', active: false };
      },
    },
    windows: {
      getLastFocused: async () => {
        if (lastFocused instanceof Error) throw lastFocused;
        return lastFocused;
      },
    },
    storage: { local: { get: async () => ({}), set: async () => {} } },
    runtime: { onMessage: event(), onStartup: event(), onInstalled: event() },
  };
  const context = vm.createContext({
    browser, URL, console: { log() {}, error() {} },
    WebSocket: class { close() {} },
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  });
  vm.runInContext(fs.readFileSync('extension/background/background.js', 'utf8'), context);
  const newTab = async command => JSON.parse(JSON.stringify(
    await context.handleCommand({ includeSnapshot: false, action: 'newTab', ...command })));
  return { creates, newTab };
}

async function opensInTheLastFocusedNormalWindow() {
  const h = harness({ id: 29, type: 'normal', focused: true });
  assert.deepEqual(await h.newTab({ url: 'https://example.com/a' }), { ok: true, tabId: 9 });
  assert.deepEqual(h.creates, [{ url: 'https://example.com/a', active: false, windowId: 29 }]);
}

async function opensThereWhileTheUserIsInAnotherApp() {
  const h = harness({ id: 13, type: 'normal', focused: false });
  await h.newTab({ url: 'https://example.com/a' });
  assert.equal(h.creates[0].windowId, 13);
}

async function leavesThePopupOrMissingWindowCaseToTheBrowser() {
  for (const lastFocused of [{ id: 5, type: 'popup', focused: true }, new Error('No browser windows are open')]) {
    const h = harness(lastFocused);
    assert.deepEqual(await h.newTab({ url: 'https://example.com/a' }), { ok: true, tabId: 9 });
    assert.deepEqual(h.creates, [{ url: 'https://example.com/a', active: false }]);
  }
}

(async () => {
  await opensInTheLastFocusedNormalWindow();
  await opensThereWhileTheUserIsInAnotherApp();
  await leavesThePopupOrMissingWindowCaseToTheBrowser();
  console.log('new_tab_window: ok');
})().catch(error => {
  console.error(error);
  process.exit(1);
});
