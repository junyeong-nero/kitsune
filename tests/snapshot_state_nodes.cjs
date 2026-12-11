// Run with: node tests/snapshot_state_nodes.cjs (no browser or npm dependencies).
// Issue #699: a snapshot without text lines (text=false, tab.snapshot()'s default) still lists
// the nodes that carry state, an <output> and role=status / alert / log, with their text, so a
// value a page shows only as text is in it. The page follows the benchmark's `shadow` task.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

class MouseEvent extends Event {
  constructor(type, init = {}) {
    super(type, init);
    Object.assign(this, { clientX: init.clientX, clientY: init.clientY, button: init.button || 0 });
  }
}

const BLOCK_TAGS = new Set(['DIV', 'P', 'LI']);
class Element extends EventTarget {
  constructor(tagName, attrs = {}, nodes = [], props = {}) {
    super();
    Object.assign(this, { tagName, attrs, nodeType: 1, childNodes: [], parentElement: null,
      isContentEditable: false, onclick: null }, props);
    this.setText(...nodes);
  }
  setText(...nodes) {
    this.childNodes = nodes.map(node => typeof node === 'string' ? { nodeType: 3, textContent: node } : node);
    for (const child of this.childNodes) child.parentElement = this;
  }
  get children() { return this.childNodes.filter(node => node.nodeType === 1); }
  get textContent() { return this.childNodes.map(node => node.textContent).join(''); }
  // As a browser renders it: a block child's text is on its own line.
  get innerText() {
    return this.childNodes.map(node => node.nodeType === 3 ? node.textContent
      : BLOCK_TAGS.has(node.tagName) ? `\n${node.innerText}\n` : node.innerText).join('');
  }
  // An <output>'s value is its text.
  get value() { return this.tagName === 'OUTPUT' ? this.textContent : this.attrs.value; }
  get type() { return this.tagName === 'OUTPUT' ? 'output' : this.attrs.type; }
  get isConnected() {
    for (let el = this; el; el = el.parentElement) if (el === document.body) return true;
    return false;
  }
  remove() {
    const siblings = this.parentElement.childNodes;
    siblings.splice(siblings.indexOf(this), 1);
    this.parentElement = null;
  }
  getAttribute(key) { return this.attrs[key] ?? null; }
  hasAttribute(key) { return key in this.attrs; }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  removeAttribute(key) { delete this.attrs[key]; }
  get id() { return this.attrs.id || ''; }
  get hidden() { return this.hasAttribute('hidden'); }
  matches() { return false; }
  closest() { return null; }
  contains(other) {
    for (let el = other; el; el = el.parentElement) if (el === this) return true;
    return false;
  }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  getClientRects() {
    for (let el = this; el; el = el.parentElement) if (el.hidden) return [];
    return [{}];
  }
  getBoundingClientRect() { return { x: 0, y: 0, width: 100, height: 30 }; }
  scrollIntoView() {}
  focus() {}
  click() {}
}
const h = (tagName, attrs, ...nodes) => new Element(tagName, attrs, nodes);
const button = (label, onClick = () => {}) => {
  const el = h('BUTTON', { type: 'button' }, label);
  el.addEventListener('click', onClick);
  return el;
};

const ANNUAL = 'Team, annual ($120/yr)';
// The issue's page: the chosen plan is shown only in an <output>.
const chosen = h('OUTPUT', { id: 'chosen' }, 'none');
const plans = h('DIV', {}, button('Team, monthly ($12/mo)'), button(ANNUAL, () => chosen.setText(ANNUAL)));
const form = h('FORM', {}, h('P', {}, 'Selected: ', chosen), button('Subscribe'));
// State by role, with its text in block children.
const alert = h('DIV', { role: 'alert' }, h('P', {}, 'Card declined.'), h('P', {}, 'Try another card.'));
// A log longer than a name keeps its end, where its newest entries are, and is marked as cut.
const entries = Array.from({ length: 30 }, (_, i) => `09:${String(i).padStart(2, '0')} synced`).join(' ');
const log = h('DIV', { role: 'log' }, entries);
// A labelled state node still shows its text.
const cart = h('DIV', { role: 'status', 'aria-label': 'Cart' }, '3 items');
// No text, no line; neither for hidden or aria-hidden ones.
const quiet = [h('DIV', { role: 'status' }), h('OUTPUT', {}, '  '), h('DIV', { role: 'alert', hidden: '' }, 'Hidden alert'),
  h('DIV', { role: 'alert', 'aria-hidden': 'true' }, 'Unannounced alert')];
