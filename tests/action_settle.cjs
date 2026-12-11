// Run with: node tests/action_settle.cjs (no browser or npm dependencies).
// #348: an action's delta snapshot waits for the page's reaction. At least SETTLE_MIN_MS after
// the action, until the page has been quiet for SETTLE_QUIET_MS and the requests the action
// started are done, capped. Real time, scaled by the background's own constants.
// #460: a plain field write (settleState floor=false) has no minimum in a visible tab.
// #475: nor has a key the page handled once its change has landed (floor=false from then on).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('extension/background/background.js', 'utf8');
const constant = name => Number(new RegExp(`const ${name} = (\\d+);`).exec(source)[1]);
const MIN = constant('SETTLE_MIN_MS');
const HIDDEN_MIN = constant('SETTLE_HIDDEN_MIN_MS');
const QUIET = constant('SETTLE_QUIET_MS');
const CAP = constant('SETTLE_CAP_MS');
const REQUEST_CAP = constant('SETTLE_REQUEST_CAP_MS');
const GRACE = constant('ACTION_LOAD_GRACE_MS');

// A page whose last change is given by mutatesUntil (ms after the action, Infinity: never quiet),
// and a request the action starts that ends after requestMs.
// navigation: { loadMs } the action loads another document that completes after loadMs, and with
// parsedMs, whose content script starts at once and whose DOM is parsed after parsedMs (#588);
// { requestOnly: true } it starts a main-frame request that loads nothing (a download).
// floor: what the content script's settleState says (#460); absent, as from an older one, by default;
// a function of elapsedMs when it changes during the settle (#475).
function harness({ mutatesUntil = 0, requestMs = null, watching = true, unchanged = false, hidden = false,
  navigation = null, floor } = {}) {
  let actionAt = null;
  const sent = [];
  const tab = { id: 7, status: 'complete', url: 'https://shop.test/list', title: 'List' };
  let readyState = 'complete';
  const context = vm.createContext({
    setTimeout, clearTimeout,
    getActiveTabId: async () => 7,
    tabsCreated: 0, openedTabs: [], actionStarts: new Map(), tabLoads: new Map(), mainFrameStatus: new Map(),
    tabDocuments: new Map(),
    pageState: async () => ({ url: tab.url, readyState }),
    domParsed: page => page?.readyState === 'interactive' || page?.readyState === 'complete',
    userActiveError: async () => null, guardedTabId: async () => null, touchStart() {}, touchEnd() {},
    watchDownloads: async () => null,
    getOpenedTabs: async () => ({ opened_tabs: [] }),
    takeOpenedPopup: async () => null,
    // The top frame (#343): no ref here belongs to a cross-origin frame.
    expandShortRefs: params => ({ params }), targetFrame: () => 0,
    dispatchCommand: async params => {
      sent.push({ action: params.action, deltaBaseline: params.deltaBaseline, settleWatch: params.settleWatch });
      actionAt = Date.now();
      if (navigation?.requestOnly) context.mainFrameStatus.set(7, { requestId: 'nav', at: Date.now() });
      else if (navigation) {
        const load = { at: Date.now(), complete: false };
        context.tabLoads.set(7, load);
        Object.assign(tab, { status: 'loading', url: 'https://shop.test/item/1', title: '' });
        if (navigation.parsedMs != null) {
          readyState = 'loading';
          context.tabDocuments.set(7, (context.tabDocuments.get(7) || 0) + 1);
          setTimeout(() => { readyState = 'interactive'; tab.title = 'Item 1'; }, navigation.parsedMs);
          // A document that loaded without the tab reporting 'complete' (Gecko, see waitForTabLoad).
          if (navigation.documentCompleteMs != null) setTimeout(() => { readyState = 'complete'; }, navigation.documentCompleteMs);
        }
        setTimeout(() => {
          load.complete = true; readyState = 'complete'; Object.assign(tab, { status: 'complete', title: 'Item 1' });
        }, navigation.loadMs);
      }
      if (requestMs != null) {
        context.settleRequests.get(7)?.add('r1');
        setTimeout(() => context.settleRequests.get(7)?.delete('r1'), requestMs);
      }
      return { ok: true };
    },
    forwardToContent: async (action, params) => {
      sent.push({ action, at: Date.now() - actionAt, delta: params.delta });
      if (!params.delta) return { snapshot: '- heading "Item 1" [ref=s2e1]' };
      return { snapshot: '- button "Go" [ref=s1e1]', delta: true, ...(unchanged ? { unchanged: true } : {}) };
    },
    browser: {
      tabs: {
        get: async () => ({ ...tab }),
        sendMessage: async (tabId, msg, options) => {
          assert.equal(msg.action, 'settleState');
          assert.equal(options.frameId, 0);
          sent.push({ action: 'settleState' });
          // The old document is gone once another one loads; a 204 keeps it.
          if (!watching || (navigation && !navigation.requestOnly && !navigation.keepsDocument)) return { watching: false };
          if (navigation?.keepsDocument && context.tabLoads.get(7)?.complete) return { watching: true, elapsedMs: 9999, quietMs: 9999 };
          const elapsedMs = Date.now() - actionAt;
          const last = Math.min(elapsedMs, mutatesUntil);
          return { watching: true, elapsedMs, quietMs: elapsedMs - last, mutations: 1, hidden,
            ...(floor === undefined ? {} : { floor: typeof floor === 'function' ? floor(elapsedMs) : floor }) };
        },
      },
    },
  });
  vm.runInContext(source.slice(source.indexOf('const POST_SNAPSHOT_ACTIONS'), source.indexOf('async function dispatchCommand')) +
    '\nthis.settleRequests = settleRequests;', context);
  context.tabWriteError = async () => null; // Isolated settling tests; ownership has separate coverage.
  context.handoffs = new Map();
  context.handoffTransportEpoch = 0;
  return { context, sent, snapshotAt: () => sent.find(m => m.action === 'getSnapshot')?.at };
}

