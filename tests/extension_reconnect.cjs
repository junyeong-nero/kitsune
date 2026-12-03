// Run with: node tests/extension_reconnect.cjs (no browser or npm dependencies).
// Issue #299: on every startup the extension dropped its first bridge connection. connect() ran
// when the script loaded and again from runtime.onStartup / onInstalled, and the replaced socket's
// onclose then closed its replacement and scheduled a reconnect.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function event() {
  const listeners = new Set();
  return { addListener: fn => listeners.add(fn), removeListener: fn => listeners.delete(fn),
    fire: (...args) => [...listeners].map(fn => fn(...args)) };
}

// The extension's background script with a WebSocket that opens and closes when the test says so.
// build: KITSUNE_BUILD as scripts/build_extension.py sets it. session: browser.storage.session's
// contents, which outlive a restart of Chrome's service worker (a second background()).
function background({ tabs = {}, build = 'dev', session = {} } = {}) {
  const sockets = [];
  const logs = [];
  class WebSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSED = 3;
    constructor(url) { Object.assign(this, { url, readyState: WebSocket.CONNECTING, messages: [], closed: false }); sockets.push(this); }
    send(message) { this.messages.push(JSON.parse(message)); }
    close() { Object.assign(this, { closed: true, readyState: WebSocket.CLOSED }); }
    open() { this.readyState = WebSocket.OPEN; return this.onopen(); }
  }
  const browser = {
    tabs: {
      onCreated: event(), onUpdated: event(), onRemoved: event(),
      query: async () => Object.values(tabs).map(tab => ({ ...tab })),
      get: async id => { if (!tabs[id]) throw new Error(`Invalid tab ID: ${id}`); return { ...tabs[id] }; },
      sendMessage: async () => ({ ok: true }),
      executeScript: async () => [],
    },
    windows: { onCreated: event(), onRemoved: event(), getAll: async () => [{ id: 1 }] },
    permissions: { onAdded: event(), onRemoved: event(), contains: async () => true },
    runtime: {
      id: 'kitsune@test',
      onMessage: event(), onStartup: event(), onInstalled: event(),
      getManifest: () => ({ version: '0.2.1' }),
      getURL: path => `moz-extension://kitsune/${path}`,
    },
    webRequest: { onBeforeRequest: event(), onHeadersReceived: event() },
    storage: { session: {
      get: async key => (key in session ? { [key]: session[key] } : {}),
      set: async items => { Object.assign(session, items); },
      remove: async key => { delete session[key]; },
    } },
  };
  const context = vm.createContext({
    browser, URL, WebSocket, Date, crypto, TextEncoder, Blob,
    fetch: async () => { throw new TypeError('NetworkError when attempting to fetch resource.'); },
    setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
    console: { log: (...args) => logs.push(args.join(' ')), error() {} },
  });
  const source = fs.readFileSync('extension/background/background.js', 'utf8');
  const buildLine = "const KITSUNE_BUILD = 'dev';";
  assert.ok(source.includes(buildLine));
  vm.runInContext(source.replace(buildLine, `const KITSUNE_BUILD = '${build}';`), context);
  return {
    browser, context, sockets, session,
    socket: () => sockets[sockets.length - 1],
    reconnects: () => logs.filter(line => line.startsWith('[Kitsune] Reconnecting in')).length,
  };
}

async function testStartupEventsKeepTheLoadTimeConnection() {
  for (const fire of ['onInstalled', 'onStartup']) {
    for (const opened of [false, true]) {
      const h = background();
      const first = h.socket();
      if (opened) await first.open();
      h.browser.runtime[fire].fire({ reason: 'install' });
      assert.equal(h.sockets.length, 1, `${fire} with the connection ${opened ? 'open' : 'opening'}: no second socket`);
      assert.equal(first.closed, false);
      assert.equal(h.reconnects(), 0);
    }
  }
  // Without a live connection (the bridge was down at load) the events still connect at once.
  const h = background();
  h.socket().onclose();
  h.browser.runtime.onStartup.fire();
  assert.equal(h.sockets.length, 2);
}

async function testReplacedSocketDoesNotCloseItsReplacement() {
  const h = background();
  const first = h.socket();
  h.context.connect();  // replaces it, as the startup listeners used to
  const second = h.socket();
  assert.equal(first.closed, true);
  first.onclose();  // the browser reports the replaced socket closed afterwards
  assert.equal(second.closed, false, 'the replacement stays open');
  assert.equal(h.reconnects(), 0, 'and no reconnect is scheduled');
  await second.open();
  assert.equal(second.messages[0].type, 'hello');
  second.onclose();  // the live connection closing still reconnects
  assert.equal(h.reconnects(), 1);
}

