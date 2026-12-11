// Run with: node tests/action_downloads.cjs (no browser or npm dependencies).
// #746: a page action reports the downloads it started, attributed by time and referrer.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function event() {
  const listeners = new Set();
  return {
    listeners,
    addListener: fn => listeners.add(fn),
    removeListener: fn => listeners.delete(fn),
    hasListener: fn => listeners.has(fn),
    emit: (...args) => [...listeners].forEach(fn => fn(...args)),
  };
}

const flush = () => new Promise(resolve => setImmediate(resolve));

// onClick(h, msg) runs when a click reaches the page, before the click replies. Tabs 1 and 2 are
// agent tabs; tab 3 is the user's, on secondUrl.
function harness(onClick = () => {}, secondUrl = 'https://shop.example/invoices') {
  let now = 1000;
  const tabs = {
    1: { id: 1, url: 'https://shop.example/orders#top', status: 'complete', active: true, windowId: 3 },
    2: { id: 2, url: secondUrl, status: 'complete', active: false, windowId: 3 },
    3: { id: 3, url: 'https://mail.example/inbox', status: 'complete', active: false, windowId: 3 },
  };
  const items = new Map();
  const onCreated = event();
  const webRequest = { onBeforeRequest: event(), onHeadersReceived: event(), onCompleted: event(), onErrorOccurred: event() };
  const h = {
    send: command => context.handleCommand({ includeSnapshot: false, ...command })
      .then(result => JSON.parse(JSON.stringify(result))),
    // A download the browser created now, as downloads.onCreated reports it.
    download: (id, referrer, filename = `/tmp/kitsune-downloads/file-${id}.txt`, state = 'in_progress',
      url = 'https://files.example/secret?token=1') => {
      items.set(id, { id, referrer, filename, state, url });
      onCreated.emit({ ...items.get(id), filename: '' });
    },
    // A main-frame request of the tab, as webRequest reports it.
    request: (tabId, url) => webRequest.onBeforeRequest.emit({ tabId, requestId: `r${tabId}`, url, type: 'main_frame' }),
    finish: id => { items.get(id).state = 'complete'; },
    closeTab: id => { delete tabs[id]; },
    showUrl: (id, url) => { tabs[id] = { ...tabs[id], url }; },
    advance: ms => { now += ms; },
    // The user's navigation domains (#745), as the bridge sends them; blockingFirst runs the
    // blocking listener before the one that notes page requests.
    limit: (allowedDomains, blockingFirst = false) => {
      context.setNavigationDomains({ allowedDomains, deniedDomains: [] });
      if (!blockingFirst) return;
      const order = [...webRequest.onBeforeRequest.listeners].reverse();
      webRequest.onBeforeRequest.listeners.clear();
      order.forEach(fn => webRequest.onBeforeRequest.listeners.add(fn));
    },
    // As in the Chrome build, which cannot block in webRequest: the lists are set, but no load is cancelled.
    cannotBlock: () => webRequest.onBeforeRequest.removeListener(context.blockNavigation),
  };
  const browser = {
    tabs: {
      onCreated: event(), onUpdated: event(), onRemoved: event(),
      query: async () => Object.values(tabs).map(tab => ({ ...tab })),
      get: async id => { if (!tabs[id]) throw new Error(`Invalid tab ID: ${id}`); return { ...tabs[id] }; },
      sendMessage: async (id, msg) => {
        if (msg.action === 'ping') return { ok: true, version: Infinity };
        if (msg.action === 'click') return (await onClick(h, msg, id)) || { ok: true };
        return { ok: true };
      },
      executeScript: async () => {},
    },
    downloads: {
      onCreated,
      search: async ({ id }) => items.has(id) ? [{ ...items.get(id) }] : [],
    },
    webRequest,
    windows: { getLastFocused: async () => ({ id: 99, focused: true }) },
    runtime: { onMessage: event(), onStartup: event(), onInstalled: event() },
  };
  const context = vm.createContext({
    browser, URL, console: { log() {}, error() {} },
    WebSocket: class { close() {} },
    Date: class extends Date { static now() { return now; } },
    setTimeout: (fn, delay) => setTimeout(fn, 0),
    clearTimeout: id => clearTimeout(id),
    setInterval: () => 0,
    clearInterval: () => {},
  });
  vm.runInContext(fs.readFileSync('extension/background/background.js', 'utf8'), context);
  vm.runInContext(fs.readFileSync('extension/background/history.js', 'utf8'), context);
  context.markAgentTab(1);
  context.markAgentTab(2);
  return h;
}