const within = (value, low, high, what) => assert.ok(value >= low && value <= high, `${what}: ${value} not in [${low}, ${high}]`);

async function testQuietPageWaitsTheMinimum() {
  const h = harness();
  const result = await h.context.handleCommand({ action: 'click', selector: '#go', tabId: 7 });
  assert.equal(result.snapshot_delta, true);
  assert.equal(h.sent[0].deltaBaseline, true);
  within(h.snapshotAt(), MIN, MIN + 150, 'quiet page');
}

async function testHiddenTabsWaitForThrottledTimers() {
  // Firefox delays a hidden tab's 250 ms timer to about 1 s.
  const h = harness({ hidden: true });
  await h.context.handleCommand({ action: 'click', selector: '#go', tabId: 7 });
  within(h.snapshotAt(), HIDDEN_MIN, HIDDEN_MIN + 150, 'hidden tab');
}

async function testLateChangeIsWaitedFor() {
  // A debounced reaction that renders after the minimum: the snapshot follows it by QUIET.
  const h = harness({ mutatesUntil: MIN + 100 });
  await h.context.handleCommand({ action: 'type', selector: '#q', text: 'Al', tabId: 7 });
  within(h.snapshotAt(), MIN + 100 + QUIET, MIN + 100 + QUIET + 150, 'late change');
}

async function testRequestsTheActionStartedAreWaitedFor() {
  const h = harness({ requestMs: CAP + 300 });
  await h.context.handleCommand({ action: 'click', selector: '#save', tabId: 7 });
  within(h.snapshotAt(), CAP + 300, CAP + 300 + 150, 'pending request');
  assert.equal(h.context.settleRequests.has(7), false, 'the request watch ends with the action');
}

