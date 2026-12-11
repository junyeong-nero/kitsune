// #745: the bridge sends the user's navigation domains; the background page cancels a top-level
// http(s) load outside them in an agent tab and reports it to the next command on that tab.
// Run with: node tests/navigation_domains.cjs (no browser or npm dependencies).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { harness } = require('./shared_browser.cjs');

const DOMAINS = { type: 'navigationDomains', allowedDomains: ['example.com'], deniedDomains: ['bank.example.com'],
  viewPage: 'http://127.0.0.1:47651/view' };

// A harness whose browser has blocking webRequest; the bridge message arrives over the WebSocket.
function limited(domains = DOMAINS) {
  const h = harness({ userTabsWritable: false });
  vm.runInContext(fs.readFileSync('extension/background/history.js', 'utf8'), h.context);
  const listeners = new Map();
  h.browser.webRequest = { onBeforeRequest: {
    addListener: (fn, filter, extra) => listeners.set(fn, { filter, extra }),
    removeListener: fn => listeners.delete(fn),
    hasListener: fn => listeners.has(fn),
  } };
  h.listeners = listeners;
  h.bridgeSends = message => {
    h.context.testMessage = JSON.stringify(message);
    return vm.runInContext('ws.onmessage({ data: testMessage })', h.context);
  };
  // What the browser's blocking listener answers for a main-frame request in tabId.
  h.request = (tabId, url) => JSON.parse(JSON.stringify(
    [...listeners.keys()].map(fn => fn({ tabId, url, type: 'main_frame' }))[0]));
  return h.bridgeSends(domains).then(() => h);
}

async function testTheListenerFollowsTheLists() {
  const h = await limited();
  assert.equal(h.listeners.size, 1);
  const [{ filter, extra }] = h.listeners.values();
  assert.deepEqual([JSON.parse(JSON.stringify(filter)), [...extra]],
    [{ urls: ['<all_urls>'], types: ['main_frame'] }, ['blocking']]);
  await h.bridgeSends({ ...DOMAINS, allowedDomains: ['docs.example.com'] });
  assert.equal(h.listeners.size, 1, 'one listener');
  // No lists: no blocking listener on any load.
  await h.bridgeSends({ type: 'navigationDomains', allowedDomains: [], deniedDomains: [] });
  assert.equal(h.listeners.size, 0);
  // Without blocking webRequest (the Chrome build) nothing throws.
  delete h.browser.webRequest;
  await h.bridgeSends(DOMAINS);
}

async function testOnlyAgentTabsHttpLoadsOutsideTheListsAreCancelled() {
  const h = await limited();
  const agent = (await h.send({ action: 'newTab', url: 'https://example.com/' })).tabId;
  for (const [url, cancel] of [
    ['https://example.com/a', false], ['http://docs.EXAMPLE.com:8080/', false], ['https://example.com./', false],
    ['https://other.test/', true], ['https://notexample.com/', true], ['https://bank.example.com/', true],
    ['https://login.bank.example.com./', true], ['about:blank', false], ['data:text/html,x', false],
    ['moz-extension://kitsune-test/page.html', false],
    // The bridge's page for a bare image URL goes by the image's URL.
    ['http://127.0.0.1:47651/view?src=https%3A%2F%2Fexample.com%2Fcat.png', false],
    ['http://127.0.0.1:47651/view?src=https%3A%2F%2Fother.test%2Fcat.png', true],
    ['http://127.0.0.1:47651/api/status', true],
  ]) {
    assert.deepEqual(h.request(agent, url), cancel ? { cancel: true } : {}, url);
  }
  // The user's tab and requests outside tabs load freely.
  assert.deepEqual(h.request(1, 'https://other.test/'), {});
  assert.deepEqual(h.request(-1, 'https://other.test/'), {});
}

