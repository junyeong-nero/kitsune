// Run with: node tests/navigate_wait.cjs (no browser or npm dependencies).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function event() {
  const listeners = new Set();
  return {
    listeners,
    addListener: fn => listeners.add(fn),
    removeListener: fn => listeners.delete(fn),
    emit: (...args) => [...listeners].forEach(fn => fn(...args)),
  };
}

const flush = () => new Promise(resolve => setImmediate(resolve));

// onNavigate(h, call) runs inside tabs.update/tabs.reload, before the API call resolves. page(),
// when given, answers the content script's getPageInfo: [location.href, document.readyState], or
// a promise that never settles for a page that does not answer. documentStart(frameId) is the
// first message of a new document's content script, from the top frame unless frameId says otherwise.
function harness(startUrl, onNavigate = () => {}, page = null) {
  let now = 0, nextId = 0;
  const timers = new Map();
  const schedule = (fn, delay, interval = false) => {
    const id = ++nextId;
    timers.set(id, { fn, at: now + delay, interval, delay });
    return id;
  };
  const onUpdated = event(), onRemoved = event(), onMessage = event();
  const webRequest = { onBeforeRequest: event(), onHeadersReceived: event(), onCompleted: event(), onErrorOccurred: event() };
  let tab = { id: 7, url: startUrl, title: 'Start', status: 'complete', discarded: false };
  const calls = [];
  const h = {
    calls,
    pageInfoRequests: 0,
    listenersAtNavigate: null,
    send: command => context.handleCommand({ includeSnapshot: false, ...command })
      .then(result => JSON.parse(JSON.stringify(result))),
    update: changes => {
      tab = { ...tab, ...changes };
      onUpdated.emit(7, changes, { ...tab });
    },
    silentUpdate: changes => { tab = { ...tab, ...changes }; },
    documentStart: (frameId = 0) => onMessage.emit({ action: 'getDialogPolicy' }, { tab: { id: 7 }, frameId }),
    // The tab's main-frame request (#605): sent, then answered with a status (a redirect sends again).
    request: (requestId, url) => webRequest.onBeforeRequest.emit({ tabId: 7, requestId, url, type: 'main_frame' }),
    headers: (requestId, url, statusCode) =>
      webRequest.onHeadersReceived.emit({ tabId: 7, requestId, url, statusCode, type: 'main_frame' }),
    completed: (requestId, url, statusCode) =>
      webRequest.onCompleted.emit({ tabId: 7, requestId, url, statusCode, type: 'main_frame' }),
    requestFailed: requestId => webRequest.onErrorOccurred.emit({ tabId: 7, requestId, type: 'main_frame' }),
    async tick(ms) {
      const end = now + ms;
      await flush();
      while (true) {
        const next = [...timers].filter(([, timer]) => timer.at <= end)
          .sort((a, b) => a[1].at - b[1].at)[0];
        if (!next) break;
        const [id, timer] = next;
        now = timer.at;
        if (timer.interval) timer.at += timer.delay;
        else timers.delete(id);
        timer.fn();
        await flush();
      }
      now = end;
      await flush();
    },
    assertClean() {
      assert.equal(onUpdated.listeners.size, 1, 'onUpdated leaked (the main-frame status listener remains)');
      assert.equal(timers.size, 0, 'timer leaked');
    },
  };
  const navigate = async call => {
    calls.push(call);
    h.listenersAtNavigate = onUpdated.listeners.size;
    await onNavigate(h, call);
    return { ...tab };
  };
  const browser = {
    tabs: {
      onCreated: event(), onUpdated, onRemoved,
      query: async () => [{ ...tab }],
      get: async id => { assert.equal(id, 7); return { ...tab }; },
      update: async (id, props) => navigate({ method: 'update', id, ...props }),
      reload: async id => navigate({ method: 'reload', id }),
      sendMessage: async (id, message) => {
        if (message.action === 'renderState' && h.renderState) return h.renderState;
        if (!page || message.action !== 'getPageInfo') throw new Error('Unexpected content message');
        h.pageInfoRequests++;
        const [url, readyState] = await page();
        return { url, readyState, title: tab.title };
      },
      executeScript: async () => { throw new Error('Unexpected content injection'); },
    },
    runtime: { onMessage, onStartup: event(), onInstalled: event() },
    webRequest,
  };
  const context = vm.createContext({
    browser, URL, console: { log() {}, error() {} },
    WebSocket: class { close() {} },
    Date: class extends Date { static now() { return now; } },
    setTimeout: (fn, delay) => schedule(fn, delay),
    clearTimeout: id => timers.delete(id),
    setInterval: (fn, delay) => schedule(fn, delay, true),
    clearInterval: id => timers.delete(id),
  });
  vm.runInContext(fs.readFileSync('extension/background/background.js', 'utf8'), context);
  context.markAgentTab(7);
  return h;
}

// Tracks whether a command has resolved, so a hang fails an assertion instead of exiting silently.
function start(h, command) {
  const pending = { settled: false };
  pending.result = h.send(command).then(result => { pending.settled = true; return result; });
  return pending;
}

const PAGE_URL_TIMEOUT_MS = 500;

function assertStalled(result, url) {
  const { code, retryable, hint, ...state } = result;
  assert.deepEqual(state, { ok: false, timedOut: true, url });
  assert.equal(code, 'navigation_stalled');
  assert.equal(retryable, false);
  assert.match(hint, /about:blank/);
  assert.match(hint, /browser_status\(diagnostics=true\)/);
  assert.match(hint, /Retrying will not fix this/);
  assert.match(hint, /update, a restart or another fix/);
  assert.match(hint, /save their work and restart or update/);
  assert.match(hint, /not a confirmed diagnosis/);
}