async function testPlainFieldWritesSkipTheMinimum() {
  // #460: a plain fill ends once the page is quiet, well before the minimum.
  const plain = harness({ floor: false });
  await plain.context.handleCommand({ action: 'fill', selector: '#name', value: 'Ada', tabId: 7 });
  within(plain.snapshotAt(), QUIET, QUIET + 100, 'plain fill');
  assert.ok(plain.snapshotAt() < MIN - 150, `plain fill ${plain.snapshotAt()} is well under ${MIN}`);
  // A change it makes is still waited for, and so are the requests it started.
  const changed = harness({ floor: false, mutatesUntil: 100 });
  await changed.context.handleCommand({ action: 'fill', selector: '#name', value: 'Ada', tabId: 7 });
  within(changed.snapshotAt(), 100 + QUIET, 100 + QUIET + 100, 'plain fill with a change');
  const requested = harness({ floor: false, requestMs: 600 });
  await requested.context.handleCommand({ action: 'selectOption', selector: '#plan', value: 'pro', tabId: 7 });
  within(requested.snapshotAt(), 600, 600 + 150, 'plain select with a pending request');
  // A hidden tab keeps its minimum: Firefox throttles the page's timers there.
  const hidden = harness({ floor: false, hidden: true });
  await hidden.context.handleCommand({ action: 'fill', selector: '#name', value: 'Ada', tabId: 7 });
  within(hidden.snapshotAt(), HIDDEN_MIN, HIDDEN_MIN + 150, 'plain fill in a hidden tab');
  // A field that keeps the floor (a combobox, typing slowly) still sees a 300 ms debounced list.
  const debounced = harness({ floor: true, mutatesUntil: 300 });
  await debounced.context.handleCommand({ action: 'fill', selector: '#city', value: 'Al', tabId: 7 });
  within(debounced.snapshotAt(), 300 + QUIET, 300 + QUIET + 150, 'debounced combobox list');
  const floored = harness({ floor: true });
  await floored.context.handleCommand({ action: 'type', selector: '#q', text: 'Al', tabId: 7 });
  within(floored.snapshotAt(), MIN, MIN + 150, 'typing slowly');
}

async function testHandledKeysSkipTheMinimumOnceChanged() {
  // #475: an arrow key on an ARIA slider or a keyboard sortable renders in the next task; the
  // content script drops the floor from that mutation on, and the delta follows it by QUIET.
  const slider = harness({ mutatesUntil: 20, floor: elapsedMs => elapsedMs < 20 });
  await slider.context.handleCommand({ action: 'keypress', key: 'ArrowLeft', tabId: 7 });
  within(slider.snapshotAt(), 20 + QUIET, 20 + QUIET + 100, 'handled key');
  assert.ok(slider.snapshotAt() < MIN - 150, `handled key ${slider.snapshotAt()} is well under ${MIN}`);
  // A key that only starts a debounced change has no mutation yet, so it keeps the minimum...
  const started = harness({ floor: true });
  await started.context.handleCommand({ action: 'keypress', key: ' ', tabId: 7 });
  within(started.snapshotAt(), MIN, MIN + 150, 'debounced key');
  // ...and its change, once it lands, is waited for.
  const debounced = harness({ mutatesUntil: 300, floor: elapsedMs => elapsedMs < 300 });
  await debounced.context.handleCommand({ action: 'keypress', key: ' ', tabId: 7 });
  within(debounced.snapshotAt(), 300 + QUIET, 300 + QUIET + 150, 'debounced change');
  // A hidden tab keeps its minimum.
  const hidden = harness({ mutatesUntil: 20, floor: false, hidden: true });
  await hidden.context.handleCommand({ action: 'keypress', key: 'ArrowLeft', tabId: 7 });
  within(hidden.snapshotAt(), HIDDEN_MIN, HIDDEN_MIN + 150, 'handled key in a hidden tab');
}

async function testCaps() {
  const busy = harness({ mutatesUntil: Infinity });
  await busy.context.handleCommand({ action: 'click', selector: '#go', tabId: 7 });
  within(busy.snapshotAt(), CAP, CAP + 150, 'never quiet');
  const hanging = harness({ requestMs: REQUEST_CAP * 2 });
  await hanging.context.handleCommand({ action: 'click', selector: '#go', tabId: 7 });
  within(hanging.snapshotAt(), REQUEST_CAP, REQUEST_CAP + 150, 'request never ends');
}