// Listed once: a state node whose text is in the name of a line it is under (another state node,
// a control or a heading).
const nested = h('DIV', { role: 'alert' }, 'Saved as ', h('OUTPUT', {}, 'draft-7'));
const badge = h('BUTTON', { type: 'button' }, 'Inbox ', h('SPAN', { role: 'status' }, '2 unread'));
const heading = h('H2', {}, 'Build ', h('OUTPUT', {}, 'passing'));
// Listed under a line whose name does not hold its text: a focusable dialog or a button named by
// its aria-label, and a state node whose name is cut before it.
const dialog = h('DIV', { role: 'dialog', tabindex: '-1', 'aria-label': 'Payment' },
  h('DIV', { role: 'alert' }, 'Card expired.'), button('Pay'));
const bell = h('BUTTON', { type: 'button', 'aria-label': 'Notifications' }, h('SPAN', { role: 'status' }, '3 new'));
const report = 'Import finished with warnings. '.repeat(6);
const summary = h('DIV', { role: 'status' }, report, h('SPAN', { role: 'alert' }, '2 rows skipped'));
const document = { body: h('BODY', {}, h('H1', {}, 'Shadow'), plans, form, alert, log, cart, ...quiet, nested, badge, heading, dialog, bell, summary),
  title: 'shadow', getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] };

let listener;
const content = vm.createContext({
  console, URL, crypto: webcrypto, CSS: { escape: x => x }, setTimeout, queueMicrotask,
  Event, MouseEvent, navigator: { platform: 'Linux x86_64' },
  HTMLInputElement: class {}, HTMLTextAreaElement: class {},
  location: { href: 'https://fixtures.test/shadow' },
  window: { getComputedStyle: () => ({ display: 'block', visibility: 'visible', getPropertyValue: () => '' }) },
  document,
  browser: { runtime: { onMessage: { addListener: fn => { listener = fn; } },
    sendMessage: () => Promise.resolve(null) } },
});
vm.runInContext(fs.readFileSync('extension/content/content.js', 'utf8'), content);

// The background's command path and public short refs, in front of that page.
const source = fs.readFileSync('extension/background/background.js', 'utf8');
const background = vm.createContext({
  console, URL, Map, Set, Promise, setTimeout, clearTimeout,
  browser: { storage: { local: { get: async () => ({}), set: async () => {} } },
    tabs: { sendMessage: async (tabId, msg) => new Promise(resolve => listener(msg, {}, resolve)) } },
  getActiveTabId: async () => 1,
  tabState: async tabId => ({ tabId, status: 'complete', url: 'https://fixtures.test/shadow' }),
  isRestrictedUrl: () => false, ensureContentScript: async () => {},
  withTabState: async (tabId, response) => ({ ...response, state: { ...response.state, tabId } }),
  tabsCreated: 0, openedTabs: [], actionStarts: new Map(), tabLoads: new Map(), mainFrameStatus: new Map(),
  tabDocuments: new Map(),
  userActiveError: async () => null, guardedTabId: async () => null, touchStart() {}, touchEnd() {},
  watchDownloads: async () => null,
});
vm.runInContext(fs.readFileSync('extension/background/history.js', 'utf8'), background);
vm.runInContext(source.slice(source.indexOf('const POST_SNAPSHOT_ACTIONS'), source.indexOf('async function dispatchCommand')), background);
background.tabWriteError = async () => null; // Permission policy is tested in user_tabs_read_only.cjs.
background.handoffs = new Map();
background.handoffTransportEpoch = 0;
vm.runInContext(source.slice(source.indexOf('const MISSING_CONTENT_RECEIVER'), source.indexOf('async function getActiveTabId')), background);
background.dispatchCommand = params => background.forwardToContent(params.action, params);
const command = params => background.handleCommand({ tabId: 1, ...params })
  .then(result => JSON.parse(JSON.stringify(result)));
