// Run with: node tests/snapshot_count_names.cjs (no browser or npm dependencies).
// Issue #684: a control named only by a count or symbol carries its #632 identity, as an
// unnamed one does; a worded name, in any script, carries none.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

class Element {
  // nodes: strings (text nodes) and Elements, in document order.
  constructor(tagName, attrs = {}, nodes = []) {
    Object.assign(this, { tagName, attrs, nodeType: 1, isConnected: true, id: attrs.id || '',
      title: attrs.title || '', type: attrs.type, baseURI: 'http://127.0.0.1/post/t1' });
    this.childNodes = nodes.map(node => typeof node === 'string' ? { nodeType: 3, textContent: node } : node);
    this.children = this.childNodes.filter(node => node.nodeType === 1);
    this.children.forEach(child => {
      child.parentElement = this;
      if (tagName === 'FORM') child.form = this;
    });
  }
  get textContent() { return this.childNodes.map(node => node.textContent).join(''); }
  get innerText() { return this.textContent; }
  get descendants() { return this.children.flatMap(child => [child, ...child.descendants]); }
  getAttribute(key) { return this.attrs[key] ?? null; }
  hasAttribute(key) { return key in this.attrs; }
  matches() { return false; }
  closest() { return null; }
  querySelector() { return null; }
  getBoundingClientRect() { return { x: 0, y: 0, width: 100, height: 30 }; }
}
const h = (tagName, attrs, ...nodes) => new Element(tagName, attrs, nodes);

(async () => {
  const counted = ['6', '1,204', '3.4K', '1k', '+1', '•', '×', '★★★★☆'];
  // A time ("12m", "5h", "2d") or ordinal is worded: only K, M, B or k is a count's suffix.
  const worded = ['Follow @citydesk', '팔로우', 'K', '3.4 Kilo', '6 replies', '12m', '5h', '2d', '1st'];
  const main = h('MAIN', {},
    // The issue's reproduction.
    h('BUTTON', { 'data-testid': 'retweet-post-t1' }, h('svg', {}), h('SPAN', {}, '6')),
    h('FORM', { action: '/like/t1', method: 'post' },
      h('BUTTON', { type: 'submit', 'data-testid': 'like-post-t1' }, h('svg', {}), h('SPAN', {}, '47'))),
    h('FORM', { action: '/bookmark/t1', method: 'post' },
      h('BUTTON', { type: 'submit', 'data-testid': 'bookmark-post-t1' }, h('svg', {}))),
    ...counted.map((name, i) => h('BUTTON', { 'data-testid': `counted-${i}` }, name)),
    ...worded.map((name, i) => h('BUTTON', { 'data-testid': `worded-${i}` }, name)));
  const body = h('BODY', {}, main);

  let listener;
  const context = vm.createContext({
    console, crypto: webcrypto, CSS: { escape: x => x }, setTimeout, URL,
    Event: class { constructor(type, options) { Object.assign(this, { type }, options); } },
    HTMLInputElement: class {}, HTMLTextAreaElement: class {},
    location: { href: 'http://127.0.0.1/post/t1' },
    window: { getComputedStyle: () => ({ display: 'block', visibility: 'visible', getPropertyValue: () => '' }) },
    document: { body, title: 'x-lite',
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
    },
    browser: { runtime: { onMessage: { addListener: fn => { listener = fn; } },
      sendMessage: () => Promise.resolve(null) } },
  });
  vm.runInContext(fs.readFileSync('extension/content/content.js', 'utf8'), context);
  const send = msg => new Promise(resolve => listener(msg, {}, resolve));

  const { snapshot } = await send({ action: 'getSnapshot' });
  const buttons = snapshot.split('\n').filter(line => line.trim().startsWith('- button'))
    .map(line => line.trim().replace(/ \[ref=\w+\]/, ''));
  assert.deepEqual(buttons, [
    '- button "6" [testid="retweet-post-t1"]',
    // The form action comes first, as on an unnamed control (#632).
    '- button "47" [action="/like/t1"]',
    '- button "" [action="/bookmark/t1"]',
    ...counted.map((name, i) => `- button ${JSON.stringify(name)} [testid="counted-${i}"]`),
    ...worded.map(name => `- button ${JSON.stringify(name)}`),
  ], snapshot);

  console.log('snapshot_count_names: ok');
})().catch(error => {
  console.error(error);
  process.exit(1);
});