async function testNoWatchOrNoSnapshotDoesNotWait() {
  // A page that navigated away has no watch.
  const gone = harness({ watching: false });
  await gone.context.handleCommand({ action: 'click', selector: 'a', tabId: 7 });
  within(gone.snapshotAt(), 0, 50, 'navigated away');
  // Without a snapshot, or with a full one, nothing waits.
  for (const params of [{ includeSnapshot: false }, { snapshot: 'full' }]) {
    const h = harness();
    const started = Date.now();
    await h.context.handleCommand({ action: 'click', selector: '#go', tabId: 7, ...params });
    within(Date.now() - started, 0, 50, JSON.stringify(params));
    assert.equal(h.sent.some(m => m.action === 'settleState'), false);
  }
}

async function testNoVisibleChangeAndKeepBaseline() {
  const h = harness({ unchanged: true });
  const result = await h.context.handleCommand({ action: 'checkBox', selector: '#a', tabId: 7, keepBaseline: true });
  assert.equal(result.no_visible_change, true);
  // keepBaseline diffs against an earlier action's baseline: it only starts the settle watch.
  assert.deepEqual([h.sent[0].deltaBaseline, h.sent[0].settleWatch], [undefined, true]);
}

async function testPendingRequestsAreNotNoVisibleChange() {
  // #385: a request the action started that outlasts the wait may still change the page.
  const pending = harness({ unchanged: true, requestMs: REQUEST_CAP * 2 });
  const hover = await pending.context.handleCommand({ action: 'hover', selector: '#more', tabId: 7 });
  assert.equal(hover.snapshot_delta, true);
  assert.equal(hover.no_visible_change, undefined);
  // One that answered within the wait does not keep the page from saying so.
  const answered = harness({ unchanged: true, requestMs: 200 });
  const click = await answered.context.handleCommand({ action: 'click', selector: '#go', tabId: 7 });
  assert.equal(click.no_visible_change, true);
}

async function testANavigatingClickReportsTheNewPage() {
  // #349: a link click waits for the new page and returns it whole, not a delta of the old one.
  const h = harness({ navigation: { loadMs: 700 } });
  const result = await h.context.handleCommand({ action: 'click', selector: 'a', tabId: 7 });
  assert.equal(JSON.stringify(result.navigated), JSON.stringify({ url: 'https://shop.test/item/1', title: 'Item 1' }));
  assert.equal(result.navigation_pending, undefined);
  assert.equal(result.snapshot, '- heading "Item 1" [ref=s2e1]');
  assert.equal(result.snapshot_delta, undefined);
  within(h.snapshotAt(), 700, 900, 'after the load');
  // A main-frame request that loads nothing is not a navigation; it is given up after a second.
  const download = harness({ navigation: { requestOnly: true } });
  const plain = await download.context.handleCommand({ action: 'click', selector: 'a', tabId: 7 });
  assert.equal(plain.navigated, undefined);
  assert.equal(plain.snapshot_delta, true);
  within(download.snapshotAt(), MIN + 1000, MIN + 1000 + 200, 'settle, then no load');
  // A load that keeps the document (a 204) is not a navigation either.
  const kept = harness({ navigation: { loadMs: 300, keepsDocument: true } });
  const same = await kept.context.handleCommand({ action: 'click', selector: 'a', tabId: 7 });
  assert.equal(same.navigated, undefined);
  assert.equal(same.snapshot_delta, true);
}