async function main() {
  // A click that starts a download on the tab's page reports its file name and state, no directory or URL.
  const link = harness((h, msg) => { if (msg.selector === '#save') h.download(7, 'https://shop.example/orders'); });
  assert.deepEqual(await link.send({ action: 'click', tabId: 1, selector: '#save' }),
    { ok: true, downloads: [{ id: 7, filename: 'file-7.txt', state: 'in_progress' }] });
  // A click that starts none is unchanged, and an earlier download is not reported again.
  link.advance(10);
  assert.deepEqual(await link.send({ action: 'click', tabId: 1, selector: '#noop' }), { ok: true });

  // The state is the one at report time; a Windows path is cut to its base name too.
  const done = harness((h, msg) => {
    h.download(8, 'https://shop.example/orders', 'C:\\Users\\a\\Downloads\\export.csv');
    h.finish(8);
  });
  assert.deepEqual(await done.send({ action: 'click', tabId: 1, selector: '#export' }),
    { ok: true, downloads: [{ id: 8, filename: 'export.csv', state: 'complete' }] });

  // A referrer cut to the origin (cross-origin) still names the tab's page, unless another tab shows that
  // origin too: the user's tab on the same site could have started it.
  const origin = harness(h => h.download(9, 'https://shop.example/'), 'https://docs.example/');
  assert.deepEqual((await origin.send({ action: 'click', tabId: 1, selector: '#b' })).downloads.map(d => d.id), [9]);
  const sameSite = harness(h => h.download(9, 'https://shop.example/'));
  assert.deepEqual(await sameSite.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });
  // So does a full referrer that another tab shows.
  const twin = harness(h => h.download(9, 'https://shop.example/orders'), 'https://shop.example/orders');
  assert.deepEqual(await twin.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });

  // A tab that showed the referrer's page when the download was created could have started it, also
  // when it closed or left that page before the result.
  const closed = harness(h => { h.download(9, 'https://shop.example/orders'); h.closeTab(2); }, 'https://shop.example/orders');
  assert.deepEqual(await closed.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });
  const left = harness(h => { h.download(9, 'https://shop.example/orders'); h.showUrl(2, 'https://shop.example/elsewhere'); },
    'https://shop.example/orders');
  assert.deepEqual(await left.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });

  // Without a referrer, only a download of a URL the tab requested as its page during the action (a
  // navigation to an attachment) is the action's; one from anywhere else is not.
  const attachment = 'https://files.example/export.csv';
  const navigated = harness(h => { h.request(1, attachment); h.download(10, '', '/tmp/export.csv', 'in_progress', attachment); });
  assert.deepEqual((await navigated.send({ action: 'click', tabId: 1, selector: '#b' })).downloads.map(d => d.id), [10]);
  const typed = harness(h => h.download(10, '', '/tmp/export.csv', 'in_progress', attachment));
  assert.deepEqual(await typed.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });
  const userRequest = harness(h => { h.request(3, attachment); h.download(10, '', '/tmp/export.csv', 'in_progress', attachment); });
  assert.deepEqual(await userRequest.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });
  // The user's tab, which no action watches, requested the same URL: either download could be the user's.
  const both = harness(h => {
    h.request(1, attachment);
    h.request(3, attachment);
    h.download(10, '', '/tmp/export.csv', 'in_progress', attachment);
  });
  assert.deepEqual(await both.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });

  // #745: a click that starts a download and whose navigation is cancelled for its domain fails
  // with domain_not_allowed, and the error still lists the download, which is on disk.
  const cancelled = harness(h => { h.download(7, 'https://shop.example/orders'); h.request(1, 'https://other.test/'); });
  cancelled.limit(['shop.example']);
  const cancelledResult = await cancelled.send({ action: 'click', tabId: 1, selector: '#save' });
  assert.equal(cancelledResult.code, 'domain_not_allowed', JSON.stringify(cancelledResult));
  assert.deepEqual(cancelledResult.downloads, [{ id: 7, filename: 'file-7.txt', state: 'in_progress' }]);
  // A page request that blockNavigation cancels requested nothing, whichever listener runs first: a
  // download of its URL without a referrer is not the action's. An allowed one still is.
  for (const blockingFirst of [false, true]) {
    const blocked = harness(h => { h.request(1, attachment); h.download(10, '', '/tmp/export.csv', 'in_progress', attachment); });
    blocked.limit(['shop.example'], blockingFirst);
    const blockedResult = await blocked.send({ action: 'click', tabId: 1, selector: '#b' });
    assert.equal(blockedResult.code, 'domain_not_allowed', JSON.stringify(blockedResult));
    assert.equal(blockedResult.downloads, undefined, `blockingFirst: ${blockingFirst}`);
  }
  const allowed = harness(h => { h.request(1, attachment); h.download(10, '', '/tmp/export.csv', 'in_progress', attachment); });
  allowed.limit(['shop.example', 'files.example']);
  assert.deepEqual(await allowed.send({ action: 'click', tabId: 1, selector: '#b' }),
    { ok: true, downloads: [{ id: 10, filename: 'export.csv', state: 'in_progress' }] });
  // So is one that loaded because nothing could cancel it.
  const unblocked = harness(h => { h.request(1, attachment); h.download(10, '', '/tmp/export.csv', 'in_progress', attachment); });
  unblocked.limit(['shop.example']);
  unblocked.cannotBlock();
  assert.deepEqual((await unblocked.send({ action: 'click', tabId: 1, selector: '#b' })).downloads.map(d => d.id), [10]);

  // A download another page started meanwhile (the user's mail tab) is not this action's.
  const other = harness(h => h.download(11, 'https://mail.example/inbox'));
  assert.deepEqual(await other.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });

  // A download created before the action began is not reported.
  const before = harness();
  before.download(12, 'https://shop.example/orders');
  before.advance(5);
  assert.deepEqual(await before.send({ action: 'click', tabId: 1, selector: '#b' }), { ok: true });

  // A write to the user's tab reports none.
  const user = harness(h => h.download(13, 'https://mail.example/inbox'));
  const userResult = await user.send({ action: 'click', tabId: 3, selector: '#b', userTabsWritable: true });
  assert.equal(userResult.ok, true, JSON.stringify(userResult));
  assert.equal(userResult.downloads, undefined);

  // Two tabs acting at once: a download whose referrer names one tab's page is that tab's; one
  // without a referrer that neither requested is reported on neither.
  let release;
  const holding = new Promise(resolve => { release = resolve; });
  const concurrent = harness(async (h, msg, tabId) => {
    if (tabId === 1) { await holding; return; }
    h.download(14, 'https://shop.example/invoices');
    h.download(15, '');
  });
  const first = concurrent.send({ action: 'click', tabId: 1, selector: '#slow' });
  await flush();
  const second = await concurrent.send({ action: 'click', tabId: 2, selector: '#b' });
  release();
  assert.deepEqual(second.downloads.map(d => d.id), [14]);
  assert.deepEqual(await first, { ok: true });

  console.log('action_downloads: ok');
}

main().catch(error => { console.error(error); process.exit(1); });
