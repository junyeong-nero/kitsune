// #717: the background page keeps the terminal sign-ins the bridge lists, for the toolbar popup: it
// shows the pending ones, counts them on the badge, drops one when it expires, and tells the bridge
// when the user declines one.
// Run with: node tests/sign_in_popup.cjs (no browser or npm dependencies).
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { harness } = require('./shared_browser.cjs');

// The harness clock starts at 1000.
const REQUEST = { code: 'abcd-efgh', origin: 'https://shop.example', client: 'claude-4821', tabId: 5, expires: 301000 };

function connected(h) {
  const badges = [], sent = [];
  h.browser.browserAction = { setBadgeText: ({ text }) => badges.push(text) };
  h.context.testSent = sent;
  vm.runInContext('ws = { readyState: WebSocket.OPEN, send: data => testSent.push(data) }', h.context);
  return { badges, sent, list: () => h.popup({ action: 'signIns' }) };
}

async function testThePopupListsPendingSignIns() {
  const h = harness();
  const { badges, list } = connected(h);
  assert.deepEqual(await list(), []);
  h.context.setSignInRequests([REQUEST, { ...REQUEST, code: 'gone-gone', expires: 900 }]);
  assert.deepEqual(await list(), [REQUEST], 'an expired request is not shown');
  assert.equal(badges.at(-1), '1');
  // Only the popup may ask: a page's content script gets no answer.
  assert.equal(await h.popup({ action: 'signIns' }, { id: h.browser.runtime.id, tab: { id: 1 },
    url: 'https://shop.example/' }), undefined);
  // The bridge sends nothing when a request expires: the card and the badge go by the clock.
  await h.tick(299000);
  assert.deepEqual(await list(), [REQUEST]);
  await h.tick(2000);
  assert.deepEqual(await list(), []);
  assert.equal(badges.at(-1), '');
  // Anything but a list from the bridge is no request.
  h.context.setSignInRequests(null);
  assert.deepEqual(await list(), []);
}

async function testDecliningTellsTheBridge() {
  const h = harness();
  const { badges, sent, list } = connected(h);
  const other = { ...REQUEST, code: 'wxyz-2345', origin: 'https://bank.example' };
  h.context.setSignInRequests([REQUEST, other]);
  assert.equal(badges.at(-1), '2');
  assert.deepEqual(await h.popup({ action: 'signInDecline', code: 'abcd-efgh' }), { ok: true });
  assert.deepEqual(sent.map(data => JSON.parse(data)), [{ type: 'signInDecline', code: 'abcd-efgh' }]);
  assert.deepEqual(await list(), [other]);
  assert.equal(badges.at(-1), '1');
  // A code the popup does not show declines nothing.
  for (const code of ['abcd-efgh', 'nope-nope', undefined]) {
    assert.deepEqual(await h.popup({ action: 'signInDecline', code }), { ok: false });
  }
  assert.equal(sent.length, 1);
  // A disconnected bridge's requests are gone with it.
  h.disconnect();
  assert.deepEqual(await list(), []);
  assert.equal(badges.at(-1), '');
}

(async () => {
  await testThePopupListsPendingSignIns();
  await testDecliningTellsTheBridge();
  console.log('sign_in_popup: ok');
})().catch(error => { console.error(error); process.exit(1); });