async function testANavigatingClickReturnsOncePageIsParsed() {
  // #588: an image-heavy page is parsed long before its load; the click returns after a grace period.
  const heavy = harness({ navigation: { loadMs: 8000, parsedMs: 600 } });
  const result = await heavy.context.handleCommand({ action: 'click', selector: 'a', tabId: 7 });
  assert.equal(JSON.stringify(result.navigated), JSON.stringify({ url: 'https://shop.test/item/1', title: 'Item 1' }));
  assert.equal(result.load_pending, true);
  assert.equal(result.navigation_pending, undefined);
  assert.equal(result.snapshot, '- heading "Item 1" [ref=s2e1]');
  within(heavy.snapshotAt(), 600 + GRACE, 600 + GRACE + 300, 'parsed, then the grace period');
  // A load that completes within the grace period is waited for, and is not pending.
  const quick = harness({ navigation: { loadMs: 600 + GRACE - 200, parsedMs: 600 } });
  const loaded = await quick.context.handleCommand({ action: 'click', selector: 'a', tabId: 7 });
  assert.equal(loaded.load_pending, undefined);
  assert.equal(loaded.navigation_pending, undefined);
  within(quick.snapshotAt(), 600 + GRACE - 200, 600 + GRACE, 'after the load');
  // A document that reports complete while the tab never does is loaded, not pending.
  const unreported = harness({ navigation: { loadMs: 8000, parsedMs: 300, documentCompleteMs: 400 } });
  const complete = await unreported.context.handleCommand({ action: 'click', selector: 'a', tabId: 7 });
  assert.ok(complete.navigated);
  assert.equal(complete.load_pending, undefined);
  assert.equal(complete.navigation_pending, undefined);
  within(unreported.snapshotAt(), 300 + GRACE, 300 + GRACE + 300, 'parsed, then the grace period');
  // A load whose document never started (no content script answered) is not asked about.
  const unstarted = harness({ navigation: { loadMs: 1500 } });
  const waited = await unstarted.context.handleCommand({ action: 'click', selector: 'a', tabId: 7 });
  assert.equal(waited.load_pending, undefined);
  within(unstarted.snapshotAt(), 1500, 1700, 'until the load');
}

async function testASubmitReportsThePageItLoads() {
  // #586: a submit's snapshot is full, but it waits for the page the submit loads.
  const h = harness({ navigation: { loadMs: 700 } });
  const result = await h.context.handleCommand({ action: 'submitForm', selector: '#order', tabId: 7 });
  assert.deepEqual([h.sent[0].deltaBaseline, h.sent[0].settleWatch], [undefined, true]);
  assert.equal(JSON.stringify(result.navigated), JSON.stringify({ url: 'https://shop.test/item/1', title: 'Item 1' }));
  assert.equal(result.snapshot, '- heading "Item 1" [ref=s2e1]');
  assert.equal(result.snapshot_delta, undefined);
  within(h.snapshotAt(), 700, 900, 'after the load');
  // A submit a script handles loads nothing: a full snapshot of the quiet page, no navigated.
  const handled = harness({ mutatesUntil: 100 });
  const plain = await handled.context.handleCommand({ action: 'submitForm', selector: '#order', tabId: 7 });
  assert.equal(plain.navigated, undefined);
  assert.equal(plain.snapshot_delta, undefined);
  assert.equal(handled.sent.find(m => m.action === 'getSnapshot').delta, undefined);
  within(handled.snapshotAt(), MIN, MIN + 150, 'quiet page');
}

(async () => {
  await testQuietPageWaitsTheMinimum();
  await testHiddenTabsWaitForThrottledTimers();
  await testLateChangeIsWaitedFor();
  await testRequestsTheActionStartedAreWaitedFor();
  await testPlainFieldWritesSkipTheMinimum();
  await testHandledKeysSkipTheMinimumOnceChanged();
  await testCaps();
  await testNoWatchOrNoSnapshotDoesNotWait();
  await testNoVisibleChangeAndKeepBaseline();
  await testPendingRequestsAreNotNoVisibleChange();
  await testANavigatingClickReportsTheNewPage();
  await testANavigatingClickReturnsOncePageIsParsed();
  await testASubmitReportsThePageItLoads();
  console.log('action_settle: ok');
})().catch(e => { console.error(e); process.exit(1); });