// tab.snapshot() sends text: false.
const snapshot = async (params = { text: false }) => (await command({ action: 'getSnapshot', ...params })).snapshot;
const refOf = (snapshot, label) => {
  const line = snapshot.split('\n').find(line => line.includes(label));
  assert.ok(line, `${label} in\n${snapshot}`);
  return line.match(/\[ref=(e\d+)\]/)[1];
};
const count = (snapshot, text) => snapshot.split(text).length - 1;

(async () => {
  // 1. The default snapshot lists each state node as a role line with its text and a ref.
  const page = await snapshot();
  assert.equal(page, [
    '- heading "Shadow" [ref=e0] [level=1]',
    '- button "Team, monthly ($12/mo)" [ref=e1]',
    `- button "${ANNUAL}" [ref=e2]`,
    '- form "" [ref=e3]',
    // An <output> is a status. Its value is its text, so no [value=...] repeats it.
    '  - status "none" [ref=e4]',
    '  - button "Subscribe" [ref=e5]',
    // Block children's text is joined with a space, as in a name (#679).
    '- alert "Card declined. Try another card." [ref=e6]',
    `- log "…${entries.slice(-160)}" [ref=e7]`,
    '- status "3 items" [ref=e8]',
    '- alert "Saved as draft-7" [ref=e9]',
    '- button "Inbox 2 unread" [ref=e10]',
    '- heading "Build passing" [ref=e11] [level=2]',
    '- dialog "Payment" [ref=e12]',
    '  - alert "Card expired." [ref=e13]',
    '  - button "Pay" [ref=e14]',
    '- button "Notifications" [ref=e15]',
    '  - status "3 new" [ref=e16]',
    // The first 160 characters, marked as cut.
    `- status "${report.slice(0, 160)}…" [ref=e17]`,
    '  - alert "2 rows skipped" [ref=e18]',
  ].join('\n'));
  assert.ok(entries.length > 160 && !/^\s/.test(entries.slice(-160)) && report.length > 160);

  // 2. The issue: the click's result shows the chosen plan as text, and the default snapshot
  // after it shows the same text on the same line and ref as before.
  const clicked = await command({ action: 'click', selector: refOf(page, `button "${ANNUAL}"`) });
  assert.equal(clicked.snapshot_delta, true);
  assert.match(clicked.snapshot, new RegExp(`- text "${ANNUAL.replace(/[$()]/g, '\\$&')}"`), clicked.snapshot);
  // The state line of the snapshot before is not reported as removed.
  assert.doesNotMatch(clicked.snapshot, /removed/, clicked.snapshot);
  const after = await snapshot();
  assert.equal(after, page.replace('status "none"', `status "${ANNUAL}"`));
  assert.equal(refOf(after, `status "${ANNUAL}"`), refOf(page, 'status "none"'));

  // 3. A snapshot with text lines is as before: the state's text is its text line, once, and
  // no status, alert or log line repeats it.
  for (const readable of [await snapshot({ text: true }), await snapshot({})]) {
    assert.equal(count(readable, ANNUAL), 2, readable); // The button's name and the output's text.
    assert.match(readable, /\n  - text "Selected:"\n  - text "Team, annual \(\$120\/yr\)"\n/);
    assert.doesNotMatch(readable, /- (status|alert|log) "/);
    assert.equal(count(readable, 'Card declined.'), 1, readable);
    assert.equal(count(readable, 'draft-7'), 1, readable);
  }
  // An <output> such a snapshot lists as the element an action acted on reads status, with its value.
  const acted = await command({ action: 'click', selector: refOf(after, `status "${ANNUAL}"`) });
  assert.equal(acted.snapshot, `- form "" [ref=e3]\n  - status "${ANNUAL}" [ref=e4] [value="${ANNUAL}"]`);

  // 4. A delta without text lines, against a default snapshot, lists the state that changed, by
  // the ref it has.
  await snapshot();
  chosen.setText('Business, annual ($300/yr)');
  const delta = await command({ action: 'getSnapshot', text: false, sinceObservation: true });
  assert.equal(delta.snapshot, `- form "" [ref=e3]\n  - status "Business, annual ($300/yr)" [ref=e4]`);

  // 5. A state node that lost its text leaves the snapshot, and no other ref moves.
  chosen.setText('');
  assert.equal(await snapshot(), page.replace('  - status "none" [ref=e4]\n', ''));
  console.log('snapshot_state_nodes: ok');
})().catch(error => {
  console.error(error);
  process.exit(1);
});