async function main() {
  // Hash-only and identical-with-fragment targets are same-document: no load to wait for.
  for (const [from, to] of [
    ['https://example.com/page', 'https://example.com/page#x'],
    ['https://example.com/page#a', 'https://example.com/page#b'],
    ['https://example.com/page#x', 'https://example.com/page#x'],
  ]) {
    const h = harness(from, (h, call) => h.silentUpdate({ url: call.url }));
    const pending = start(h, { action: 'navigate', url: to });
    await h.tick(0);
    assert.equal(pending.settled, true, `same-document navigation to ${to} must not wait`);
    assert.deepEqual(await pending.result, { ok: true, url: to });
    h.assertClean();
  }

  // A 'complete' fired before tabs.update resolves is still seen.
  const fast = harness('https://example.com/start', (h, call) => {
    h.update({ status: 'loading', url: call.url });
    h.update({ status: 'complete' });
  });
  const fastNav = start(fast, { action: 'navigate', url: 'https://example.com/next' });
  await fast.tick(0);
  assert.equal(fast.listenersAtNavigate, 2, 'listener registered before tabs.update');
  assert.equal(fastNav.settled, true, 'fast complete must not be missed');
  assert.deepEqual(await fastNav.result, { ok: true, url: 'https://example.com/next' });
  fast.assertClean();

  // #631: a page that still renders says so, with the wait to use instead of a sleep.
  for (const [state, extra, hint] of [
    [{ rendering: true, placeholder: 'Loading...' }, { placeholder: 'Loading...' },
      /still shows "Loading\.\.\.".*browser_wait_for\(text_gone="Loading\.\.\."\), or tab\.wait_for\(text_gone="Loading\.\.\."\) in a script/],
    // #667: the script form too, for the code-first surface and the Python API.
    [{ rendering: true }, {}, /no content yet or is marked busy.*browser_wait_for\(content=true\), or tab\.wait_for\(content=True\) in a script/],
  ]) {
    const h = harness('https://example.com/start', (h, call) => {
      h.update({ status: 'loading', url: call.url });
      h.update({ status: 'complete' });
    });
    h.renderState = state;
    const pending = start(h, { action: 'navigate', url: 'https://example.com/deals/48' });
    await h.tick(0);
    const { rendering_hint, ...result } = await pending.result;
    assert.deepEqual(result, { ok: true, url: 'https://example.com/deals/48', rendering: true, ...extra });
    assert.match(rendering_hint, hint);
    h.assertClean();
  }
  // A rendered page adds nothing.
  const rendered = harness('https://example.com/start', (h, call) => {
    h.update({ status: 'loading', url: call.url });
    h.update({ status: 'complete' });
  });
  rendered.renderState = {};
  const renderedNav = start(rendered, { action: 'navigate', url: 'https://example.com/next' });
  await rendered.tick(0);
  assert.deepEqual(await renderedNav.result, { ok: true, url: 'https://example.com/next' });

  // Same URL without a fragment is a reload; Gecko may emit no fresh 'complete'.
  for (const [from, to] of [
    ['https://example.com/frames', 'https://example.com/frames'],
    ['https://example.com/frames#x', 'https://example.com/frames'],
  ]) {
    const h = harness(from, (h, call) => h.silentUpdate({ url: call.url }));
    const pending = start(h, { action: 'navigate', url: to });
    await h.tick(199);
    assert.equal(pending.settled, false, 'reload waits for its load');
    await h.tick(1);
    assert.equal(pending.settled, true, 'reload without a fresh complete must not hang');
    assert.deepEqual(await pending.result, { ok: true, url: to });
    h.assertClean();
  }

  // A reload still loading at the first poll waits for 'complete' even without an event.
  const slowReload = harness('https://example.com/frames', h => h.update({ status: 'loading' }));
  const reloading = start(slowReload, { action: 'navigate', url: 'https://example.com/frames' });
  await slowReload.tick(1000);
  assert.equal(reloading.settled, false);
  slowReload.silentUpdate({ status: 'complete' });
  await slowReload.tick(200);
  assert.equal(reloading.settled, true);
  assert.deepEqual(await reloading.result, { ok: true, url: 'https://example.com/frames' });
  slowReload.assertClean();

  // #811: reloading a URL whose prior load is still pending emits a late 'complete' for the old
  // document when Gecko cancels its pending resources. That 'complete' must not resolve the reload:
  // wait for the new document to parse (or complete) instead.
  let pendingReloadPage = ['https://example.com/reload', 'interactive'];
  const pendingReload = harness('https://example.com/reload', h => {
    h.update({ status: 'complete' }); // late complete from cancelling the prior pending load
    h.update({ status: 'loading' });  // the reload's own load starts
    h.request('r2', 'https://example.com/reload');
    h.headers('r2', 'https://example.com/reload', 200);
  }, () => pendingReloadPage);
  pendingReload.silentUpdate({ status: 'loading' });
  pendingReload.request('r1', 'https://example.com/reload');
  pendingReload.headers('r1', 'https://example.com/reload', 200);
  pendingReload.documentStart();
  const pendingReloadNav = start(pendingReload, { action: 'navigate', url: 'https://example.com/reload' });
  await pendingReload.tick(200);
  assert.equal(pendingReloadNav.settled, false, 'late complete from old pending load must not settle reload');
  assert.equal(pendingReload.pageInfoRequests, 0, 'old document is not polled as parsed');
  pendingReload.documentStart();
  pendingReloadPage = ['https://example.com/reload', 'interactive'];
  await pendingReload.tick(400);
  assert.equal(pendingReloadNav.settled, false, 'new document still gets its parsed grace');
  await pendingReload.tick(600);
  assert.equal(pendingReloadNav.settled, true, 'reload resolves after new document parses');
  assert.deepEqual(await pendingReloadNav.result,
    { ok: true, url: 'https://example.com/reload', load_pending: true });
  pendingReload.assertClean();

  // #811: if a same-URL reload while pending gets no server response, the old document's late
  // 'complete' does not mask a timeout.
  const unansweredReload = harness('https://example.com/reload', h => {
    h.update({ status: 'complete' });
    h.update({ status: 'loading' });
    h.request('r2', 'https://example.com/reload');
  });
  unansweredReload.silentUpdate({ status: 'loading' });
  unansweredReload.request('r1', 'https://example.com/reload');
  unansweredReload.headers('r1', 'https://example.com/reload', 200);
  unansweredReload.documentStart();
  const unansweredReloadNav = start(unansweredReload, { action: 'navigate', url: 'https://example.com/reload' });
  await unansweredReload.tick(14999);
  assert.equal(unansweredReloadNav.settled, false);
  await unansweredReload.tick(1);
  assert.equal(unansweredReloadNav.settled, true);
  const unansweredResult = await unansweredReloadNav.result;
  assert.deepEqual({ ok: unansweredResult.ok, timedOut: unansweredResult.timedOut,
    waiting_for: unansweredResult.waiting_for },
    { ok: false, timedOut: true, waiting_for: 'response' });
  unansweredReload.assertClean();

  // #811: polling while the prior load is still 'loading' (before its abort 'complete' fires)
  // must not arm sawLoading for the old document's late 'complete'.
  const delayedAbort = harness('https://example.com/reload');
  delayedAbort.silentUpdate({ status: 'loading' });
  delayedAbort.request('r1', 'https://example.com/reload');
  delayedAbort.headers('r1', 'https://example.com/reload', 200);
  delayedAbort.documentStart();
  const delayedAbortNav = start(delayedAbort, { action: 'navigate', url: 'https://example.com/reload' });
  await delayedAbort.tick(250);
  delayedAbort.update({ status: 'complete' });
  delayedAbort.update({ status: 'loading' });
  delayedAbort.request('r2', 'https://example.com/reload');
  await delayedAbort.tick(100);
  assert.equal(delayedAbortNav.settled, false, 'polled old loading must not accept old late complete');
  delayedAbort.headers('r2', 'https://example.com/reload', 200);
  delayedAbort.documentStart();
  delayedAbort.update({ status: 'complete' });
  await delayedAbort.tick(0);
  assert.equal(delayedAbortNav.settled, true);
  assert.deepEqual(await delayedAbortNav.result, { ok: true, url: 'https://example.com/reload' });
  delayedAbort.assertClean();

  // #811: an extra 'loading' event from the old pending load right before its abort 'complete'
  // is still rejected once the new load's 'loading' follows within LATE_COMPLETE_MS.
  const lateLoadingAbort = harness('https://example.com/reload', h => {
    h.update({ status: 'loading' });
    h.update({ status: 'complete' });
  });
  lateLoadingAbort.silentUpdate({ status: 'loading' });
  lateLoadingAbort.request('r1', 'https://example.com/reload');
  lateLoadingAbort.headers('r1', 'https://example.com/reload', 200);
  lateLoadingAbort.documentStart();
  const lateLoadingNav = start(lateLoadingAbort, { action: 'navigate', url: 'https://example.com/reload' });
  await lateLoadingAbort.tick(5);
  assert.equal(lateLoadingNav.settled, false, 'unconfirmed complete while leaving pending load waits LATE_COMPLETE_MS');
  lateLoadingAbort.update({ status: 'loading' });
  lateLoadingAbort.request('r2', 'https://example.com/reload');
  await lateLoadingAbort.tick(200);
  assert.equal(lateLoadingNav.settled, false, 'new loading cancels the old complete confirmation');
  lateLoadingAbort.headers('r2', 'https://example.com/reload', 200);
  lateLoadingAbort.documentStart();
  lateLoadingAbort.update({ status: 'complete' });
  await lateLoadingAbort.tick(0);
  assert.equal(lateLoadingNav.settled, true);
  assert.deepEqual(await lateLoadingNav.result, { ok: true, url: 'https://example.com/reload' });
  lateLoadingAbort.assertClean();

  // #811: even if the reload's new request receives onHeadersReceived before the old document's
  // abort 'complete' (and before the new documentStart), the old 'complete' still needs
  // LATE_COMPLETE_MS confirmation and must not settle prematurely.
  {
    const earlyHeadersAbort = harness('https://example.com/reload', h => {
      h.request('r2', 'https://example.com/reload');
      h.headers('r2', 'https://example.com/reload', 200);
      h.update({ status: 'loading' });
      h.update({ status: 'complete' });
    });
    earlyHeadersAbort.silentUpdate({ status: 'loading' });
    earlyHeadersAbort.request('r1', 'https://example.com/reload');
    earlyHeadersAbort.headers('r1', 'https://example.com/reload', 200);
    earlyHeadersAbort.documentStart();
    const earlyHeadersNav = start(earlyHeadersAbort, { action: 'navigate', url: 'https://example.com/reload' });
    await earlyHeadersAbort.tick(5);
    assert.equal(earlyHeadersNav.settled, false, 'answered new request before documentStart still requires confirm');
    earlyHeadersAbort.update({ status: 'loading' });
    await earlyHeadersAbort.tick(150);
    assert.equal(earlyHeadersNav.settled, false, 'replacement loading cancels confirmation');
    earlyHeadersAbort.documentStart();
    earlyHeadersAbort.update({ status: 'complete' });
    await earlyHeadersAbort.tick(0);
    assert.equal(earlyHeadersNav.settled, true);
    assert.deepEqual(await earlyHeadersNav.result, { ok: true, url: 'https://example.com/reload' });
    earlyHeadersAbort.assertClean();
  }

  // #811: if a browser keeps status 'loading' across a pending reload without a second 'loading'
  // event, the new document's own 'complete' still resolves the wait immediately.
  const directCommit = harness('https://example.com/reload');
  directCommit.silentUpdate({ status: 'loading' });
  directCommit.documentStart();
  const directCommitNav = start(directCommit, { action: 'navigate', url: 'https://example.com/reload' });
  await directCommit.tick(30);
  directCommit.documentStart();
  directCommit.update({ status: 'complete' });
  await directCommit.tick(0);
  assert.equal(directCommitNav.settled, true, 'new document complete resolves without a second loading event');
  assert.deepEqual(await directCommitNav.result, { ok: true, url: 'https://example.com/reload' });
  directCommit.assertClean();

  // #811: same-document fragment navigation stays immediate even while a resource is still pending.
  const pendingHash = harness('https://example.com/reload', (h, call) => h.silentUpdate({ url: call.url }));
  pendingHash.silentUpdate({ status: 'loading' });
  const pendingHashNav = start(pendingHash, { action: 'navigate', url: 'https://example.com/reload#part' });
  await pendingHash.tick(0);
  assert.equal(pendingHashNav.settled, true, 'fragment navigation on a pending tab must not wait');
  assert.deepEqual(await pendingHashNav.result, { ok: true, url: 'https://example.com/reload#part' });
  pendingHash.assertClean();

  // #811: a reload from a settled tab with a new unanswered main-frame request in flight does not
  // resolve on the stale complete tab at the 200 ms poll.
  const inFlightReload = harness('https://example.com/frames', h => h.request('r2', 'https://example.com/frames'));
  inFlightReload.request('r1', 'https://example.com/frames');
  inFlightReload.headers('r1', 'https://example.com/frames', 200);
  const inFlightNav = start(inFlightReload, { action: 'navigate', url: 'https://example.com/frames' });
  await inFlightReload.tick(400);
  assert.equal(inFlightNav.settled, false, 'unanswered main-frame request holds a settled reload');
  inFlightReload.headers('r2', 'https://example.com/frames', 200);
  inFlightReload.update({ status: 'loading' });
  inFlightReload.documentStart();
  inFlightReload.update({ status: 'complete' });
  await inFlightReload.tick(0);
  assert.equal(inFlightNav.settled, true);
  assert.deepEqual(await inFlightNav.result, { ok: true, url: 'https://example.com/frames' });
  inFlightReload.assertClean();

  // A different URL ignores the stale 'complete' of the old document, but accepts a
  // polled loading -> complete sequence.
  const polled = harness('https://example.com/start');
  const navigating = start(polled, { action: 'navigate', url: 'https://example.com/next' });
  await polled.tick(1000);
  assert.equal(navigating.settled, false, 'stale complete before loading must not count');
  polled.silentUpdate({ status: 'loading', url: 'https://example.com/next' });
  await polled.tick(200);
  polled.silentUpdate({ status: 'complete' });
  await polled.tick(200);
  assert.equal(navigating.settled, true);
  assert.deepEqual(await navigating.result, { ok: true, url: 'https://example.com/next' });
  polled.assertClean();

  // Transient about:blank completes are not the destination.
  const blank = harness('https://example.com/start', (h, call) => {
    h.update({ status: 'loading', url: 'about:blank' });
    h.update({ status: 'complete' });
    h.update({ status: 'loading', url: call.url });
  });
  const blanking = start(blank, { action: 'navigate', url: 'https://example.com/next' });
  await blank.tick(50);
  assert.equal(blanking.settled, false);
  blank.update({ status: 'complete' });
  await blank.tick(0);
  assert.equal(blanking.settled, true);
  assert.deepEqual(await blanking.result, { ok: true, url: 'https://example.com/next' });
  blank.assertClean();

  // A load that never completes is reported as timed out, not ok (and gets no snapshot).
  const stuck = harness('https://example.com/start', h => h.update({ status: 'loading' }));
  const hanging = start(stuck, {
    action: 'navigate', url: 'https://example.com/slow', expectTitle: 'Slow', includeSnapshot: true,
  });
  await stuck.tick(14999);
  assert.equal(hanging.settled, false);
  await stuck.tick(1);
  assert.equal(hanging.settled, true);
  assert.deepEqual(await hanging.result, {
    ok: false, timedOut: true, url: 'https://example.com/slow', title: 'Start',
    warning: 'Title "Start" does not contain expected "Slow" — possible redirect', redirected: true,
  });
  stuck.assertClean();

  // #605: a timed-out navigation says what it still waits for: the server's answer, or the page
  // after one (a redirect waits for an answer again). Nothing when no request was seen (above).
  const waitingCases = [
    ['response', h => h.request('r1', 'https://example.com/slow'), undefined],
    ['page', h => { h.request('r1', 'https://example.com/slow'); h.headers('r1', 'https://example.com/slow', 200); },
      '(HTTP 200)'],
    ['response', h => {
      h.request('r1', 'https://example.com/slow'); h.headers('r1', 'https://example.com/slow', 302);
      h.request('r1', 'https://example.com/after-redirect');
    }, undefined],
  ];
  for (const [waitingFor, requests, status] of waitingCases) {
    const waiting = harness('https://example.com/start', h => { h.update({ status: 'loading' }); requests(h); });
    const waitingNav = start(waiting, { action: 'navigate', url: 'https://example.com/slow' });
    await waiting.tick(15000);
    assert.equal(waitingNav.settled, true);
    const result = await waitingNav.result;
    assert.deepEqual({ ok: result.ok, timedOut: result.timedOut, waiting_for: result.waiting_for },
      { ok: false, timedOut: true, waiting_for: waitingFor });
    if (status) assert.ok(result.hint.includes(status), result.hint);
    else assert.ok(result.hint.includes('has not answered'), result.hint);
    waiting.assertClean();
  }
  // A request seen before the navigation began is not this navigation's.
  const earlier = harness('https://example.com/start', h => h.update({ status: 'loading' }));
  earlier.request('r0', 'https://example.com/start');
  const earlierNav = start(earlier, { action: 'navigate', url: 'https://example.com/slow' });
  await earlier.tick(15000);
  assert.deepEqual(await earlierNav.result, { ok: false, timedOut: true, url: 'https://example.com/slow' });
  earlier.assertClean();

  // #561: an image-heavy page parses its DOM long before it finishes loading. Its document started
  // after the navigation and can be read: ok with load_pending, once it has been parsed for
  // ACTION_LOAD_GRACE_MS (#601), not at the 15 s deadline.
  let heavyPage = ['https://example.com/start', 'complete'];
  const heavy = harness('https://example.com/start', h => h.update({ status: 'loading' }), () => heavyPage);
  const heavyNav = start(heavy, { action: 'navigate', url: 'https://example.com/heavy' });
  await heavy.tick(2000);
  heavy.documentStart();
  heavy.update({ url: 'https://example.com/heavy' });
  heavyPage = ['https://example.com/heavy', 'interactive'];
  await heavy.tick(400);
  assert.equal(heavyNav.settled, false, 'a parsed DOM gets a grace period for its load');
  await heavy.tick(600);
  assert.equal(heavyNav.settled, true, 'a parsed DOM ends the load wait after the grace period');
  assert.deepEqual(await heavyNav.result, { ok: true, url: 'https://example.com/heavy', load_pending: true });
  assert.equal(heavy.pageInfoRequests, 1, 'asked until parsed; the result uses that answer (#739)');
  heavy.assertClean();

  // A parsed page whose load completes within the grace period is loaded, with no flag.
  let quickPage = ['https://example.com/start', 'complete'];
  const quick = harness('https://example.com/start', h => h.update({ status: 'loading' }), () => quickPage);
  const quickNav = start(quick, { action: 'navigate', url: 'https://example.com/quick' });
  await quick.tick(200);
  quick.documentStart();
  quickPage = ['https://example.com/quick', 'interactive'];
  await quick.tick(300);
  quickPage = ['https://example.com/quick', 'complete'];
  quick.update({ status: 'complete', url: 'https://example.com/quick' });
  // #739: once a document has parsed, a 'complete' counts when it stands LATE_COMPLETE_MS later.
  await quick.tick(99);
  assert.equal(quickNav.settled, false, 'a parsed document\'s complete may be its late one');
  await quick.tick(1);
  assert.equal(quickNav.settled, true);
  assert.deepEqual(await quickNav.result, { ok: true, url: 'https://example.com/quick' });
  quick.assertClean();

  // #739: an app that boots after its DOM is parsed may not answer again for seconds. The grace
  // ends on the answer it gave, not on one asked for when it ends.
  let bootAnswers = 0;
  const booting = harness('https://example.com/start', h => h.update({ status: 'loading' }),
    () => bootAnswers++ ? new Promise(() => {}) : ['https://example.com/app', 'interactive']);
  const bootingNav = start(booting, { action: 'navigate', url: 'https://example.com/app' });
  await booting.tick(200);
  booting.documentStart();
  await booting.tick(1000);
  assert.equal(bootingNav.settled, true, 'a busy parsed page ends the wait after the grace');
  assert.deepEqual(await bootingNav.result, { ok: true, url: 'https://example.com/app', load_pending: true });
  booting.assertClean();

  // #739: a page that sends a new main-frame request after it parsed (a client-side redirect) is
  // replaced once that request is answered; the grace waits for the next document instead. Leaving
  // the parsed page, whose load is pending, ends that load with a late 'complete' (#561): not a load.
  for (const [label, next, ending] of [['redirect', 'https://example.com/routed', 200], ['no document', null, 204],
    ['failed request', null, 'failed']]) {
    let routedPage = ['https://example.com/redirecting', 'interactive'];
    const routed = harness('https://example.com/start', h => {
      h.update({ status: 'loading' });
      h.request('r1', 'https://example.com/redirecting');
      h.headers('r1', 'https://example.com/redirecting', 200);
    }, () => routedPage);
    const routedNav = start(routed, { action: 'navigate', url: 'https://example.com/redirecting' });
    await routed.tick(200);
    routed.documentStart();
    await routed.tick(400);
    routed.request('r2', next || 'https://example.com/elsewhere');
    routed.update({ status: 'complete' });
    await routed.tick(3000);
    assert.equal(routedNav.settled, false, `${label}: an unanswered request holds the grace`);
    if (ending === 'failed') routed.requestFailed('r2');
    else routed.headers('r2', next || 'https://example.com/elsewhere', ending);
    if (next) {
      await routed.tick(400);
      assert.equal(routedNav.settled, false, `${label}: the answered request's document is about to start`);
      routed.update({ status: 'loading' });
      await routed.tick(200);
      routed.documentStart();
      routedPage = [next, 'loading'];
      await routed.tick(1000);
      assert.equal(routedNav.settled, false, `${label}: the next document has not parsed`);
      routedPage = [next, 'interactive'];
      await routed.tick(400);
      assert.equal(routedNav.settled, false, `${label}: the grace restarts`);
    }
    // Without a next document the shown one is loaded: its late 'complete' stands.
    await routed.tick(next ? 400 : 800);
    assert.equal(routedNav.settled, true, label);
    assert.deepEqual(await routedNav.result, {
      ok: true, url: 'https://example.com/redirecting', ...(next ? { load_pending: true } : {}) });
    routed.assertClean();
  }

  // #812: a replacement triggered before the first 200 ms poll records lastParsed emits the
  // interim document's abort 'complete' immediately before the replacement's 'loading' and
  // request. It must not settle on the interim document.
  {
    let earlyPage = ['https://example.com/interim', 'interactive'];
    const early = harness('https://example.com/start', h => {
      h.update({ status: 'loading' });
      h.request('r1', 'https://example.com/interim');
      h.headers('r1', 'https://example.com/interim', 200);
    }, () => earlyPage);
    const earlyNav = start(early, { action: 'navigate', url: 'https://example.com/interim' });
    await early.tick(50);
    early.documentStart();
    await early.tick(50); // t=100, before the first 200 ms poll sets lastParsed
    early.update({ status: 'complete' });
    early.update({ status: 'loading' });
    early.request('r2', 'https://example.com/final');
    await early.tick(700);
    assert.equal(earlyNav.settled, false, 'early replacement abort complete must not settle on interim');
    early.headers('r2', 'https://example.com/final', 200);
    await early.tick(100);
    early.documentStart();
    earlyPage = ['https://example.com/final', 'interactive'];
    await early.tick(400);
    assert.equal(earlyNav.settled, false, 'grace runs on the replacement document');
    await early.tick(400);
    assert.equal(earlyNav.settled, true);
    assert.deepEqual(await earlyNav.result, { ok: true, url: 'https://example.com/interim', load_pending: true });
    early.assertClean();
  }

  // #812: a replacement triggered while pageState() is still in flight on the interim document
  // must not settle on either the abort 'complete' or the stale pageState() answer.
  {
    let resolveInterim = null;
    let finalReady = false;
    const inflight = harness('https://example.com/start', h => {
      h.update({ status: 'loading' });
      h.request('r1', 'https://example.com/interim');
      h.headers('r1', 'https://example.com/interim', 200);
    }, () => finalReady ? ['https://example.com/final', 'interactive']
      : new Promise(resolve => { resolveInterim = resolve; }));
    const inflightNav = start(inflight, { action: 'navigate', url: 'https://example.com/interim' });
    await inflight.tick(50);
    inflight.documentStart();
    await inflight.tick(150); // t=200: first poll calls pageState(), now in flight
    assert.ok(resolveInterim, 'first poll asked pageState');
    inflight.update({ status: 'complete' });
    inflight.update({ status: 'loading' });
    inflight.request('r2', 'https://example.com/final');
    resolveInterim(['https://example.com/interim', 'complete']);
    await inflight.tick(1000);
    assert.equal(inflightNav.settled, false, 'in-flight replacement holds wait past interim grace');
    inflight.headers('r2', 'https://example.com/final', 200);
    inflight.documentStart();
    finalReady = true;
    await inflight.tick(800);
    assert.equal(inflightNav.settled, true);
    assert.deepEqual(await inflightNav.result, { ok: true, url: 'https://example.com/interim', load_pending: true });
    inflight.assertClean();
  }

  // #812: a replacement load that starts right before the grace expires, before
  // webRequest.onBeforeRequest reaches the background page, must not finish with the interim page.
  {
    let laggedPage = ['https://example.com/interim', 'interactive'];
    const lagged = harness('https://example.com/start', h => {
      h.update({ status: 'loading' });
      h.request('r1', 'https://example.com/interim');
      h.headers('r1', 'https://example.com/interim', 200);
    }, () => laggedPage);
    const laggedNav = start(lagged, { action: 'navigate', url: 'https://example.com/interim' });
    await lagged.tick(50);
    lagged.documentStart();
    await lagged.tick(550); // t=600: parsed at t=200; next poll at t=800 would end the 500 ms grace
    lagged.update({ status: 'complete' });
    lagged.update({ status: 'loading' }); // new tabLoads entry before onBeforeRequest arrives
    await lagged.tick(200); // t=800: poll runs before r2 arrives
    assert.equal(laggedNav.settled, false, 'new tab load before onBeforeRequest holds the grace');
    lagged.request('r2', 'https://example.com/final');
    await lagged.tick(700);
    assert.equal(laggedNav.settled, false, 'unanswered replacement request continues holding wait');
    lagged.headers('r2', 'https://example.com/final', 200);
    lagged.documentStart();
    laggedPage = ['https://example.com/final', 'interactive'];
    await lagged.tick(800);
    assert.equal(laggedNav.settled, true);
    assert.deepEqual(await laggedNav.result, { ok: true, url: 'https://example.com/interim', load_pending: true });
    lagged.assertClean();
  }

  // #812: a poll that runs after the replacement headers arrive, while tab.status is 'loading'
  // and before the new document starts, must not re-parse the interim document as the replacement.
  {
    let gapPage = ['https://example.com/interim', 'interactive'];
    const gap = harness('https://example.com/start', h => {
      h.update({ status: 'loading' });
      h.request('r1', 'https://example.com/interim');
      h.headers('r1', 'https://example.com/interim', 200);
    }, () => gapPage);
    const gapNav = start(gap, { action: 'navigate', url: 'https://example.com/interim' });
    await gap.tick(50);
    gap.documentStart();
    await gap.tick(250); // t=300: interim parsed at t=200
    assert.equal(gap.pageInfoRequests, 1);
    gap.update({ status: 'complete' });
    gap.update({ status: 'loading' });
    gap.request('r2', 'https://example.com/final');
    await gap.tick(700); // t=1000
    gap.headers('r2', 'https://example.com/final', 200);
    await gap.tick(300); // t=1300: poll at t=1200 lands between headers and new documentStart
    assert.equal(gap.pageInfoRequests, 1, 'interim document is not re-polled while replacement document starts');
    assert.equal(gapNav.settled, false);
    gap.documentStart();
    gapPage = ['https://example.com/final', 'interactive'];
    await gap.tick(800);
    assert.equal(gapNav.settled, true);
    assert.equal(gap.pageInfoRequests, 2, 'final document was polled once it started');
    gap.assertClean();
  }

  // #812: if an in-flight replacement request never answers before the 15 s deadline, navigate
  // times out waiting for the response instead of falling back to the interim document.
  {
    const stalled = harness('https://example.com/start', h => {
      h.update({ status: 'loading' });
      h.request('r1', 'https://example.com/interim');
      h.headers('r1', 'https://example.com/interim', 200);
    }, () => ['https://example.com/interim', 'interactive']);
    const stalledNav = start(stalled, { action: 'navigate', url: 'https://example.com/interim' });
    await stalled.tick(50);
    stalled.documentStart();
    await stalled.tick(250);
    stalled.update({ status: 'complete' });
    stalled.update({ status: 'loading' });
    stalled.request('r2', 'https://example.com/unanswered-final');
    await stalled.tick(14700);
    assert.equal(stalledNav.settled, true);
    const res = await stalledNav.result;
    assert.deepEqual({ ok: res.ok, timedOut: res.timedOut, waiting_for: res.waiting_for },
      { ok: false, timedOut: true, waiting_for: 'response' });
    stalled.assertClean();
  }

  // #812: an early replacement (before the first 200 ms poll sets lastParsed) whose headers
  // arrive before the replacement's documentStart must not poll the dying interim document during
  // the gap — whether the replacement responds quickly or after ACTION_LOAD_GRACE_MS — and without
  // setting lastParsed so an immediate final 'complete' still resolves right away.
  for (const [label, responseDelay, completeDirectly] of [
    ['fast response', 50, false],
    ['slow response', 700, false],
    ['direct complete without lastParsed', 50, true],
  ]) {
    let earlyGapPage = ['https://example.com/interim', 'interactive'];
    const earlyGap = harness('https://example.com/start', h => {
      h.update({ status: 'loading' });
      h.request('r1', 'https://example.com/interim');
      h.headers('r1', 'https://example.com/interim', 200);
    }, () => earlyGapPage);
    const earlyGapNav = start(earlyGap, { action: 'navigate', url: 'https://example.com/interim' });
    await earlyGap.tick(50);
    earlyGap.documentStart();
    await earlyGap.tick(50); // t=100: before the first 200 ms poll sets lastParsed
    earlyGap.update({ status: 'complete' });
    earlyGap.update({ status: 'loading' });
    earlyGap.request('r2', 'https://example.com/final');
    await earlyGap.tick(responseDelay);
    earlyGap.headers('r2', 'https://example.com/final', 200);
    await earlyGap.tick(250); // poll lands between onHeadersReceived and /final's documentStart
    assert.equal(earlyGap.pageInfoRequests, 0, `${label}: dying interim document must not be polled during gap`);
    assert.equal(earlyGapNav.settled, false, `${label}: wait stays open until /final starts`);
    earlyGap.documentStart();
    earlyGapPage = ['https://example.com/final', 'interactive'];
    if (completeDirectly) {
      earlyGap.update({ status: 'complete' });
      await earlyGap.tick(0);
      assert.equal(earlyGapNav.settled, true, `${label}: final complete resolves immediately without LATE_COMPLETE_MS`);
      assert.deepEqual(await earlyGapNav.result, { ok: true, url: 'https://example.com/interim' });
    } else {
      await earlyGap.tick(800);
      assert.equal(earlyGapNav.settled, true, `${label}: resolves after /final parses`);
      assert.equal(earlyGap.pageInfoRequests, 1, `${label}: only /final was polled`);
      assert.deepEqual(await earlyGapNav.result, { ok: true, url: 'https://example.com/interim', load_pending: true });
    }
    earlyGap.assertClean();
  }

  // #812: a main-frame request that completes via webRequest.onCompleted without firing
  // onHeadersReceived still marks the request answered so the wait does not stall for 15 s.
  {
    const completedOnly = harness('https://example.com/start', h => {
      h.update({ status: 'loading' });
      h.request('r1', 'https://example.com/cached');
    });
    const completedNav = start(completedOnly, { action: 'navigate', url: 'https://example.com/cached' });
    await completedOnly.tick(50);
    completedOnly.completed('r1', 'https://example.com/cached', 200);
    completedOnly.documentStart();
    completedOnly.update({ status: 'complete' });
    await completedOnly.tick(0);
    assert.equal(completedNav.settled, true, 'onCompleted without onHeadersReceived must not stall awaitingMainFrameResponse');
    assert.deepEqual(await completedNav.result, { ok: true, url: 'https://example.com/cached' });
    completedOnly.assertClean();
  }

  // The document being navigated away from answers until the new one starts: its parsed DOM is
  // not the destination's. A frame's content script starting in it is not a new document either.
  for (const readyState of ['interactive', 'complete']) {
    const old = harness('https://example.com/start', h => h.update({ status: 'loading' }),
      () => ['https://example.com/start', readyState]);
    const oldNav = start(old, { action: 'navigate', url: 'https://example.com/unanswered' });
    await old.tick(2000);
    old.documentStart(3);
    await old.tick(13000);
    assert.equal(oldNav.settled, true);
    assert.deepEqual(await oldNav.result, { ok: false, timedOut: true, url: 'https://example.com/unanswered' });
    assert.equal(old.pageInfoRequests, 0, 'the old document is not asked');
    old.assertClean();
  }

  // A new document whose DOM is not parsed by the deadline (a blocking script, a stalled response
  // body) cannot be read yet: still a timeout.
  const parsing = harness('https://example.com/start', h => h.update({ status: 'loading' }),
    () => ['https://example.com/blocked', 'loading']);
  const parsingNav = start(parsing, { action: 'navigate', url: 'https://example.com/blocked' });
  await parsing.tick(2000);
  parsing.documentStart();
  parsing.update({ url: 'https://example.com/blocked' });
  await parsing.tick(13000);
  assert.equal(parsingNav.settled, true);
  assert.deepEqual(await parsingNav.result, { ok: false, timedOut: true, url: 'https://example.com/blocked' });
  parsing.assertClean();

  const failing = harness('https://example.com/start', () => { throw new Error('Illegal URL'); });
  const failed = start(failing, { action: 'navigate', url: 'https://example.com/next' });
  await failing.tick(0);
  assert.equal(failed.settled, true);
  assert.deepEqual(await failed.result, { error: 'Illegal URL' });
  failing.assertClean();

  // #360: while Zen's first-run welcome screen hides the tab area, the tab's url stays about:blank
  // after the load; the navigation counts once the page itself reports it loaded.
  let shown = ['about:blank', 'complete'];
  const stale = harness('about:blank', h => h.update({ status: 'loading' }), () => shown);
  const staleNav = start(stale, { action: 'navigate', url: 'https://example.com/user', timeout: 3000 });
  await stale.tick(200);
  stale.update({ status: 'complete', title: 'user' });
  await stale.tick(400);
  assert.equal(staleNav.settled, false, 'the page still reports about:blank');
  shown = ['https://example.com/user', 'complete'];
  await stale.tick(200);
  assert.equal(staleNav.settled, true);
  assert.deepEqual(await staleNav.result, { ok: true, url: 'https://example.com/user' });
  stale.assertClean();

  // A page that does not answer is asked once at a time, not once per poll.
  const silent = harness('about:blank', h => h.update({ status: 'loading' }), () => new Promise(() => {}));
  const silentNav = start(silent, { action: 'navigate', url: 'https://example.com/user' });
  await silent.tick(0);
  silent.update({ status: 'complete' });
  await silent.tick(1000);
  assert.equal(silentNav.settled, false);
  assert.equal(silent.pageInfoRequests, 2, 'polls at 200 and 800 ms; the first waits 500 ms for its answer');
  await silent.tick(14000);
  assert.equal(silentNav.settled, false, 'the timeout asks the page once more');
  await silent.tick(PAGE_URL_TIMEOUT_MS); // that request's and the last poll's own bound
  assert.equal(silentNav.settled, true);
  assertStalled(await silentNav.result, 'https://example.com/user');
  silent.assertClean();

  // #366: after an on-disk browser update, an old process's blank tab ignores navigation too:
  // complete/about:blank, no loading event, no content-script receiver.
  const inert = harness('about:blank');
  const inertNav = start(inert, { action: 'navigate', url: 'https://example.com/inert' });
  await inert.tick(14999);
  assert.equal(inertNav.settled, false, 'allow the load time before diagnosing');
  await inert.tick(1);
  assert.equal(inertNav.settled, true);
  assertStalled(await inertNav.result, 'https://example.com/inert');
  assert.deepEqual(inert.calls, [{ method: 'update', id: 7, url: 'https://example.com/inert' }],
    'navigated once, no retry');
  inert.assertClean();

  console.log('navigate_wait: all tests passed');
}

main().catch(error => { console.error(error); process.exitCode = 1; });