async function testACancelledLoadIsReportedOnceByTheNextCommand() {
  // During the command (a click on a link): the command's error.
  const h = await limited();
  const agent = (await h.send({ action: 'newTab', url: 'https://example.com/' })).tabId;
  const clicked = [];
  h.browser.tabs.sendMessage = (original => async (id, msg) => {
    if (msg.action === 'click') { clicked.push(id); h.request(id, 'https://other.test/?token=ghp_abcdefghijklmnopqrstuvwxyz0123456789'); }
    return original(id, msg);
  })(h.browser.tabs.sendMessage);
  const result = await h.send({ action: 'click', tabId: agent, selector: 'a' });
  assert.deepEqual(clicked, [agent]);
  assert.equal(result.code, 'domain_not_allowed');
  assert.equal(result.retryable, false);
  assert.match(result.error, /^The tab's navigation to https:\/\/other\.test\/\?token=\[redacted\] was blocked/);
  assert.deepEqual(result.state, { tabId: agent, url: 'https://other.test/?token=[redacted]',
    allowedDomains: ['example.com'], deniedDomains: ['bank.example.com'] });
  assert.match(result.hint, /KITSUNE_ALLOWED_DOMAINS, KITSUNE_DENIED_DOMAINS/);
  assert.equal((await h.send({ action: 'getPageInfo', tabId: agent })).code, undefined, 'reported once');

  // After the command (a page's own redirect later): a warning on the next command's result.
  h.request(agent, 'https://bank.example.com/');
  await h.tick(10);
  // The bridge's own commands leave it for the agent's.
  await h.send({ action: 'keepAlive', tabId: agent });
  const next = await h.send({ action: 'getPageInfo', tabId: agent });
  assert.equal(next.error, undefined);
  assert.equal(next.warning.code, 'domain_not_allowed');
  assert.equal(next.warning.state.url, 'https://bank.example.com/');
  assert.equal((await h.send({ action: 'getPageInfo', tabId: agent })).warning, undefined, 'reported once');
}

async function testExplicitUrlsAreRefusedBeforeTheirTabExists() {
  const h = await limited();
  // The browser's URL parser decides: this one goes to other.test.
  for (const [action, url] of [['newTab', 'https://other.test/'], ['newTab', 'http://other.test\\@example.com/'],
    ['createWindow', ['https://example.com/', 'https://bank.example.com/']]]) {
    const result = await h.send({ action, url });
    assert.equal(result.code, 'domain_not_allowed', JSON.stringify(url));
    assert.equal(result.state.tabId, undefined);
  }
  assert.deepEqual(h.calls.filter(([name]) => ['tabs.create', 'windows.create'].includes(name)), [], 'nothing opened');
  // A navigation, also of the user's tab a writable client may navigate (blockNavigation skips user tabs).
  for (const tabId of [(await h.send({ action: 'newTab', url: 'https://docs.example.com/' })).tabId, 1]) {
    const result = await h.send({ action: 'navigate', tabId, url: 'http://other.test\\@example.com/', userTabsWritable: true });
    assert.equal(result.code, 'domain_not_allowed', `navigate tab ${tabId}`);
  }
  assert.deepEqual(h.calls.filter(([name, , props]) => name === 'tabs.update' && props?.url), [], 'nothing navigated');
  // A duplicate of a tab on an excluded site, the user's too: the copy would load before it is the agent's.
  h.tabs[1].url = 'https://bank.example.com/account';
  const duplicate = await h.send({ action: 'duplicateTab', tabId: 1 });
  assert.equal(duplicate.code, 'domain_not_allowed');
  assert.equal(duplicate.state.url, 'https://bank.example.com/account');
  assert.deepEqual(h.calls.filter(([name]) => name === 'tabs.duplicate'), [], 'nothing duplicated');
}

async function testAHistoryStepToAnExcludedPageIsUndone() {
  // A step the page cache serves sends no request, so blockNavigation never sees it. tabs.goBack
  // resolves before the tab shows the entry, as in Firefox: the tab changes 300 ms later.
  const h = await limited();
  const agent = (await h.send({ action: 'newTab', url: 'https://example.com/' })).tabId;
  const steps = [];
  const step = (name, url) => async id => {
    steps.push(name);
    h.context.setTimeout(() => { h.tabs[id].url = url; }, 300);
  };
  const go = async command => { const pending = h.send(command); await h.tick(3000); return pending; };
  h.browser.tabs.goBack = step('back', 'https://other.test/cached');
  h.browser.tabs.goForward = step('forward', 'https://example.com/');
  const result = await go({ action: 'goBack', tabId: agent });
  assert.equal(result.code, 'domain_not_allowed');
  assert.equal(result.state.url, 'https://other.test/cached');
  assert.deepEqual(steps, ['back', 'forward']);
  assert.equal(h.tabs[agent].url, 'https://example.com/');
  assert.equal((await h.send({ action: 'getPageInfo', tabId: agent })).warning, undefined, 'reported once');
  // An allowed step stays.
  h.browser.tabs.goBack = step('back', 'https://docs.example.com/');
  assert.equal((await go({ action: 'goBack', tabId: agent })).ok, true);
  assert.deepEqual(steps, ['back', 'forward', 'back']);
  assert.equal(h.tabs[agent].url, 'https://docs.example.com/');
}

async function testWithoutListsAHistoryStepDoesNotWait() {
  // No lists: a step that leaves the URL as it was (no entry to go to) returns without the 2 s wait.
  const h = await limited({ ...DOMAINS, allowedDomains: [], deniedDomains: [] });
  const agent = (await h.send({ action: 'newTab', url: 'https://example.com/' })).tabId;
  let steps = 0;
  h.browser.tabs.goBack = async () => { steps += 1; };
  const pending = h.send({ action: 'goBack', tabId: agent });
  let settled = false;
  pending.then(() => { settled = true; });
  await h.tick(100);
  assert.equal(settled, true, 'answered before the history-step wait');
  assert.equal((await pending).ok, true);
  assert.equal(steps, 1);
}

async function testAReadKeepsItsResultWhenALoadIsCancelledMeanwhile() {
  const h = await limited();
  const agent = (await h.send({ action: 'newTab', url: 'https://example.com/' })).tabId;
  h.browser.tabs.sendMessage = (original => async (id, msg) => {
    if (msg.action === 'getSnapshot') h.request(id, 'https://other.test/bounce');
    return msg.action === 'getSnapshot' ? { snapshot: '- heading "Shop"' } : original(id, msg);
  })(h.browser.tabs.sendMessage);
  const result = await h.send({ action: 'getSnapshot', tabId: agent });
  assert.equal(result.error, undefined);
  assert.equal(result.snapshot, '- heading "Shop"');
  assert.equal(result.warning.code, 'domain_not_allowed');
  assert.equal(result.warning.state.url, 'https://other.test/bounce');
}

async function testAHandedOverTabIsLimitedUntilTheUserTakesItBack() {
  const h = await limited();
  const who = { ownerId: 'owner', sessionId: 'session', clientName: 'Client' };
  await h.send({ action: 'openHandoffSession', ...who });
  const pending = h.send({ action: 'requestTab', ...who, tabId: 1, reason: 'Compare prices' });
  await h.tick(0);
  const [prompt] = (await h.popup({ action: 'handoffs' })).requests;
  await h.popup({ action: 'handoffDecision', id: prompt.id, decision: 'approve' });
  assert.equal((await pending).ok, true);
  assert.deepEqual(h.request(1, 'https://other.test/'), { cancel: true });
  await h.popup({ action: 'takeBackHandoff', tabId: 1 });
  assert.deepEqual(h.request(1, 'https://other.test/'), {}, 'the user\'s again');
}

(async () => {
  await testTheListenerFollowsTheLists();
  await testAHandedOverTabIsLimitedUntilTheUserTakesItBack();
  await testExplicitUrlsAreRefusedBeforeTheirTabExists();
  await testAHistoryStepToAnExcludedPageIsUndone();
  await testWithoutListsAHistoryStepDoesNotWait();
  await testAReadKeepsItsResultWhenALoadIsCancelledMeanwhile();
  await testOnlyAgentTabsHttpLoadsOutsideTheListsAreCancelled();
  await testACancelledLoadIsReportedOnceByTheNextCommand();
  console.log('navigation_domains: ok');
})().catch(error => { console.error(error); process.exit(1); });