async function testAConnectionReplacedByTheBridgeStaysClosed() {
  // The bridge closes a replaced connection with 1012 (#589): Kitsune in another browser or
  // profile connected. Reconnecting would replace that one in turn, about once a second.
  const h = background();
  await h.socket().open();
  h.socket().onclose({ code: 1012 });
  assert.equal(h.reconnects(), 0, 'no reconnect after 1012');
  h.browser.runtime.onStartup.fire();
  assert.equal(h.sockets.length, 1, 'connectUnlessConnected (the Chrome alarm) does not take it back');
  // Any other close, such as a bridge that exits, still reconnects.
  for (const [code, reconnects] of [[1001, 1], [1006, 2]]) {
    h.context.connect();
    await h.socket().open();
    h.socket().onclose({ code });
    assert.equal(h.reconnects(), reconnects, `reconnect after ${code}`);
  }
}

async function testAReplacedChromeWorkerStaysClosedAfterItRestarts() {
  // Chrome restarts an idle service worker on its own (the reconnect alarm, a tab event), which
  // reruns background.js. The restarted worker must not take the bridge back either.
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const first = background({ build: 'chrome' });
  first.browser.runtime.onStartup.fire();  // before the storage read finishes
  await settle();
  assert.equal(first.sockets.length, 1, 'a fresh worker connects once the read finishes');
  await first.socket().open();
  first.socket().onclose({ code: 1012 });
  await settle();
  assert.deepEqual(first.session, { replacedByNewerConnection: true });

  const restarted = background({ build: 'chrome', session: first.session });
  restarted.browser.runtime.onStartup.fire();  // as the alarm calls connectUnlessConnected
  await settle();
  restarted.browser.runtime.onInstalled.fire({ reason: 'update' });
  await settle();
  assert.equal(restarted.sockets.length, 0, 'the restarted worker stays disconnected');
  restarted.context.connect();  // an explicit connect clears the flag
  await settle();
  assert.deepEqual(restarted.session, {});

  // Other closes leave nothing behind, so the next worker connects.
  const other = background({ build: 'chrome' });
  await settle();
  await other.socket().open();
  other.socket().onclose({ code: 1006 });
  await settle();
  assert.deepEqual(other.session, {});
  const next = background({ build: 'chrome', session: other.session });
  await settle();
  assert.equal(next.sockets.length, 1);
}

async function testARepliedCommandOutlivesItsReplacedSocket() {
  // The bridge matches replies to pending commands by id on any connection, and fails a
  // command only once it handles the close of the socket it was sent on. A command that
  // finishes after its socket was replaced therefore still answers on the live one.
  const h = background({ tabs: { 1: { id: 1, url: 'https://a.example/', title: 'A', active: true } } });
  const first = h.socket();
  await first.open();
  const handled = first.onmessage({ data: JSON.stringify({ id: 'c1', action: 'getTabs' }) });
  h.context.connect();  // replaced while the command runs
  const second = h.socket();
  await second.open();
  first.onclose();
  await handled;
  assert.deepEqual(second.messages.find(message => message.id === 'c1').result.tabs.map(tab => tab.id), [1]);
  assert.equal(second.closed, false);
}

async function testPopupUsageIsConnectionScopedAndPrivate() {
  const h = background();
  const sender = { id: h.browser.runtime.id, url: h.browser.runtime.getURL('popup/popup.html') };
  const status = async () => JSON.parse(JSON.stringify(await h.browser.runtime.onMessage.fire(
    { action: 'popupStatus' }, sender)[0]));
  assert.deepEqual(await status(), { connected: false, calls: null, lastActivity: null });
  const first = h.socket();
  await first.open();
  assert.equal(first.messages[0].popupUsage, true);
  await new Promise(resolve => setImmediate(resolve)); // async browser-state message
  const usage = { type: 'usage', calls: 3, lastActivity: 12345 };
  const messages = first.messages.length;
  await first.onmessage({ data: JSON.stringify(usage) });
  assert.equal(first.messages.length, messages, 'usage is not dispatched as a browser command');
  assert.deepEqual(await status(), { connected: true, calls: 3, lastActivity: 12345 });
  for (const other of [{ ...sender, tab: { id: 1 } }, { ...sender, id: 'other' }, { ...sender, url: 'https://a.test' }]) {
    assert.equal(h.browser.runtime.onMessage.fire({ action: 'popupStatus' }, other)[0], undefined);
  }
  h.context.connect();
  await h.socket().open();
  await first.onmessage({ data: JSON.stringify(usage) });
  assert.deepEqual(await status(), { connected: true, calls: null, lastActivity: null }, 'ignore stale usage');
  h.socket().onclose();
  assert.deepEqual(await status(), { connected: false, calls: null, lastActivity: null });
}

(async () => {
  await testPopupUsageIsConnectionScopedAndPrivate();
  await testStartupEventsKeepTheLoadTimeConnection();
  await testReplacedSocketDoesNotCloseItsReplacement();
  await testAConnectionReplacedByTheBridgeStaysClosed();
  await testAReplacedChromeWorkerStaysClosedAfterItRestarts();
  await testARepliedCommandOutlivesItsReplacedSocket();
  console.log('extension reconnect ok');
})().catch(error => { console.error(error); process.exit(1); });
