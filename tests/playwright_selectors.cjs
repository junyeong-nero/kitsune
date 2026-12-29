// Run with: node tests/playwright_selectors.cjs (no browser or npm dependencies).
// #219: targets in the Playwright selector forms agents write (text=, role=, :has-text(),
// :text-is(), >> chains, nth=, xpath=..) resolve, strictly; other Playwright syntax, invalid
// CSS and refs used as CSS fail with unsupported_selector (not retryable), not not_found.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

class Text {
  constructor(text) { Object.assign(this, { nodeType: 3, textContent: text }); }
}

const syntaxError = selector => new DOMException(`'${selector}' is not a valid selector`, 'SyntaxError');

// Compounds of tag, #id, .class, [attr], [attr=v], [attr="v"] and :disabled, joined by
// descendant or child combinators, in comma lists. Anything else, such as a tag that starts
// with a digit, is a SyntaxError.
const COMPOUND = /^([\p{L}-][\p{L}\p{N}-]*|\*)?((?:[.#][\w-]+|\[[\w-]+(?:=(?:"[^"]*"|[\w-]+))?\])*)(:disabled)?$/u;
const SIMPLE = /\.([\w-]+)|#([\w-]+)|\[([\w-]+)(?:=(?:"([^"]*)"|([\w-]+)))?\]/g;
function compoundMatches(el, compound, selector) {
  const m = COMPOUND.exec(compound);
  if (!m) throw syntaxError(selector);
  const [, tag, rest, disabled] = m;
  if (tag && tag !== '*' && el.tagName !== tag.toUpperCase()) return false;
  if (disabled && !('disabled' in el.attrs)) return false;
  for (const [, cls, id, name, quoted, bare] of rest.matchAll(SIMPLE)) {
    const value = quoted ?? bare;
    if (cls && !String(el.attrs.class || '').split(' ').includes(cls)) return false;
    if (id && el.attrs.id !== id) return false;
    if (name && (value === undefined ? !(name in el.attrs) : el.attrs[name] !== value)) return false;
  }
  return true;
}
// selector split at each separator outside quotes.
function splitOutsideQuotes(selector, separator) {
  const parts = [''];
  let quoted = false;
  for (const c of selector) {
    if (c === '"') quoted = !quoted;
    if (!quoted && separator.test(c)) parts.push(c.trim() ? c : ' ', '');
    else parts[parts.length - 1] += c;
  }
  return parts;
}
function complexMatches(el, steps, selector) {
  const [compound, combinator] = steps[steps.length - 1];
  if (!compoundMatches(el, compound, selector)) return false;
  if (steps.length === 1) return true;
  const rest = steps.slice(0, -1);
  for (let up = el.parentElement; up; up = up.parentElement) {
    if (complexMatches(up, rest, selector)) return true;
    if (combinator === '>') break;
  }
  return false;
}
function selectorMatches(el, selector) {
  return splitOutsideQuotes(selector, /,/).filter((_, i) => i % 2 === 0).some(alternative => {
    const tokens = splitOutsideQuotes(alternative.trim(), /[\s>]/).map(token => token.trim()).filter(Boolean);
    const steps = [];
    let combinator = ' ';
    for (const token of tokens) {
      if (token === '>') combinator = '>';
      else { steps.push([token, combinator]); combinator = ' '; }
    }
    if (!steps.length) throw syntaxError(selector);
    return complexMatches(el, steps, selector);
  });
}

class Element extends EventTarget {
  constructor(tagName, attrs = {}, childNodes = []) {
    super();
    this.childNodes = childNodes.map(child => typeof child === 'string' ? new Text(child) : child);
    Object.assign(this, { nodeType: 1, tagName: tagName.toUpperCase(), attrs, parentElement: null,
      isConnected: true, events: [] });
    if (['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(this.tagName)) this.value = attrs.value || '';
    for (const child of this.children) child.parentElement = this;
    for (const type of ['click', 'mouseover', 'input', 'change']) {
      this.addEventListener(type, event => this.events.push(event.type));
    }
  }
  get children() { return this.childNodes.filter(node => node.nodeType === 1); }
  get firstElementChild() { return this.children[0] || null; }
  get previousElementSibling() {
    const siblings = this.parentElement?.children || [];
    return siblings[siblings.indexOf(this) - 1] || null;
  }
  get textContent() { return this.childNodes.map(node => node.textContent).join(''); }
  get innerText() { return this.textContent; }
  get id() { return this.attrs.id || ''; }
  get name() { return this.attrs.name || ''; }
  get type() { return this.attrs.type || (this.tagName === 'BUTTON' ? 'submit' : 'text'); }
  get placeholder() { return this.attrs.placeholder || ''; }
  get contentEditable() { return this.attrs.contenteditable || 'inherit'; }
  get hidden() { return 'hidden' in this.attrs; }
  get href() { return this.attrs.href; }
  get labels() {
    let root = this;
    while (root.parentElement) root = root.parentElement;
    const wrapping = this.closest('label');
    return [...root.descendants().filter(el => el.tagName === 'LABEL' && this.id && el.attrs.for === this.id),
      ...(wrapping ? [wrapping] : [])];
  }
  get protocol() { return new URL(this.attrs.href, 'https://example.test/').protocol; }
  getAttribute(key) { return this.attrs[key] ?? null; }
  hasAttribute(key) { return key in this.attrs; }
  getAttributeNames() { return Object.keys(this.attrs); }
  setAttribute(key, value) { this.attrs[key] = value; }
  removeAttribute(key) { delete this.attrs[key]; }
  matches(selector) { return selectorMatches(this, selector); }
  descendants() { return this.children.flatMap(child => [child, ...child.descendants()]); }
  querySelectorAll(selector) { return this.descendants().filter(el => el.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) {
    for (let el = this; el; el = el.parentElement) if (el.matches(selector)) return el;
    return null;
  }
  getClientRects() {
    for (let el = this; el; el = el.parentElement) if (el.hidden) return [];
    return [{}];
  }
  getBoundingClientRect() { return { x: 0, y: 0, width: 100, height: 20, top: 0, left: 0, right: 100, bottom: 20 }; }
  scrollIntoView() {}
  focus() {}
  click() { this.dispatchEvent(new Event('click', { bubbles: true })); }
}

const h = (tag, attrs, ...children) => new Element(tag, attrs, children);

// A shadow root attached to host; its children have no parent element. Page code sees only
// open roots; Firefox content scripts see closed ones too.
class ShadowRoot {
  constructor(host, children, mode = 'open') {
    Object.assign(this, { nodeType: 11, host, childNodes: children });
    for (const child of children) Object.assign(child, { parentElement: null, parentNode: this });
    if (mode === 'open') host.shadowRoot = this;
    host.openOrClosedShadowRoot = this;
  }
  get children() { return this.childNodes.filter(node => node.nodeType === 1); }
  descendants() { return this.children.flatMap(child => [child, ...child.descendants()]); }
  querySelectorAll(selector) { return this.descendants().filter(el => el.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  getElementById(id) { return this.descendants().find(el => el.id === id) || null; }
}

// The XPath the tests write: [.]//tag with a [text()='…'] (or "…") or [@attr='…'] predicate, then /.. or
// /text(). Anything else is a SyntaxError, as document.evaluate throws.
const XPATH = /^(\.)?\/\/([\w*]+)(?:\[(?:text\(\)=(?:'([^']*)'|"([^"]*)")|@([\w-]+)='([^']*)')\])?(\/\.\.|\/text\(\))?$/;
function compileXPath(expression) {
  const m = XPATH.exec(expression);
  if (!m) throw new DOMException(`'${expression}' is not a valid XPath expression`, 'SyntaxError');
  return m;
}
function evaluateXPath(dom, expression, context) {
  dom.xpaths.push(expression);
  const [, relative, tag, single, double, attr, value, step] = compileXPath(expression);
  const text = single ?? double;
  let nodes = (relative ? context.descendants() : [dom.html, ...dom.html.descendants()])
    .filter(el => (tag === '*' || el.tagName === tag.toUpperCase()) &&
      (text === undefined || el.childNodes.some(node => node.nodeType === 3 && node.textContent === text)) &&
      (attr === undefined || el.attrs[attr] === value));
  if (step === '/..') nodes = [...new Set(nodes.map(el => el.parentElement).filter(Boolean))];
  if (step === '/text()') nodes = nodes.flatMap(el => el.childNodes.filter(node => node.nodeType === 3));
  return { snapshotLength: nodes.length, snapshotItem: i => nodes[i] };
}

function page() {
  const options = [h('li', { role: 'option' }, '캐나다'), h('li', { role: 'option' }, '베트남')];
  const nativeOption = h('option', {}, '베트남');
  const boxes = [h('input', { type: 'checkbox', id: 'usb' }), h('input', { type: 'checkbox', id: 'kb' })];
  const pages = [h('button', { id: 'p1' }, '1'), h('button', { id: 'p2' }, '2'), h('button', { id: 'p12' }, '12')];
  const saves = [h('button', { class: 's' }, '저장'), h('button', { class: 's', id: 'last-save' }, '저장')];
  const policy = h('a', { id: 'policy', href: 'https://example.com/p' }, '공식 정책 — 2027년 ', h('b', {}, '현재'), ' 적용');
  const mic = h('input', { type: 'checkbox', id: 'mic' });
  const secret = h('span', { id: 'secret', 'data-mask': '' }, 'hunter2');
  const list = h('ul', { id: 'countries', role: 'listbox' }, ...options);
  const body = h('body', {},
    list,
    h('select', { id: 'native', hidden: '' }, nativeOption),
    h('table', {}, h('tr', {}, h('td', {}, 'USB 허브'), h('td', {}, boxes[0])),
      h('tr', {}, h('td', {}, '키보드'), h('td', {}, boxes[1]))),
    ...pages,
    h('div', { class: 'save' }, saves[0]), h('div', { class: 'save' }, saves[1]),
    h('p', {}, policy),
    mic, h('label', { for: 'mic' }, '마이크 선택'),
    h('input', { type: 'submit', id: 'send', value: '보내기' }),
    secret,
    h('script', {}, '베트남'));
  const html = h('html', {}, body);
  return { html, body, list, options, nativeOption, boxes, pages, saves, policy, mic, secret, xpaths: [] };
}

// #240: the gallery, table and meeting-notes pages of the benchmark's remaining selector errors.
// It holds no redacted text, so XPath may run.
function galleryPage() {
  const cell = (n, attrs = {}) => h('button', { id: `cell${n}`, 'aria-label': `${n}번 칸`, ...attrs },
    h('img', { id: `cell${n}-img`, alt: `${n}번 칸 그림` }));
  const body = h('body', {},
    h('img', { id: 'puzzle', alt: '왜곡된 문자 퍼즐' }),
    h('div', { id: 'grid' }, h('div', { id: 'cell1-wrap' }, cell(1)), cell(2), cell(7)),
    h('section', { id: 'stock' }, h('h2', { id: 'stock-title' }, '재고 표'), h('p', { id: 'stock-note' }, '사과 3개')),
    h('input', { type: 'checkbox', id: 'mic' }), h('label', { for: 'mic' }, '마이크 선택'),
    h('label', { id: 'volume-label' }, '음량 ', h('input', { type: 'range', id: 'volume' })),
    h('span', { id: 't71' }, '#71 완료'), h('span', { id: 't8' }, '#8 진행'),
    h('button', { id: 'save68', 'aria-label': '회의록 #68 저장' }, '저장'),
    h('button', { id: 'save66' }, '회의록 #66 저장'),
    h('img', { id: 'chart', 'aria-labelledby': 'chart-caption' }), h('span', { id: 'chart-caption' }, '매출 차트'),
    h('input', { type: 'image', id: 'search', alt: '검색' }),
    h('map', {}, h('area', { id: 'seoul', href: 'https://example.com/seoul', alt: '서울' })),
    h('svg', { id: 'logo', role: 'img' }, h('title', {}, '로고'), h('desc', {}, '회사 로고 설명')),
    h('img', { id: 'spacer', alt: '', title: '간격' }),
    h('img', { id: 'zoom', alt: 'Zoom in', title: 'Magnifier', tabindex: '0' }),
    h('span', { id: 'dont' }, "Don't stop"), h('h2', { id: 'its' }, "It's here"),
    h('span', { id: 'chevron' }, 'Next >> page'), h('code', { id: 'endpoint' }, 'GET /api/users'),
    h('span', { id: 'email-label' }, 'Email Address'), h('input', { id: 'email', 'aria-labelledby': 'email-label' }));
  return { html: h('html', {}, body), body, xpaths: [] };
}

// A sign-in form inside a shadow root: XPath scoped to the form evaluates in that root.
function shadowPage(...fields) {
  const host = h('div', { id: 'host' });
  new ShadowRoot(host, [h('form', { class: 'in-shadow' }, ...fields)]);
  const body = h('body', {}, h('h2', { id: 'title' }, 'Sign in'), host);
  return { html: h('html', {}, body), body, xpaths: [] };
}

// #312: the ui-shadow newsletter form, at the top level of an open or closed shadow root.
function newsletterShadowPage(mode) {
  const host = h('newsletter-signup', { id: 'host' });
  new ShadowRoot(host, [h('form', { id: 'newsletter', 'aria-label': 'Newsletter' },
    h('input', { type: 'email', id: 'email', 'aria-label': 'Email' }), h('button', {}, 'Subscribe'))], mode);
  const body = h('body', {}, h('h2', { id: 'title' }, 'News'), host);
  return { html: h('html', {}, body), body, host, xpaths: [] };
}

// A card whose light-DOM title and button are assigned to a slot in its shadow root.
function slottedCardPage() {
  const slot = h('slot', { id: 'card-slot' });
  const host = h('product-card', { id: 'card' }, h('h3', { id: 'card-title' }, 'Kettle'),
    h('button', { id: 'buy' }, 'Buy'));
  new ShadowRoot(host, [h('div', { id: 'card-frame' }, slot)]);
  for (const child of host.children) child.assignedSlot = slot;
  const body = h('body', {}, host);
  return { html: h('html', {}, body), body, host, xpaths: [] };
}

// The real-browser screenshot fixture: "capture" is in two buttons in nested shadow roots and
// in the inline script and style; the heading says "Capture formats".
function captureShadowPage() {
  const hosts = ['open', 'closed'].map(mode => {
    const host = h('capture-host', {});
    const inner = h('capture-inner', {});
    new ShadowRoot(host, [inner]);
    new ShadowRoot(inner, [h('button', { id: `${mode}-capture` }, `${mode} shadow capture`)]);
    return host;
  });
  const buttons = hosts.map(host => host.shadowRoot.children[0].shadowRoot.children[0]);
  const body = h('body', {},
    h('style', {}, 'capture-host button { width: 160px; }'),
    h('h1', { id: 'heading' }, 'Capture formats'), h('div', { id: 'components' }, ...hosts),
    h('label', { for: 'email' }, 'Email', h('script', {}, 'trackCapture()')), h('input', { id: 'email' }),
    h('script', {}, "document.createElement('capture-host').attachShadow({ mode })"));
  return { html: h('html', {}, body), body, buttons, xpaths: [] };
}

// #573: matches that are one target for click and hover (two links to one URL, a heading that
// holds a link's text), next to matches that only look alike and stay ambiguous.
function equivalentPage() {
  const link = (id, href, text, attrs = {}) => h('a', { id, href, ...attrs }, text);
  const pair = (name, href, attrs) => [link(`${name}1`, href, name), link(`${name}2`, href, name, attrs)];
  const body = h('body', {},
    link('job-title', 'https://jobs.example/jobs/46/', 'Data Science Intern', { class: 'title' }),
    link('job-view', 'https://jobs.example/jobs/46/', 'View', { class: 'btn', title: 'Open', 'aria-label': 'View job' }),
    h('h2', { id: 'schedule-heading' }, 'View Student Schedule by Course Section'),
    link('schedule-link', 'https://school.example/schedule', 'View Student Schedule'),
    h('span', { id: 'air-rs' }, 'Air Seoul (RS)'), h('div', { id: 'air' }, 'Air Seoul'),
    h('h2', { id: 'reports-heading' }, 'Reports archive'), h('button', { id: 'reports-button' }, 'Reports overview'),
    h('p', { id: 'pay-note' }, 'Pay now or later'), h('button', { id: 'pay' }, h('span', { id: 'pay-text' }, 'Pay now')),
    h('h2', { id: 'close-heading' }, 'Close'), h('button', { id: 'close-button' }, 'Close'),
    // Not one target: the links differ in something a click depends on, or go nowhere.
    ...pair('blank', 'https://jobs.example/blank', { target: '_blank' }),
    ...pair('handler', 'https://jobs.example/handler', { onclick: 'track()' }),
    ...pair('method', 'https://jobs.example/posts/1', { 'data-method': 'delete' }),
    ...pair('pdf', 'https://jobs.example/report.pdf', { download: '' }),
    ...pair('hash', '#'), ...pair('script', 'javascript:void(0)'),
    link('other1', 'https://jobs.example/a', 'Other'), link('other2', 'https://jobs.example/b', 'Other'),
    // Equally good text matches, and matches that are each better on one count.
    link('edit1', 'https://jobs.example/edit/1', 'Edit'), link('edit2', 'https://jobs.example/edit/2', 'Edit'),
    h('span', { id: 'save-text' }, 'Save'), h('button', { id: 'save-draft' }, 'Save draft'),
    ...Array.from({ length: 60 }, (_, i) => h('h3', {}, link(`post${i}`, `https://jobs.example/post/${i}`, `Post ${i}`))),
    h('input', { id: 'first-name' }), h('input', { id: 'last-name' }));
  return { html: h('html', {}, body), body, xpaths: [] };
}

// #773: a music player whose controls are only clickable: an inline handler inside a real
// role=button, a tabindex, a clickable cell and two with one name; beside them a real button and
// a div named like it, an explicit role, and a focusable toolbar that only wraps its buttons.
function playerPage() {
  const clickable = (tag, id, text) => Object.assign(h(tag, { id }, text), { onclick() {} });
  const body = h('body', {},
    h('div', { id: 'song', role: 'button', 'aria-label': 'Play song' }, clickable('div', 'artist', 'Artist')),
    h('div', { id: 'album', tabindex: '0' }, 'Album'),
    h('div', { id: 'queue', role: 'button' }, 'Queue'),
    h('div', { id: 'share1', tabindex: '0' }, 'Share'), h('div', { id: 'share2', tabindex: '0' }, 'Share'),
    h('button', { id: 'like' }, 'Like'), h('div', { id: 'like-count', tabindex: '0' }, 'Like'),
    h('table', {}, h('tr', {}, clickable('td', 'lyrics', 'Lyrics'))),
    h('div', { id: 'toolbar', tabindex: '0', 'aria-label': 'Toolbar' },
      h('button', { id: 'prev' }, 'Previous'), h('button', { id: 'next' }, 'Next')),
    h('section', { id: 'aside' }, h('p', { id: 'credit' }, 'Artist')));
  return { html: h('html', {}, body), body, xpaths: [] };
}

// The same form inside a same-origin frame.
function framePage(...fields) {
  const xpaths = [];
  const body = h('body', {}, h('h2', { id: 'title' }, 'Sign in'),
    frame(xpaths, h('body', {}, h('form', { class: 'in-frame' }, ...fields))));
  return { html: h('html', {}, body), body, xpaths };
}

const fakeWindow = () => ({ getComputedStyle: el => ({
  display: /\bdisplay\s*:\s*none\b/.test(el.attrs.style || '') ? 'none' : 'block',
  visibility: /\bvisibility\s*:\s*hidden\b/.test(el.attrs.style || '') ? 'hidden' : 'visible',
  webkitTextSecurity: 'data-mask' in el.attrs || /-webkit-text-security\s*:\s*disc/.test(el.attrs.style || '')
    ? 'disc' : 'none',
  getPropertyValue: () => '',
}) });

// A document over dom.html; XPath evaluations are recorded in dom.xpaths.
function fakeDocument(dom) {
  return {
    body: dom.body, documentElement: Object.assign(dom.html, { appendChild() {} }), activeElement: dom.body,
    createElement: () => ({ remove() {} }),
    getElementById: id => dom.html.querySelector('#' + id),
    querySelector: selector => dom.html.matches(selector) ? dom.html : dom.html.querySelector(selector),
    querySelectorAll: selector => [dom.html, ...dom.html.descendants()].filter(el => el.matches(selector)),
    createExpression: expression => { compileXPath(expression); return {}; },
    evaluate: (expression, context) => evaluateXPath(dom, expression, context),
  };
}

// A same-origin frame showing body (and its elements' shadow roots); XPath evaluations in it
// are recorded in xpaths.
function frame(xpaths, body) {
  const iframe = h('iframe', { id: 'frame' });
  const html = h('html', {}, body);
  const doc = fakeDocument({ html, body, xpaths });
  doc.defaultView = { ...fakeWindow(), frameElement: iframe };
  for (const el of [html, ...html.descendants(), ...html.descendants().flatMap(el => el.shadowRoot?.descendants() || [])]) {
    el.ownerDocument = doc;
  }
  iframe.contentDocument = doc;
  return iframe;
}

function load(dom) {
  let listener;
  const context = vm.createContext({
    console, crypto: webcrypto, Event, MouseEvent: Event, KeyboardEvent: Event, InputEvent: Event,
    CSS: { escape: x => x }, setTimeout, HTMLInputElement: class {}, HTMLTextAreaElement: class {},
    XPathResult: { ORDERED_NODE_SNAPSHOT_TYPE: 7 },
    window: fakeWindow(),
    document: fakeDocument(dom),
    browser: { runtime: {
      onMessage: { addListener: fn => { listener = fn; } },
      sendMessage: () => Promise.resolve(null),
    } },
  });
  vm.runInContext(fs.readFileSync('extension/content/content.js', 'utf8'), context);
  // Results come from the vm realm, so compare plain copies.
  return msg => new Promise(resolve => {
    let answered = false;
    const pending = listener(msg, {}, result => { answered = true; resolve(JSON.parse(JSON.stringify(result))); });
    assert.ok(pending || answered, `unhandled fixture action: ${msg.action}`);
  });
}

const clicks = elements => elements.map(el => el.events.filter(type => type === 'click').length);

async function clickOnly(selector, target, fixture = page) {
  const dom = fixture();
  const send = load(dom);
  const result = await send({ action: 'click', selector });
  assert.equal(result.ok, true, `${selector}: ${JSON.stringify(result)}`);
  const all = [dom.html, ...dom.html.descendants()];
  assert.deepEqual(all.filter(el => el.events.includes('click')).map(el => el.tagName + '#' + el.id),
    [target(dom)].map(el => el.tagName + '#' + el.id), selector);
  return { dom, send, result };
}

async function testReportedSelectorsResolve() {
  // ui-select: text and role selectors pick the visible option, not the hidden native one.
  await clickOnly('text=베트남', dom => dom.options[1]);
  await clickOnly('role=option[name="캐나다"]', dom => dom.options[0]);
  await clickOnly('[role=option]:has-text("베트남")', dom => dom.options[1]);
  await clickOnly('internal:role=option[name="베트"i]', dom => dom.options[1]);
  await clickOnly('internal:text="캐나"i', dom => dom.options[0]);
  // ui-table: exact text, and a row filter followed by more CSS.
  await clickOnly('button:text-is("2")', dom => dom.pages[1]);
  await clickOnly('internal:role=button[name="2"s]', dom => dom.pages[1]);
  await clickOnly('table tr:has-text("USB 허브") input[type=checkbox]', dom => dom.boxes[0]);
  await clickOnly('tr:has-text("키보드") > td > input', dom => dom.boxes[1]);
  // pb-research-01: lax text spanning child elements matches the smallest element holding it.
  await clickOnly('text=공식 정책 — 2027년 현재 적용', dom => dom.policy);
  await clickOnly('text="공식 정책 — 2027년 현재 적용"', dom => dom.policy);
  // ui-infinite: nth= after a pseudo-class, and chains that search inside earlier matches.
  await clickOnly('button:has-text("저장") >> nth=-1', dom => dom.saves[1]);
  await clickOnly('.save >> nth=1 >> button', dom => dom.saves[1]);
  await clickOnly('css=.save >> text=저장 >> nth=0', dom => dom.saves[0]);
  // A label names its checkbox; a button input's value is its text.
  await clickOnly('role=checkbox[name="마이크 선택"]', dom => dom.mic);
  await clickOnly('text=보내기', dom => dom.html.querySelector('#send'));
  await clickOnly('"보내기"', dom => dom.html.querySelector('#send'));
  await clickOnly('#usb:visible', dom => dom.boxes[0]);

  // xpath=.. is the parent; read actions resolve the same way.
  const dom = page();
  const send = load(dom);
  const parent = await send({ action: 'hover', selector: 'li:has-text("베트남") >> xpath=..' });
  assert.equal(parent.tag, 'ul', JSON.stringify(parent));
  assert.equal((await send({ action: 'hover', selector: 'li >> .. >> ..' })).tag, 'body');
  for (const selector of ['role=button[name="2"]', 'button:text-is("2")', 'text="2"']) {
    const marker = await send({ action: 'markScreenshotTarget', selector });
    assert.ok(marker.attribute, JSON.stringify(marker));
    assert.ok(dom.pages[1].hasAttribute(marker.attribute));
    await send({ action: 'unmarkScreenshotTarget', attribute: marker.attribute });
    assert.ok(!dom.pages[1].hasAttribute(marker.attribute));
  }
  const bounds = await send({ action: 'getBounds', selector: 'role=listbox' });
  assert.ok(!bounds.error, JSON.stringify(bounds));
}

async function testPlaywrightSelectorsStayStrict() {
  const cases = [
    ['text=저장', 2], ['button:has-text("저장")', 2], ['internal:role=button[name="2"i]', 2],
    ['.save >> button', 2], ['role=option', 2],
  ];
  for (const [selector, matches] of cases) {
    const dom = page();
    const send = load(dom);
    const result = await send({ action: 'click', selector });
    assert.equal(result.code, 'ambiguous_target', `${selector}: ${JSON.stringify(result)}`);
    assert.equal(result.retryable, false);
    assert.equal(result.state.matches, matches, selector);
    assert.deepEqual(clicks([...dom.saves, ...dom.pages, ...dom.options]), [0, 0, 0, 0, 0, 0, 0], selector);
    const first = await send({ action: 'click', selector, first: true });
    assert.equal(first.ok, true, `${selector} first: ${JSON.stringify(first)}`);
  }
}

// #804: only repeated role/name pairs need a label. The chosen ref acts without a new snapshot.
async function testAmbiguousSectionAndRowLabels() {
  const buttons = ['Add Row', 'Add Row', 'Add Row', 'Delete'].map(text => h('button', {}, text));
  const body = h('body', {}, h('section', { 'aria-label': 'Shipping' }, buttons[0]),
    h('section', { 'aria-labelledby': 'billing' }, h('span', { id: 'billing' }, '  Billing  details '), buttons[1]),
    h('section', {}, h('h2', {}, 'Items'), h('div', {}, buttons[2])),
    h('section', { 'aria-label': 'Unrelated' }, buttons[3]));
  const send = load({ html: h('html', {}, body), body });
  const error = await send({ action: 'click', selector: 'button' });
  assert.equal(error.code, 'ambiguous_target', JSON.stringify(error));
  assert.equal(error.retryable, false);
  const candidates = error.state.candidates;
  assert.deepEqual(candidates.map(c => c.context), ['Shipping', 'Billing details', 'Items', undefined]);
  assert.deepEqual(clicks(buttons), [0, 0, 0, 0]);
  assert.equal((await send({ action: 'click', selector: candidates.find(c => c.context === 'Items').ref })).ok, true);
  assert.deepEqual(clicks(buttons), [0, 0, 1, 0]);
  assert.equal((await send({ action: 'click', selector: 'button', first: true })).ok, true);
  assert.deepEqual(clicks(buttons), [1, 0, 1, 0]);

  const rows = Array.from({ length: 58 }, (_, i) => h('tr', {},
    h('th', { scope: 'row' }, i === 1 ? 'B'.repeat(100) : `Item ${i}`),
    h('td', {}, 'Private note', h('input', { type: 'password', value: 'secret' })),
    h('td', {}, h('button', {}, 'Remove'))));
  const table = h('body', {}, h('table', {}, ...rows));
  const many = await load({ html: h('html', {}, table), body: table })({ action: 'click', selector: 'button' });
  assert.equal(many.code, 'ambiguous_target');
  assert.equal(many.state.matches, 58);
  assert.deepEqual(many.state.candidates.map(c => c.context), ['Item 0', 'B'.repeat(60), 'Item 2', 'Item 3', 'Item 4']);
  assert.doesNotMatch(JSON.stringify(many), /Private|secret/);
  assert.ok(table.descendants().every(el => !el.events.length));
}

async function testAmbiguityOmitsUnsafeOrSharedContext() {
  const add = () => h('button', {}, 'Add');
  const body = h('body', {}, h('section', { 'aria-labelledby': 'amount' },
    h('div', { role: 'textbox', id: 'amount' }, 'Private amount'), add()),
    h('section', { 'aria-labelledby': 'note' }, h('textarea', { id: 'note' }, 'Private field'), add()),
    h('section', {}, h('h2', { 'data-mask': '' }, 'Masked'), add()),
    h('section', {}, h('h2', {}, h('select', {}, h('option', {}, 'Private choice'))), add()),
    h('div', { role: 'row' }, h('div', { role: 'cell' }, 'Not a label'),
      h('div', { role: 'rowheader' }, 'Safe'), add()));
  const send = load({ html: h('html', {}, body), body });
  const error = await send({ action: 'click', selector: 'role=button[name="Add"]' });
  assert.equal(error.code, 'ambiguous_target', JSON.stringify(error));
  assert.deepEqual(error.state.candidates.map(c => c.context), [undefined, undefined, undefined, undefined, 'Safe']);
  assert.doesNotMatch(JSON.stringify(error), /Private|Masked|Not a label/);
  const shared = h('body', {}, h('section', { 'aria-label': 'Same section' }, add(), add()));
  const same = await load({ html: h('html', {}, shared), body: shared })({ action: 'click', selector: 'button' });
  assert.ok(same.state.candidates.every(c => !('context' in c)));
}

async function testTextIsReadRedacted() {
  const dom = page();
  const send = load(dom);
  for (const selector of ['text=hunter2', 'span:has-text("hunter")', 'role=button[name="hunter2"]',
    'text=/hunter/', 'internal:text=/hunter2/']) {
    const result = await send({ action: 'hover', selector });
    assert.equal(result.code, 'not_found', `${selector}: ${JSON.stringify(result)}`);
  }
  // Script text is not page text.
  assert.equal((await send({ action: 'click', selector: 'text=베트남', first: true })).ok, true);
  assert.deepEqual(clicks([dom.html.querySelector('script')]), [0]);
}

// #803: give the correction before the generic syntax list, without trying it.
async function testSelectorCorrectionsAreHintsOnly() {
  const button = h('button', {}, 'Search');
  const body = h('body', {}, button, h('nav', {}, h('a', { href: '/next' }, 'Next')));
  const send = load({ html: h('html', {}, body), body });
  for (const [selector, name] of [['role=button[name=Search]', 'Search'],
    [' role = button [ name =  Add   Row  ] ', 'Add Row'], ['role=button[name=검색]', '검색']]) {
    const error = await send({ action: 'click', selector, first: true });
    assert.equal(error.code, 'unsupported_selector', JSON.stringify(error));
    assert.equal(error.retryable, false);
    assert.equal(error.state.selector, selector);
    assert.ok(error.hint.startsWith(`Quote the name: role=button[name="${name}"]. `), error.hint);
  }
  for (const selector of ['role=button[name=/Search]', 'role=button[name="Search]',
    'role=button[name=Search][pressed]', '#missing >> role=button[name=Search]']) {
    const error = await send({ action: 'click', selector });
    assert.equal(error.code, 'unsupported_selector', selector);
    assert.doesNotMatch(error.hint, /Quote the name/);
  }
  for (const [selector, filter] of [['text=Next', '"Next".lower() in'],
    [' text = "Next   page" ', '== "Next page"'], ["text='Next'", '== "Next"']]) {
    const error = await send({ action: 'query', selector, fields: ['href'] });
    assert.equal(error.code, 'unsupported_selector', JSON.stringify(error));
    assert.equal(error.retryable, false);
    assert.match(error.error, /native CSS only/);
    assert.ok(error.hint.startsWith('For links'), error.hint);
    assert.ok(error.hint.includes('tab.query("nav a[href]", fields=["text", "href"], limit=50) if '));
    assert.ok(error.hint.includes(filter), error.hint);
  }
  for (const selector of ['text=/Next/i', 'text="Next', 'text=Next >> nth=1']) {
    const error = await send({ action: 'query', selector });
    assert.equal(error.code, 'unsupported_selector', selector);
    assert.doesNotMatch(error.hint, /For links/);
  }
  assert.ok(body.descendants().every(el => !el.events.length));
  assert.equal((await send({ action: 'click', selector: 'role=button[name="Search"]' })).ok, true);
  assert.deepEqual(clicks([button]), [1]);
  const links = await send({ action: 'query', selector: 'nav a[href]', fields: ['text', 'href'], limit: 50 });
  assert.deepEqual(links.items, [{ tag: 'a', text: 'Next', href: '/next' }]);
}

async function testUnsupportedSyntaxIsNotRetryable() {
  const selectors = {
    // This page holds masked text, which XPath would read unredacted.
    'xpath=//button': /XPath on a page holding redacted text/,
    '//button[text()="2"]': /XPath on a page holding redacted text/,
    // XPath compiles before an earlier part is searched.
    '#missing >> xpath=((': /"\(\(" is not an XPath expression/,
    'text=/(/': /not a valid regular expression/,
    'role=button[name=/(/]': /not a valid regular expression/,
    'internal:label=마이크': /internal:label= takes a quoted string or \/regex\//,
    'button >> s1e2': /only start a >> chain/,
    // The background expands a short ref given alone; one used inside CSS reaches the page.
    'e197': /not an element name/,
    'button:near(#p1)': /:near\(\)/,
    'li:has(:has-text("베트남"))': /inside :has\(\)/,
    'role=button[pressed]': /\[pressed\]/,
    'role=button[name~="2"]': /role= attribute/,
    'role=button[name*=/2/]': /role= attribute/,
    'nth=0': /nth=/,
    'button >> ': /empty part/,
    'id=p1': /id= selector engine/,
    'checkbox "마이크 선택"': /snapshot line/,
    // #473: a tab passed as a target, to read another tab.
    'tab:1': /names a tab, not an element$/,
    'Tab=2': /names a tab, not an element$/,
    'tab 3': /names a tab, not an element$/,
    'tab:x': /not valid CSS/,
    'tab=x': /tab= selector engine/,
    '저장': /not an element name/,
    'e12 > button': /not an element name/,
    // #691: snapshots print [ref=e12], but a ref is not an attribute.
    '[ref=e12]': /\[ref=e12\] is not an attribute; .*use the ref on its own, e12/,
    'button[ref="s1e2"]': /\[ref=s1e2\] is not an attribute/,
    'div[': /not valid CSS/,
  };
  for (const [selector, reason] of Object.entries(selectors)) {
    const dom = page();
    const send = load(dom);
    const result = await send({ action: 'click', selector });
    assert.equal(result.code, 'unsupported_selector', `${selector}: ${JSON.stringify(result)}`);
    assert.equal(result.retryable, false, selector);
    assert.match(result.error, reason, selector);
    // #487: a tab's hint is the step that reads it, not the selector forms.
    const tab = /^tab\W*(\d)$/i.exec(selector);
    if (tab) {
      assert.match(result.hint, /browser_tabs action=list, then action=select with an index from that list/, selector);
      assert.doesNotMatch(result.hint, /index=\d+/, 'a tab-like target does not establish its list index');
      assert.doesNotMatch(result.hint, /text=|role=|>>|xpath=/, selector);
    } else {
      assert.match(result.hint, /text=.*role=.*>> chains/, selector);
    }
    assert.equal(result.state.selector, selector);
    const capture = await send({ action: 'markScreenshotTarget', selector });
    assert.equal(capture.code, 'unsupported_selector', selector);
    assert.equal(capture.retryable, false);
    assert.equal(dom.html.descendants().some(el => el.events.length), false, `${selector} dispatched nothing`);
    assert.deepEqual(dom.xpaths, [], `${selector} never evaluated XPath`);
  }

  // An actionability wait fails at once instead of polling until its timeout.
  const send = load(page());
  const started = Date.now();
  const waited = await send({ action: 'click', selector: 'xpath=//button', wait: true, timeout: 5000 });
  assert.equal(waited.code, 'unsupported_selector');
  assert.ok(Date.now() - started < 1000);
  const invalidAfterMiss = await send({ action: 'click', selector: '#missing >> xpath=((', wait: true, timeout: 5000 });
  assert.equal(invalidAfterMiss.code, 'unsupported_selector', JSON.stringify(invalidAfterMiss));
  assert.ok(Date.now() - started < 1000);
  // Read actions report it too.
  assert.equal((await send({ action: 'getBounds', selector: 'text=/(/' })).code, 'unsupported_selector');
  const snapshot = await send({ action: 'getSnapshot', selector: 'tab:1' });
  assert.equal(snapshot.code, 'unsupported_selector', JSON.stringify(snapshot));
  assert.match(snapshot.error, /names a tab, not an element$/);
  assert.match(snapshot.hint, /action=list, then action=select with an index from that list; then call browser_snapshot/);
  assert.match(snapshot.hint, /actual ID from browser\.tabs/);
}

const byId = (dom, id) => [dom.html, ...dom.html.descendants()].find(el => el.id === id);

// The element a read action (first match) resolves selector to.
async function readTarget(send, dom, selector) {
  const marker = await send({ action: 'markScreenshotTarget', selector });
  assert.ok(marker.attribute, `${selector}: ${JSON.stringify(marker)}`);
  const el = [dom.html, ...dom.html.descendants()].find(node => node.hasAttribute(marker.attribute));
  await send({ action: 'unmarkScreenshotTarget', attribute: marker.attribute });
  return el.id || el.tagName.toLowerCase();
}

// Hover, a strict pointer action, as in the issue's probe.
async function hoverOnly(selector, id) {
  const dom = galleryPage();
  const send = load(dom);
  const result = await send({ action: 'hover', selector });
  assert.equal(result.ok, true, `${selector}: ${JSON.stringify(result)}`);
  const all = [dom.html, ...dom.html.descendants()];
  assert.deepEqual(all.filter(el => el.events.includes('mouseover')).map(el => el.id), [id], selector);
}

async function testImagesMatchByAlternativeName() {
  // #240 table 1: role=img[name=…] matches the alt text the snapshot names the image by.
  await hoverOnly('role=img[name="왜곡된 문자 퍼즐"]', 'puzzle');
  await hoverOnly('role=img[name="2번 칸 그림"]', 'cell2-img');
  await hoverOnly('img[alt="2번 칸 그림"]', 'cell2-img');
  await hoverOnly('role=button[name="7번 칸"]', 'cell7');
  const dom = galleryPage();
  const send = load(dom);
  const all = await send({ action: 'hover', selector: 'role=img' });
  assert.equal(all.code, 'ambiguous_target', JSON.stringify(all));
  assert.equal((await send({ action: 'hover', selector: 'role=img', first: true })).ok, true);
  const snapshot = (await send({ action: 'getSnapshot' })).snapshot;
  assert.match(snapshot, /- img "왜곡된 문자 퍼즐" \[ref=/);
  assert.match(snapshot, /- img "2번 칸 그림" \[ref=/);

  // Other names that come from attributes: aria-labelledby, an image input's and an area's
  // alt, an SVG's <title> (not its <desc>), and substrings and regexes of those names.
  await hoverOnly('role=img[name="매출 차트"]', 'chart');
  await hoverOnly('role=button[name="검색"]', 'search');
  await hoverOnly('role=link[name="서울"]', 'seoul');
  await hoverOnly('role=img[name="로고"]', 'logo');
  await hoverOnly('internal:role=img[name="퍼즐"i]', 'puzzle');
  await hoverOnly('role=img[name=/^2번/]', 'cell2-img');
  // alt="" marks an image decorative; its title does not name it, as in the snapshot.
  const decorative = await send({ action: 'hover', selector: 'role=img[name="간격"]' });
  assert.equal(decorative.code, 'not_found', JSON.stringify(decorative));
  assert.doesNotMatch(snapshot, /간격/);
  // A clickable image is named by its alt before its title, in the snapshot as in role=.
  await hoverOnly('role=img[name="Zoom in"]', 'zoom');
  assert.match(snapshot, /- button "Zoom in" \[ref=/);
  assert.doesNotMatch(snapshot, /Magnifier/);
}

// #773: a snapshot lists an element that is only clickable as `button "name"`, which has no
// button role. role=button with that name acts on it when no element with the role matches.
async function testRoleButtonNamesWhatSnapshotsListAsButton() {
  const clicked = dom => [dom.html, ...dom.html.descendants()].filter(el => el.events.includes('click')).map(el => el.id);
  const start = () => { const dom = playerPage(); return { dom, send: load(dom) }; };
  {
    const { dom, send } = start();
    const snapshot = (await send({ action: 'getSnapshot' })).snapshot;
    for (const name of ['Play song', 'Artist', 'Album', 'Queue', 'Lyrics']) {
      assert.match(snapshot, new RegExp(`- button "${name}" \\[ref=`), snapshot);
    }
    assert.equal(snapshot.match(/- button "Share" \[ref=/g).length, 2, snapshot);
    assert.equal(snapshot.match(/- button "Like" \[ref=/g).length, 2, snapshot);
    assert.doesNotMatch(snapshot, /Toolbar/);
    // The ref of a listed line acts on it, as before.
    const ref = /- button "Artist" \[ref=(\w+)\]/.exec(snapshot)[1];
    assert.equal((await send({ action: 'click', selector: ref })).ok, true);
    assert.deepEqual(clicked(dom), ['artist']);
  }

  // The three cases of the issue: a handler inside a real button, a tabindex, an explicit role.
  for (const [selector, id, listed] of [
    ['role=button[name="Artist"]', 'artist', true], ['role=button[name="Album"]', 'album', true],
    ['role=button[name="Queue"]', 'queue', false], ['role=button[name="Play song"]', 'song', false],
    // Every form of the name, and an element whose own role is another (a cell).
    ['role=button[name="artist"]', 'artist', true], ['role=button[name*="lbu"]', 'album', true],
    ['role=button[name=/^Alb/]', 'album', true], ['internal:role=button[name="rtis"i]', 'artist', true],
    ['role=button[name="Lyrics"]', 'lyrics', true], ['role=cell[name="Lyrics"]', 'lyrics', false],
    // Inside what an earlier step matched.
    ['#song >> role=button[name="Artist"]', 'artist', true],
  ]) {
    const { dom, send } = start();
    const result = await send({ action: 'click', selector });
    assert.equal(result.ok, true, `${selector}: ${JSON.stringify(result)}`);
    assert.deepEqual(clicked(dom), [id], selector);
    // The reply says the selector was read as a snapshot line, only when it was.
    assert.equal(result.listed_as_button, listed ? true : undefined, `${selector}: ${JSON.stringify(result)}`);
  }

  // An element with the role keeps the selector to itself: the div named like it is not a match.
  {
    const { dom, send } = start();
    const result = await send({ action: 'click', selector: 'role=button[name="Like"]' });
    assert.equal(result.ok, true, JSON.stringify(result));
    assert.deepEqual(clicked(dom), ['like']);
    assert.equal('listed_as_button' in result, false);
  }

  // Two listed lines with one name are ambiguous, as two buttons are; nothing is dispatched.
  {
    const { dom, send } = start();
    const result = await send({ action: 'click', selector: 'role=button[name="Share"]' });
    assert.equal(result.code, 'ambiguous_target', JSON.stringify(result));
    assert.equal(result.retryable, false);
    assert.equal(result.state.matches, 2);
    assert.equal(result.state.candidates.length, 2);
    assert.equal('listed_as_button' in result, false);
    assert.deepEqual(clicked(dom), []);
    const first = await send({ action: 'click', selector: 'role=button[name="Share"]', first: true });
    assert.equal(first.ok, true, JSON.stringify(first));
    assert.equal(first.listed_as_button, true);
    assert.deepEqual(clicked(dom), ['share1']);
  }

  // Only what a snapshot lists as a button: not a focusable wrapper of buttons, text that is
  // no control, a name no line has, or a line outside the earlier step's matches.
  for (const selector of ['role=button[name="Toolbar"]', 'role=button[name="Credits"]',
    '#aside >> role=button[name="Artist"]', 'role=button[name="Artist"][level=2]', 'role=link[name="Artist"]']) {
    const { dom, send } = start();
    const result = await send({ action: 'click', selector });
    assert.equal(result.code, 'not_found', `${selector}: ${JSON.stringify(result)}`);
    assert.equal(result.retryable, true);
    assert.deepEqual(clicked(dom), [], selector);
  }

  // Reads and waits resolve the selector as the click after them does.
  {
    const { dom, send } = start();
    assert.equal(await readTarget(send, dom, 'role=button[name="Album"]'), 'album');
    const waited = await send({ action: 'waitForElement', selector: 'role=button[name="Artist"]', timeout: 0 });
    assert.equal(waited.ok, true, JSON.stringify(waited));
    assert.equal(waited.listed_as_button, true);
    assert.equal((await send({ action: 'click', selector: waited.ref })).ok, true);
    assert.deepEqual(clicked(dom), ['artist']);
    const ambiguous = await send({ action: 'waitForElement', selector: 'role=button[name="Share"]', timeout: 0 });
    assert.equal(ambiguous.code, 'ambiguous_target', JSON.stringify(ambiguous));
  }

  // The gallery's clickable image is listed as a button and is an img to role=: both name it.
  await hoverOnly('role=button[name="Zoom in"]', 'zoom');
  await hoverOnly('role=img[name="Zoom in"]', 'zoom');
}

async function testRemainingPlaywrightForms() {
  // #240 table 2, each form as the model wrote it.
  const dom = galleryPage();
  const send = load(dom);
  assert.equal(await readTarget(send, dom, "xpath=//h2[text()='재고 표']/.."), 'stock');
  assert.equal(await readTarget(send, dom, "xpath=//button[@aria-label='1번 칸']/.."), 'cell1-wrap');
  assert.equal(await readTarget(send, dom, '//h2'), 'stock-title');
  await hoverOnly('internal:label="마이크 선택"i', 'mic');
  await hoverOnly('text=/#7\\d/', 't71');
  await hoverOnly('role=button[name=/#66 저장/]', 'save66');
  await hoverOnly('button[aria-label="회의록 #68 저장"], button:has-text("회의록 #68 저장")', 'save68');

  // XPath after >> is relative to the earlier match, and only elements are selected.
  dom.xpaths.length = 0;
  assert.equal(await readTarget(send, dom, '#grid >> xpath=//img'), 'cell1-img');
  assert.deepEqual(dom.xpaths, ['.//img']);
  const textNodes = await send({ action: 'hover', selector: 'xpath=//h2/text()' });
  assert.equal(textNodes.code, 'not_found', JSON.stringify(textNodes));
  const invalid = await send({ action: 'hover', selector: 'xpath=count(//h2)' });
  assert.equal(invalid.code, 'unsupported_selector', JSON.stringify(invalid));
  assert.match(invalid.error, /not an XPath expression that selects elements/);
  const ambiguousXPath = await send({ action: 'hover', selector: 'xpath=//button' });
  assert.equal(ambiguousXPath.code, 'ambiguous_target', 'XPath stays strict');

  // internal:label= is getByLabel: "…"i is a case-insensitive substring, "…" and "…"s the
  // whole label, /…/ a regex; aria-label and wrapping labels count.
  await hoverOnly('internal:label="마이크"i', 'mic');
  await hoverOnly('internal:label="마이크 선택"s', 'mic');
  await hoverOnly('internal:label=/^마이크/', 'mic');
  await hoverOnly('internal:label="회의록 #68 저장"', 'save68');
  await hoverOnly('internal:label="음량"i', 'volume');
  const partial = await send({ action: 'hover', selector: 'internal:label="마이크"' });
  assert.equal(partial.code, 'not_found', JSON.stringify(partial));
  // aria-labelledby names a field; "…"i ignores ASCII case, "…" does not.
  await hoverOnly('internal:label="email address"i', 'email');
  await hoverOnly('internal:label="Email Address"', 'email');
  await hoverOnly('internal:label=/^EMAIL/i', 'email');
  const exactCase = await send({ action: 'hover', selector: 'internal:label="email address"' });
  assert.equal(exactCase.code, 'not_found', JSON.stringify(exactCase));
  // Regex text matches the smallest element, as lax text does; flags apply.
  await hoverOnly('text=/#71 완료/', 't71');
  await hoverOnly('internal:text=/#8 진행/i', 't8');
  await hoverOnly('text=/^회의록 #6\\d/ >> nth=0', 'save66');
  const regexAmbiguous = await send({ action: 'hover', selector: 'role=button[name=/번 칸$/]' });
  assert.equal(regexAmbiguous.code, 'ambiguous_target');
  assert.equal(regexAmbiguous.state.matches, 3);
}

async function testRefStartsChain() {
  // #240: e95 >> xpath=.. and e95 >> text=… resolve the ref, then the chain inside it.
  const dom = galleryPage();
  const send = load(dom);
  const snapshot = (await send({ action: 'getSnapshot' })).snapshot;
  const ref = label => new RegExp(`- ${label} \\[ref=(s\\d+e\\d+)\\]`).exec(snapshot)?.[1];
  const image = ref('img "2번 칸 그림"');
  assert.ok(image, snapshot);
  assert.equal(await readTarget(send, dom, `${image} >> xpath=..`), 'cell2');
  assert.equal(await readTarget(send, dom, `${image} >> .. >> ..`), 'grid');
  const button = ref('button "7번 칸"');
  assert.equal(await readTarget(send, dom, `${button} >> role=img`), 'cell7-img');
  assert.equal(await readTarget(send, dom, `${button} >> xpath=//img`), 'cell7-img');
  const result = await send({ action: 'hover', selector: `${image} >> xpath=..` });
  assert.equal(result.ok, true, JSON.stringify(result));
  assert.deepEqual(byId(dom, 'cell2').events, ['mouseover']);
  const missing = await send({ action: 'hover', selector: `${button} >> text=없음` });
  assert.equal(missing.code, 'not_found');

  // A ref the page does not know is stale, as on its own; one later in a chain is refused.
  for (const selector of ['e412 >> xpath=..', 's1e999 >> button', `s9${image.slice(2)} >> text=x`]) {
    const stale = await send({ action: 'hover', selector });
    assert.equal(stale.code, 'stale_ref', `${selector}: ${JSON.stringify(stale)}`);
  }
  const later = await send({ action: 'hover', selector: `#grid >> ${image}` });
  assert.equal(later.code, 'unsupported_selector');
  assert.match(later.error, /only start a >> chain/);

  // A chain starting at a ref whose element was removed is stale, not a miss.
  const cell7 = byId(dom, 'cell7');
  cell7.parentElement.childNodes.splice(cell7.parentElement.childNodes.indexOf(cell7), 1);
  cell7.isConnected = false;
  const removed = await send({ action: 'hover', selector: `${button} >> role=img` });
  assert.equal(removed.code, 'stale_ref', JSON.stringify(removed));
  assert.equal(removed.state.reason, 'element_removed');
  assert.equal(removed.state.ref, button);
}

async function testParentStepLeavesShadowRoot() {
  // #312: .. from a direct child of a shadow root is the shadow host, for a ref, CSS and a
  // scoped snapshot alike.
  for (const mode of ['open', 'closed']) {
    const dom = newsletterShadowPage(mode);
    const send = load(dom);
    const snapshot = (await send({ action: 'getSnapshot' })).snapshot;
    const form = /- form "Newsletter" \[ref=(s\d+e\d+)\]/.exec(snapshot)?.[1];
    assert.ok(form, `${mode}: ${snapshot}`);
    assert.equal(await readTarget(send, dom, `${form} >> ..`), 'host', mode);
    assert.equal(await readTarget(send, dom, '#newsletter >> ..'), 'host', mode);
    assert.equal(await readTarget(send, dom, `${form} >> .. >> ..`), 'body', mode);
    const hovered = await send({ action: 'hover', selector: `${form} >> ..` });
    assert.equal(hovered.ok, true, `${mode}: ${JSON.stringify(hovered)}`);
    assert.deepEqual(dom.host.events, ['mouseover'], mode);
    const container = await send({ action: 'getSnapshot', selector: `${form} >> ..` });
    assert.ok(!container.error, `${mode}: ${JSON.stringify(container)}`);
    assert.match(container.snapshot, /- form "Newsletter"/, mode);
    assert.match(container.snapshot, /- textbox "Email"/, mode);
  }

  // A slotted element's .. stays its light-DOM parent, not its slot, so a later step still
  // finds the slotted siblings.
  const dom = slottedCardPage();
  const send = load(dom);
  assert.equal(await readTarget(send, dom, '#card-title >> ..'), 'card');
  assert.equal(await readTarget(send, dom, 'text=Kettle >> .. >> button'), 'buy');
}

async function testRegexValuesAndQuotesInChains() {
  // A /…/ value is a regex only when flags (or nothing) follow its last /; otherwise text= is
  // lax text, as in Playwright.
  await hoverOnly('text=/api/users', 'endpoint');
  await hoverOnly('text=/API\\/USERS$/i', 'endpoint');
  const dom = galleryPage();
  const send = load(dom);
  const internal = await send({ action: 'hover', selector: 'internal:text=/api/users' });
  assert.equal(internal.code, 'unsupported_selector', JSON.stringify(internal));
  assert.equal((await send({ action: 'hover', selector: 'text=/api/x' })).code, 'not_found');

  // An apostrophe inside a regex, or inside a lax text= value, does not open a string; a
  // quoted >> stays part of its string. Regex flags ignore ASCII case.
  await hoverOnly("text=/don't/i >> nth=0", 'dont');
  await hoverOnly("text=don't STOP >> nth=0", 'dont');
  await hoverOnly("role=heading[name=/it's/i][level=2]", 'its');
  await hoverOnly("role=heading[name=/it's/i][level=2] >> nth=0", 'its');
  await hoverOnly('text="Next >> page"', 'chevron');
  await hoverOnly("text='Next >> page' >> nth=0", 'chevron');
  await hoverOnly('span:has-text("next >> page") >> nth=0', 'chevron');
  await hoverOnly('role=heading[name="It\'s here"] >> nth=0', 'its');
  const caseSensitive = await send({ action: 'hover', selector: "text=/don't/ >> nth=0" });
  assert.equal(caseSensitive.code, 'not_found', JSON.stringify(caseSensitive));
}

async function testScriptTextNeverMatchesAndShadowTextDoes() {
  // #240: script and style text is not page text, for regexes as for lax text, so the body
  // holding the script is never the smallest match. Shadow buttons match either way.
  const dom = captureShadowPage();
  const send = load(dom);
  for (const selector of ['text=/capture-host/', 'text=capture-host', 'internal:text=/attachShadow/',
    'text=/width: 160px/', 'text=/trackCapture/', 'internal:label=/trackCapture/']) {
    const result = await send({ action: 'hover', selector });
    assert.equal(result.code, 'not_found', `${selector}: ${JSON.stringify(result)}`);
  }
  for (const [selector, matches] of [['text=/capture/', 2], ['internal:text=/shadow capture$/', 2],
    ['text=capture', 3]]) {
    const result = await send({ action: 'hover', selector });
    assert.equal(result.code, 'ambiguous_target', `${selector}: ${JSON.stringify(result)}`);
    assert.equal(result.state.matches, matches, selector);
  }
  assert.equal((await send({ action: 'hover', selector: 'text=/capture/ >> nth=1' })).ok, true);
  assert.equal((await send({ action: 'hover', selector: 'text=/^Capture formats$/' })).ok, true);
  assert.equal((await send({ action: 'hover', selector: 'internal:label=/^Email$/' })).ok, true);
  const hovered = el => el.events.includes('mouseover');
  assert.deepEqual(dom.buttons.map(hovered), [false, true]);
  assert.deepEqual([dom.html, ...dom.html.descendants()].filter(hovered).map(el => el.id), ['heading', 'email']);
}

async function testXPathGuardCoversShadowRootsAndFrames() {
  // #240: a scope inside a shadow root evaluates XPath in that root, so a sensitive value
  // attribute or masked text there refuses XPath, scoped or not, before it runs.
  const probe = 'css=form.in-shadow >> xpath=.//input';
  let dom = shadowPage(h('input', { type: 'password', id: 'pw' }));
  let send = load(dom);
  const clean = await send({ action: 'hover', selector: probe });
  assert.equal(clean.ok, true, JSON.stringify(clean));
  assert.deepEqual(dom.xpaths, ['.//input']);
  const redacted = {
    password: () => h('input', { type: 'password', id: 'pw', value: 'hunter2' }),
    masked: () => h('span', { id: 'otp', 'data-mask': '' }, '483920'),
  };
  for (const [kind, field] of Object.entries(redacted)) {
    for (const selector of [probe, 'form.in-shadow >> xpath=.//span', 'xpath=//h2']) {
      dom = shadowPage(field());
      send = load(dom);
      const refused = await send({ action: 'hover', selector });
      assert.equal(refused.code, 'unsupported_selector', `${kind} ${selector}: ${JSON.stringify(refused)}`);
      assert.match(refused.error, /XPath on a page holding redacted text/);
      assert.deepEqual(dom.xpaths, [], `${kind} ${selector} never evaluated XPath`);
    }
  }

  // Same-origin frames: XPath runs in each frame document, which is checked with its shadow roots.
  dom = framePage(h('input', { type: 'password', id: 'pw' }));
  send = load(dom);
  const inFrame = await send({ action: 'hover', selector: 'form.in-frame >> xpath=.//input' });
  assert.equal(inFrame.ok, true, JSON.stringify(inFrame));
  assert.deepEqual(dom.xpaths, ['.//input']);
  const shadowInFrame = () => {
    const host = h('div', { id: 'widget' });
    new ShadowRoot(host, [h('b', { 'data-mask': '' }, '483920')]);
    return host;
  };
  for (const [kind, field] of Object.entries({ ...redacted, shadowInFrame })) {
    for (const selector of ['form.in-frame >> xpath=.//input', 'xpath=//h2']) {
      dom = framePage(h('input', { type: 'password', id: 'pw' }), field());
      send = load(dom);
      const refused = await send({ action: 'hover', selector });
      assert.equal(refused.code, 'unsupported_selector', `${kind} ${selector}: ${JSON.stringify(refused)}`);
      assert.deepEqual(dom.xpaths, [], `${kind} ${selector} never evaluated XPath`);
    }
  }
}

async function testSelectorListsAndScopedMisses() {
  // #240: a CSS list with Playwright pseudo-classes is a union, then strict.
  const dom = galleryPage();
  const send = load(dom);
  const both = await send({ action: 'hover',
    selector: 'button[aria-label="회의록 #68 저장"], button:has-text("#66")' });
  assert.equal(both.code, 'ambiguous_target', JSON.stringify(both));
  assert.equal(both.state.matches, 2);
  const list = 'button[aria-label="회의록 #69 저장"], button:has-text("회의록 #69 저장")';
  const missing = await send({ action: 'hover', selector: list });
  assert.equal(missing.code, 'not_found', JSON.stringify(missing));
  // A scoped snapshot miss is a not_found with a hint, not a bare "Selector not found".
  for (const action of ['getSnapshot', 'getAccessibilityTree']) {
    const scoped = await send({ action, selector: list });
    assert.equal(scoped.code, 'not_found', `${action}: ${JSON.stringify(scoped)}`);
    assert.equal(scoped.error, `Selector not found: ${list}`);
    assert.match(scoped.hint, /browser_snapshot/);
    assert.deepEqual(scoped.state, { selector: list });
  }
  const unsupported = await send({ action: 'getSnapshot', selector: 'button[aria-label="x"], button:near(#cell1)' });
  assert.equal(unsupported.code, 'unsupported_selector', JSON.stringify(unsupported));
}

async function testSelectorListNamesPlaywrightItems() {
  // #635: a comma list is CSS only; the error names its Playwright item and how to try it.
  const lists = {
    'a.delete, #rcmbtn_delete, text=Delete': ['`text=Delete` is a Playwright form',
      'Try each alternative in turn, or use `:is(a.delete, #rcmbtn_delete)` plus a separate `text=Delete`.'],
    'a.delete, text=Delete': ['`text=Delete` is a Playwright form',
      'Try each alternative in turn, or use `a.delete` plus a separate `text=Delete`.'],
    'button:has-text("#66"), role=button[name="a, b"]': ['`role=button[name="a, b"]` is a Playwright form',
      'Try each alternative in turn, or use `button:has-text("#66")` plus a separate `role=button[name="a, b"]`.'],
    '#cell1, xpath=//button, "저장"': ['`xpath=//button`, `"저장"` are Playwright forms',
      'Try each alternative in turn, or use `#cell1` plus a separate `xpath=//button`, `"저장"`.'],
    'css=#cell1, internal:label="Email"': ['`css=#cell1`, `internal:label="Email"` are Playwright forms',
      'Try each alternative in turn.'],
  };
  for (const [selector, [reason, hint]] of Object.entries(lists)) {
    const dom = galleryPage();
    const send = load(dom);
    for (const action of ['click', 'getSnapshot']) {
      const result = await send({ action, selector });
      assert.equal(result.code, 'unsupported_selector', `${selector}: ${JSON.stringify(result)}`);
      assert.equal(result.retryable, false);
      assert.equal(result.error, `Unsupported selector: a comma selector list is CSS only; ${reason}`, selector);
      assert.equal(result.hint, hint, selector);
    }
    assert.equal(dom.html.descendants().some(el => el.events.length), false, `${selector} dispatched nothing`);
  }
  // Commas inside quotes and brackets do not split the list, and other invalid CSS keeps its error.
  const send = load(galleryPage());
  const quoted = await send({ action: 'click', selector: '#missing, [aria-label="a, text=b"]' });
  assert.equal(quoted.code, 'not_found', JSON.stringify(quoted));
  const invalid = await send({ action: 'click', selector: 'div[, text=Delete' });
  assert.equal(invalid.error, 'Unsupported selector: it is not valid CSS');
  assert.match(invalid.hint, /text=.*role=.*>> chains/);
}

async function testMethodSelectorContractMatrix() {
  // #541: a valid action/snapshot selector is not automatically a query/wait selector.
  const dom = page();
  const send = load(dom);
  const snapshot = (await send({ action: 'getSnapshot' })).snapshot;
  const ref = /- button "2" \[ref=(s\d+e\d+)\]/.exec(snapshot)?.[1];
  assert.ok(ref, snapshot);
  const extended = ['button:text-is("2")', 'role=button[name="2"]', 'text="2"'];
  for (const selector of ['#p2', ref, ...extended]) {
    assert.equal((await send({ action: 'click', selector })).ok, true, selector);
    const scoped = await send({ action: 'getSnapshot', selector });
    assert.ok(!scoped.error, `${selector}: ${JSON.stringify(scoped)}`);
    assert.match(scoped.snapshot, /button "2"/);
  }
  assert.deepEqual(clicks(dom.pages), [0, 5, 0]);
  const extracted = await send({ action: 'query', selector: '#p2', fields: ['id'] });
  assert.deepEqual(extracted.items, [{ tag: 'button', id: 'p2' }]);
  // A ref is merely a CSS tag name to query, never a handle. Like an action's CSS miss, a type
  // selector no element can have is reported instead of an empty list (#691).
  const asRef = await send({ action: 'query', selector: ref });
  assert.equal(asRef.code, 'unsupported_selector', JSON.stringify(asRef));
  assert.equal(asRef.retryable, false);
  assert.match(asRef.hint, /snapshot refs/);
  const asAttribute = await send({ action: 'query', selector: `[ref=${ref}]` });
  assert.equal(asAttribute.code, 'unsupported_selector', JSON.stringify(asAttribute));
  assert.match(asAttribute.hint, /snapshot refs/);
  assert.deepEqual((await send({ action: 'query', selector: `${ref}, #p2`, fields: ['id'] })).items,
    [{ tag: 'button', id: 'p2' }], 'a list that matches is not refused');
  // Element waits resolve what actions resolve (#723); query stays CSS only.
  for (const selector of ['#p2', ref, ...extended, '#p2 >> nth=0']) {
    const waited = await send({ action: 'waitForElement', selector, timeout: 0 });
    assert.equal(waited.ok, true, `${selector}: ${JSON.stringify(waited)}`);
    assert.equal(waited.ref, ref);
  }
  for (const selector of [...extended, 'button:has-text("2")', '#p2 >> nth=0']) {
    const rejected = await send({ action: 'query', selector, timeout: 0 });
    assert.equal(rejected.code, 'unsupported_selector', JSON.stringify(rejected));
    assert.equal(rejected.retryable, false);
    assert.match(rejected.hint, /CSS/);
    assert.match(rejected.hint, /tab\.query/);
    // #780: a script passed an action's `>> nth=` chain. The hint says what a query does instead.
    assert.match(rejected.hint, /does not resolve :has-text, text=\/role=, >> chains or snapshot refs\./);
    // With the limit: a query lists 50 rows unless told, and an action's nth counts every match.
    assert.equal(rejected.hint.endsWith(' For the nth match, index the rows: tab.query(css, limit=500)[n].'),
      selector.includes('>> nth='), selector);
  }
  assert.deepEqual(clicks(dom.pages), [0, 5, 0], 'rejected forms never click');

  // Query stays in the current document; CSS waits and scoped snapshots see these other trees.
  for (const fixture of [() => newsletterShadowPage('closed'), () => framePage(h('input', { id: 'email' }))]) {
    const other = load(fixture());
    assert.deepEqual((await other({ action: 'query', selector: '#email' })).items, []);
    const waited = await other({ action: 'waitForElement', selector: '#email', timeout: 0 });
    assert.equal(waited.ok, true, JSON.stringify(waited));
    assert.ok(!(await other({ action: 'getSnapshot', selector: '#email' })).error);
    assert.equal((await other({ action: 'click', selector: waited.ref })).ok, true);
  }
}

// #723: wait_for(target=) takes the selectors click takes. CSS and refs keep the first visible
// match; the Playwright forms wait while nothing matches and are as strict as a click.
async function testElementWaitsResolveActionSelectors() {
  const appendLater = (dom, el, ms) => setTimeout(() => {
    el.parentElement = dom.body;
    dom.body.childNodes.push(el);
  }, ms);
  for (const selector of ["role=button[name='New']", 'text=New folder', 'button:has-text("New")']) {
    const dom = page();
    const send = load(dom);
    const button = h('button', { id: 'new' }, 'New folder');
    // A role= name is the whole name; this one is "New".
    if (selector.startsWith('role=')) button.attrs['aria-label'] = 'New';
    appendLater(dom, button, 30);
    const waited = await send({ action: 'waitForElement', selector, timeout: 2000, pollInterval: 10 });
    assert.equal(waited.ok, true, `${selector}: ${JSON.stringify(waited)}`);
    assert.equal(waited.found, true);
    assert.equal(waited.tag, 'button');
    assert.equal(waited.text, 'New folder');
    assert.ok(waited.elapsed >= 20, `${selector} waited for the button: ${waited.elapsed}`);
    assert.equal((await send({ action: 'click', selector: waited.ref })).ok, true);
    assert.deepEqual(clicks([button]), [1]);
  }

  const dom = page();
  const send = load(dom);
  // Plain CSS matching several elements still resolves to the first, as before.
  const css = await send({ action: 'waitForElement', selector: '.s', timeout: 0 });
  assert.equal(css.ok, true, JSON.stringify(css));
  assert.equal(css.ref, (await send({ action: 'waitForElement', selector: '.save > button', timeout: 0 })).ref);
  // An extended form with several matches fails at once, as the click after it would.
  for (const selector of ['text=저장', 'button:has-text("저장")']) {
    const start = Date.now();
    const ambiguous = await send({ action: 'waitForElement', selector, timeout: 2000, pollInterval: 10 });
    assert.equal(ambiguous.code, 'ambiguous_target', `${selector}: ${JSON.stringify(ambiguous)}`);
    assert.equal(ambiguous.retryable, false);
    assert.equal(ambiguous.state.matches, 2);
    assert.ok(Date.now() - start < 1000, 'an ambiguous wait does not run to its timeout');
    assert.equal((await send({ action: 'click', selector })).code, 'ambiguous_target');
    const first = await send({ action: 'waitForElement', selector, first: true, timeout: 0 });
    assert.equal(first.ok, true, JSON.stringify(first));
    assert.equal(first.ref, css.ref);
  }
  // A hidden match is not one of several, as for click; a hidden only match is not waited for.
  dom.saves[0].attrs.hidden = '';
  const visible = await send({ action: 'waitForElement', selector: 'text=저장', timeout: 0 });
  assert.equal(visible.ok, true, JSON.stringify(visible));
  assert.equal(visible.ref, (await send({ action: 'waitForElement', selector: '#last-save', timeout: 0 })).ref);
  dom.saves[1].attrs.hidden = '';
  const hidden = await send({ action: 'waitForElement', selector: 'text=저장', timeout: 0 });
  assert.equal(hidden.found, false, JSON.stringify(hidden));
  assert.deepEqual(clicks(dom.saves), [0, 0]);

  // Malformed selectors fail at once with unsupported_selector, which repeating cannot fix.
  for (const [selector, hint] of [['button:near(#p1)', /Playwright forms Kitsune resolves/],
    ['text=저장 >> ', /Playwright forms Kitsune resolves/], ['button[', /tab\.wait_for.*wait=True/]]) {
    const start = Date.now();
    const rejected = await send({ action: 'waitForElement', selector, timeout: 2000, pollInterval: 10 });
    assert.equal(rejected.code, 'unsupported_selector', `${selector}: ${JSON.stringify(rejected)}`);
    assert.equal(rejected.retryable, false);
    assert.match(rejected.hint, hint);
    assert.ok(Date.now() - start < 1000, `${selector} failed at once`);
  }

  // A wait that runs out keeps its timed-out shape.
  const timedOut = await send({ action: 'waitForElement', selector: "role=button[name='Missing']",
    timeout: 50, pollInterval: 10 });
  assert.equal(timedOut.ok, false, JSON.stringify(timedOut));
  assert.equal(timedOut.found, false);
  assert.equal(timedOut.selector, "role=button[name='Missing']");
  assert.ok(timedOut.elapsed >= 50);
  assert.match(timedOut.error, /^Timed out after 50ms waiting for "role=button\[name='Missing'\]"$/);
  assert.equal(timedOut.code, undefined);
}

async function testPlainCssIsUnchanged() {
  const dom = page();
  const send = load(dom);
  assert.equal((await send({ action: 'click', selector: '#p2' })).ok, true);
  assert.deepEqual(clicks(dom.pages), [0, 1, 0]);
  assert.equal((await send({ action: 'click', selector: '.s' })).code, 'ambiguous_target');
  const missing = await send({ action: 'click', selector: '#missing' });
  assert.equal(missing.code, 'not_found');
  assert.equal(missing.retryable, true);
  // One rendered match among hidden ones is the target, for CSS too.
  assert.equal((await send({ action: 'click', selector: 'option, #p1' })).ok, true);
  assert.deepEqual(clicks([dom.nativeOption, ...dom.pages]), [0, 1, 1, 0]);
  // A page's own ref attribute still matches (#691 refuses [ref=e12] only when it matches nothing).
  const own = page();
  own.pages[2].setAttribute('ref', 'e12');
  const sendOwn = load(own);
  assert.equal((await sendOwn({ action: 'click', selector: '[ref=e12]' })).ok, true);
  assert.equal((await sendOwn({ action: 'click', selector: 'button[ref="e12"]' })).ok, true);
  assert.deepEqual(clicks(own.pages), [0, 0, 2]);
  assert.deepEqual((await sendOwn({ action: 'query', selector: '[ref=e12]', fields: ['id'] })).items,
    [{ tag: 'button', id: 'p12' }]);
}

async function testEquivalentMatchesAreOneTarget() {
  // #573: click and hover act on the first of several links to one URL, and say so.
  const job = 'a[href="https://jobs.example/jobs/46/"]';
  const { dom, send, result: clicked } = await clickOnly(job, d => d.html.querySelector('#job-title'), equivalentPage);
  assert.equal(clicked.matches, 2, JSON.stringify(clicked));
  assert.equal(clicked.same_href, true);
  assert.equal(clicked.text, 'Data Science Intern');
  const hovered = await send({ action: 'hover', selector: job });
  assert.deepEqual([hovered.ok, hovered.matches, hovered.same_href], [true, 2, true], JSON.stringify(hovered));
  assert.ok(dom.html.querySelector('#job-title').events.includes('mouseover'));
  assert.ok(!dom.html.querySelector('#job-view').events.includes('mouseover'));
  const waited = await send({ action: 'click', selector: job, wait: true, timeout: 1000 });
  assert.equal(waited.matches, 2, JSON.stringify(waited));
  // One match reports no choice, and first: true takes the first match without one.
  assert.ok(!('matches' in await send({ action: 'click', selector: '#job-view' })));
  assert.ok(!('matches' in await send({ action: 'click', selector: job, first: true })));

  // text= prefers the one match that is better: exact text, a control, or both.
  const preferred = [
    ['text=View Student Schedule', 'schedule-link', ['exact_text', 'interactive']],
    ['text=view student schedule', 'schedule-link', ['exact_text', 'interactive']],
    ['text=Air Seoul', 'air', ['exact_text']],
    ['text=Reports', 'reports-button', ['interactive']],
    // The smallest element holding the text is a span inside the button.
    ['text=Pay now', 'pay-text', ['exact_text', 'interactive']],
    // Quoted text matches whole text only, so the control decides.
    ['text="Close"', 'close-button', ['interactive']],
    ['"Close"', 'close-button', ['interactive']],
    ['body >> text=Air Seoul', 'air', ['exact_text']],
  ];
  for (const [selector, id, why] of preferred) {
    const { result } = await clickOnly(selector, d => d.html.querySelector('#' + id), equivalentPage);
    assert.equal(result.matches, 2, `${selector}: ${JSON.stringify(result)}`);
    assert.deepEqual(result.preferred, why, selector);
    const hover = await load(equivalentPage())({ action: 'hover', selector });
    assert.deepEqual([hover.ok, hover.matches, hover.preferred], [true, 2, why], `${selector}: ${JSON.stringify(hover)}`);
  }

  // Still ambiguous: links that differ or go nowhere, equally good text, different links.
  const ambiguous = [
    ['a[href="https://jobs.example/blank"]', 2], ['a[href="https://jobs.example/handler"]', 2],
    ['a[href="https://jobs.example/posts/1"]', 2], ['a[href="https://jobs.example/report.pdf"]', 2],
    ['a[href="#"]', 2], ['a[href="javascript:void(0)"]', 2], ['#other1, #other2', 2],
    ['text=Edit', 2], ['text="Edit"', 2], ['text=Save', 2], ['h3 a', 60],
    // The preference belongs to the text engine, not to :has-text() or role=.
    ['h2:has-text("Close"), button:has-text("Close")', 2], ['#schedule-heading, #schedule-link', 2],
  ];
  for (const [selector, matches] of ambiguous) {
    for (const action of ['click', 'hover']) {
      const page = equivalentPage();
      const result = await load(page)({ action, selector });
      assert.equal(result.code, 'ambiguous_target', `${action} ${selector}: ${JSON.stringify(result)}`);
      assert.equal(result.state.matches, matches, selector);
      assert.equal(result.state.candidates.length, Math.min(matches, 5), selector);
      assert.ok(page.html.descendants().every(el => el.events.length === 0), `${action} ${selector} dispatched nothing`);
    }
  }

  // Every other action stays strict on the same matches.
  const strict = [
    ['fill', { selector: 'input', value: 'x' }], ['type', { selector: 'input', text: 'x' }],
    ['doubleClick', { selector: job }], ['keypress', { selector: job, key: 'Enter' }],
    ['focusElement', { selector: job }], ['screenPoint', { selector: job, click: true }],
    ['drag', { from: job, to: '#pay' }], ['doubleClick', { selector: 'text=View Student Schedule' }],
    ['keypress', { selector: 'text=View Student Schedule', key: 'Enter' }],
    // Ask-before-act inspects strictly unless the bridge says the action is a click.
    ['describeTarget', { selector: job }], ['describeTarget', { selector: job, key: 'Enter', equivalent: false }],
  ];
  for (const [action, params] of strict) {
    const page = equivalentPage();
    const result = await load(page)({ action, ...params });
    assert.equal(result.code, 'ambiguous_target', `${action}: ${JSON.stringify(result)}`);
    assert.equal(result.state.matches, 2, action);
    assert.ok(page.html.descendants().every(el => el.events.length === 0 && !el.value), `${action} dispatched nothing`);
  }
  // For a click, the inspection describes the element the click acts on.
  const described = await send({ action: 'describeTarget', selector: job, equivalent: true });
  assert.deepEqual([described.tag, described.text], ['a', 'Data Science Intern'], JSON.stringify(described));
  const schedule = await send({ action: 'describeTarget', selector: 'text=View Student Schedule', equivalent: true });
  assert.deepEqual([schedule.tag, schedule.text], ['a', 'View Student Schedule'], JSON.stringify(schedule));
}

async function testDiagnosticRootScans() {
  const host = h('div', {}), nested = h('div', {});
  const outer = new ShadowRoot(host, [nested]);
  const body = h('body', {}, host);
  const send = load({ body, html: h('html', {}, body) });
  let scans = 0;
  const query = outer.querySelectorAll.bind(outer);
  outer.querySelectorAll = selector => {
    if (selector === '*') scans++;
    return query(selector);
  };
  // One scan for the missing selector and one for all suggested alternatives, not one per tag.
  const miss = await send({ action: 'getSnapshot', selector: 'button[aria-label="Added"]' });
  assert.equal(miss.code, 'not_found');
  assert.equal(scans, 2);

  // Attaching a closed root between messages must invalidate the earlier negative result.
  const button = h('div', { role: 'button', 'aria-label': 'Added' });
  new ShadowRoot(nested, [button], 'closed');
  const next = await send({ action: 'getSnapshot', selector: 'button[aria-label="Added"]' });
  assert.match(next.hint, /\[role=button\]/);
  scans = 0;
  const found = await send({ action: 'waitForElement', selector: '[role=button]', timeout: 0 });
  assert.equal(found.found, true);
  assert.equal(scans, 1);
  assert.deepEqual(clicks([button]), [0]);
}

// #840: implicit snapshot roles and role/tag collisions on CSS misses, even when the tag exists elsewhere.
async function testImplicitRolesAndRoleTagCollisionHints() {
  const head = h('head', {}, h('link', { rel: 'stylesheet', href: '/app.css' }));
  const aside = h('aside', { id: 'side' }, h('a', { href: '#inside' }, 'Inside'));
  const demoLink = h('a', { id: 'test-link', href: '#test' }, 'Test');
  const nativeBtn = h('button', { id: 'native-btn' }, 'Other');
  const roleBtn = h('div', { id: 'role-btn', role: 'button', 'aria-label': 'Item: Demo' }, 'Demo');
  const hiddenAside = h('aside', { hidden: '' }, 'Hidden side');
  const hiddenLink = h('a', { href: '#hidden', style: 'display: none' }, 'Hidden link');
  const hiddenRoleBtn = h('div', { role: 'button', 'aria-label': 'Hidden btn', 'aria-hidden': 'true' }, 'H');
  const maskedRoleBtn = h('div', { role: 'button', 'aria-label': 'Secret btn',
    style: '-webkit-text-security: disc' }, 'Secret');
  const body = h('body', {},
    h('main', { id: 'main' },
      aside,
      demoLink,
      nativeBtn,
      h('section', { id: 'panel' }, roleBtn),
      h('section', { id: 'other' }, h('p', {}, 'Nothing here')),
      h('nav', { id: 'nav' }, h('a', { href: '#nav' }, 'Nav')),
      hiddenLink, hiddenRoleBtn, maskedRoleBtn,
    ));
  const dom = { html: h('html', {}, head, body), body };
  const send = load(dom);

  // 1. Implicit landmark: <aside> -> complementary gives aside (and role=complementary for actions),
  // NEVER nonexistent [role=complementary], and CSS only for query.
  const snapMiss = await send({ action: 'getSnapshot', selector: 'complementary' });
  assert.equal(snapMiss.code, 'not_found', JSON.stringify(snapMiss));
  assert.match(snapMiss.hint, /use aside in CSS, or role=complementary\./);
  assert.doesNotMatch(snapMiss.hint, /\[role=complementary\]/);
  const queryComp = await send({ action: 'query', selector: 'complementary', fields: ['id'] });
  assert.deepEqual(queryComp.items, []);
  assert.match(queryComp.hint, /use aside\./);
  assert.doesNotMatch(queryComp.hint, /role=/);
  assert.doesNotMatch(queryComp.hint, /\[role=complementary\]/);
  // Verified alternatives actually succeed.
  assert.deepEqual((await send({ action: 'query', selector: 'aside', fields: ['id'] })).items,
    [{ tag: 'aside', id: 'side' }]);
  assert.equal('hint' in (await send({ action: 'query', selector: 'aside', fields: ['id'] })), false);
  assert.ok((await send({ action: 'getSnapshot', selector: 'role=complementary' })).snapshot);

  // Ancestor implicit role preserves descendant tag and reports the replaced ancestor tag.
  const queryNested = await send({ action: 'query', selector: 'complementary a', fields: ['href'] });
  assert.deepEqual(queryNested.items, []);
  assert.match(queryNested.hint, /matching <aside>.*use aside a\./);
  assert.doesNotMatch(queryNested.hint, /role=/);

  // 2. Role/tag collision with head <link>: link[href="#test"] -> a[href="#test"], preserving [href].
  const linkMiss = await send({ action: 'click', selector: 'link[href="#test"]' });
  assert.equal(linkMiss.code, 'not_found', JSON.stringify(linkMiss));
  assert.match(linkMiss.hint, /use a\[href="#test"\]\./);
  assert.doesNotMatch(linkMiss.hint, /role=link/);
  assert.deepEqual(demoLink.events, [], 'no automatic dispatch on miss');
  const queryLink = await send({ action: 'query', selector: 'link[href="#test"]', fields: ['id'] });
  assert.deepEqual(queryLink.items, []);
  assert.match(queryLink.hint, /use a\[href="#test"\]\./);
  assert.doesNotMatch(queryLink.hint, /role=/);
  assert.equal((await send({ action: 'click', selector: 'a[href="#test"]' })).ok, true);
  assert.equal(demoLink.events.filter(e => e === 'click').length, 1);

  // 3. Role/tag collision with native <button> elsewhere: button[aria-label="Item: Demo"] ->
  // [role=button][aria-label="Item: Demo"] in CSS, or role=button[name="Item: Demo"] for actions; CSS only for query.
  const btnMiss = await send({ action: 'click', selector: 'button[aria-label="Item: Demo"]' });
  assert.equal(btnMiss.code, 'not_found', JSON.stringify(btnMiss));
  assert.match(btnMiss.hint, /use \[role=button\]\[aria-label="Item: Demo"\] in CSS, or role=button\[name="Item: Demo"\]\./);
  assert.deepEqual(roleBtn.events, [], 'no automatic dispatch on miss');
  assert.deepEqual(nativeBtn.events, [], 'native button untouched');
  const queryBtn = await send({ action: 'query', selector: 'button[aria-label="Item: Demo"]', fields: ['id'] });
  assert.deepEqual(queryBtn.items, []);
  assert.match(queryBtn.hint, /use \[role=button\]\[aria-label="Item: Demo"\]\./);
  assert.doesNotMatch(queryBtn.hint, /role=button\[name=/);
  // Scoped version preserves scope.
  const scopedBtnMiss = await send({ action: 'click', selector: '#panel button[aria-label="Item: Demo"]' });
  assert.equal(scopedBtnMiss.code, 'not_found');
  assert.match(scopedBtnMiss.hint,
    /use #panel \[role=button\]\[aria-label="Item: Demo"\] in CSS, or #panel >> role=button\[name="Item: Demo"\]\./);
  assert.equal((await send({ action: 'click', selector: 'role=button[name="Item: Demo"]' })).ok, true);
  assert.equal(roleBtn.events.filter(e => e === 'click').length, 1);

  // Negative controls: unrelated tag, no matching attribute value, out of scope, hidden, masked, successful CSS.
  for (const selector of [
    'foobar',
    'span[aria-label="Item: Demo"]',
    'link[href="#nope"]',
    'button[aria-label="Nope"]',
    '#other complementary',
    '#nav link[href="#test"]',
    '#other button[aria-label="Item: Demo"]',
    'link[href="#hidden"]',
    'button[aria-label="Hidden btn"]',
    'button[aria-label="Secret btn"]',
  ]) {
    const res = await send({ action: 'click', selector });
    assert.equal(res.code, 'not_found', `${selector}: ${JSON.stringify(res)}`);
    assert.match(res.hint, /No element matches; take a new browser_snapshot/, `${selector}: ${res.hint}`);
    const q = await send({ action: 'query', selector, fields: ['id'] });
    assert.equal('hint' in q, false, `query ${selector} should have no hint: ${JSON.stringify(q)}`);
  }
  // Hidden-only implicit landmark is never suggested.
  const hiddenBody = h('body', {}, hiddenAside);
  const sendHidden = load({ html: h('html', {}, hiddenBody), body: hiddenBody });
  assert.match((await sendHidden({ action: 'getSnapshot', selector: 'complementary' })).hint,
    /No element matches; take a new browser_snapshot/);
  assert.equal('hint' in (await sendHidden({ action: 'query', selector: 'complementary' })), false);

  // Negative control: multiple candidates (implicit duplicates, multiple tags for heading, explicit duplicates).
  const dupBody = h('body', {},
    h('aside', {}, 'A'), h('aside', {}, 'B'),
    h('h1', {}, 'H1'), h('h2', {}, 'H2'),
    h('a', { href: '#dup' }, 'L1'), h('a', { href: '#dup' }, 'L2'),
    h('button', {}, 'Native'),
    h('div', { role: 'button', 'aria-label': 'Dup' }, 'D1'),
    h('div', { role: 'button', 'aria-label': 'Dup' }, 'D2'));
  const sendDup = load({ html: h('html', {}, h('head', {}, h('link', { href: '/x.css' })), dupBody), body: dupBody });
  for (const selector of ['complementary', 'heading', 'link[href="#dup"]', 'button[aria-label="Dup"]']) {
    const res = await sendDup({ action: 'click', selector });
    assert.equal(res.code, 'not_found', selector);
    assert.match(res.hint, /No element matches; take a new browser_snapshot/, `${selector}: ${res.hint}`);
    assert.equal('hint' in (await sendDup({ action: 'query', selector })), false, `query ${selector}`);
  }

  // #628 compatibility: bare role tag with no native tag and explicit role attributes still reports count,
  // while respecting scope.
  const cardsBody = h('body', {},
    h('aside', {}, 'Side'),
    h('main', {},
      h('div', { role: 'article' }, 'Card 1'),
      h('div', { role: 'article' }, 'Card 2')));
  const sendCards = load({ html: h('html', {}, cardsBody), body: cardsBody });
  for (const selector of ['article', 'main article']) {
    const q = await sendCards({ action: 'query', selector });
    assert.match(q.hint, /2 elements have role="article"/, selector);
    assert.ok(q.hint.endsWith('use [role=article].'), q.hint);
  }
  assert.equal('hint' in (await sendCards({ action: 'query', selector: 'aside article' })), false,
    'out-of-scope #628 tag gives no hint');
  const nthClick = await sendCards({ action: 'click', selector: 'article >> nth=0' });
  assert.equal(nthClick.code, 'not_found');
  assert.ok(nthClick.hint.includes('[role=article] in CSS, or role=article.'), nthClick.hint);
}

// #842: on simple text= misses, distinguish an icon button's accessible name from visible DOM text.
async function testTextMissIconButtonNameHint() {
  const addBtn = h('button', { id: 'add-btn', 'aria-label': 'Add' }, h('svg', {}));
  const roleClose = h('div', { id: 'close-btn', role: 'button', 'aria-label': 'Close' }, h('svg', {}));
  const titleBtn = h('button', { id: 'title-btn', title: 'Archive' }, h('svg', {}));
  const svgTitleBtn = h('button', { id: 'svg-title-btn' }, h('svg', {}, h('title', {}, 'Refresh')));
  const visibleBtn = h('button', { id: 'save-btn' }, 'Save');
  const partialBtn = h('button', { id: 'partial-btn', 'aria-label': 'Add item' }, h('svg', {}));
  const linkOnly = h('a', { id: 'only-link', href: '#go', 'aria-label': 'OnlyLink' }, h('svg', {}));
  const hiddenBtn = h('button', { id: 'hidden-btn', 'aria-label': 'HiddenAct', hidden: '' }, h('svg', {}));
  const displayNoneBtn = h('button', { id: 'none-btn', 'aria-label': 'NoneAct', style: 'display: none' }, h('svg', {}));
  const ariaHiddenBtn = h('button', { id: 'ah-btn', 'aria-label': 'AriaHiddenAct', 'aria-hidden': 'true' }, h('svg', {}));
  const maskedSvgBtn = h('button', { id: 'masked-svg' },
    h('svg', {}, h('title', { style: '-webkit-text-security: disc' }, 'hunter2')));
  const maskedRegionBtn = h('div', { contenteditable: 'true', style: '-webkit-text-security: disc' },
    h('button', { id: 'masked-region-btn', 'aria-label': 'SecretEdit' }, h('svg', {})));
  const sidebarDup = h('button', { id: 'side-dup', 'aria-label': 'Filter' }, h('svg', {}));
  const mainDup = h('button', { id: 'main-dup', 'aria-label': 'Filter' }, h('svg', {}));
  const body = h('body', {},
    h('aside', { id: 'sidebar' }, addBtn, sidebarDup),
    h('main', { id: 'main' }, roleClose, titleBtn, svgTitleBtn, visibleBtn, partialBtn, linkOnly,
      hiddenBtn, displayNoneBtn, ariaHiddenBtn, maskedSvgBtn, maskedRegionBtn, mainDup),
    h('div', { id: 'empty' }, h('span', {}, 'Nothing')));
  const dom = { html: h('html', {}, body), body };
  const send = load(dom);

  // Positive: unquoted, case-insensitive, quoted, single-quoted, role=button, title, svg title.
  for (const [selector, expectedRole] of [
    ['text=Add', 'role=button[name="Add"]'],
    ['text=add', 'role=button[name="Add"]'],
    ['text="Add"', 'role=button[name="Add"]'],
    ["text='Add'", 'role=button[name="Add"]'],
    ['text="add"i', 'role=button[name="Add"]'],
    ['text=Close', 'role=button[name="Close"]'],
    ['text=Archive', 'role=button[name="Archive"]'],
    ['text=Refresh', 'role=button[name="Refresh"]'],
  ]) {
    const res = await send({ action: 'click', selector });
    assert.equal(res.code, 'not_found', `${selector}: ${JSON.stringify(res)}`);
    assert.match(res.hint, /visible DOM text.*accessible name/i, `${selector}: ${res.hint}`);
    assert.ok(res.hint.includes(`use its snapshot ref or ${expectedRole}.`), `${selector}: ${res.hint}`);
  }
  assert.ok(body.descendants().every(el => el.events.length === 0), 'zero events dispatched on text= misses');

  // Positive scoped: duplicate on full page, but unique inside #sidebar.
  const scopedRes = await send({ action: 'click', selector: '#sidebar >> text=Filter' });
  assert.equal(scopedRes.code, 'not_found', JSON.stringify(scopedRes));
  assert.ok(scopedRes.hint.includes('use its snapshot ref or #sidebar >> role=button[name="Filter"].'),
    scopedRes.hint);
  assert.equal((await send({ action: 'click', selector: '#sidebar >> role=button[name="Filter"]' })).ok, true);
  assert.deepEqual([sidebarDup.events.filter(e => e === 'click').length,
    mainDup.events.filter(e => e === 'click').length], [1, 0]);

  // Verified suggested selector works when caller uses it.
  assert.equal((await send({ action: 'click', selector: 'role=button[name="Add"]' })).ok, true);
  assert.equal(addBtn.events.filter(e => e === 'click').length, 1);

  // Normal visible text succeeds normally without miss diagnostics.
  assert.equal((await send({ action: 'click', selector: 'text=Save' })).ok, true);
  assert.equal(visibleBtn.events.filter(e => e === 'click').length, 1);

  // Negative controls: absent, partial substring, strict wrong case, regex, duplicate, hidden,
  // out of scope, non-button, redacted.
  for (const selector of [
    'text=Missing',
    'text=Add it',
    'text="add"',
    'text=/Add/i',
    'text=Filter',
    'text=HiddenAct',
    'text=NoneAct',
    'text=AriaHiddenAct',
    '#empty >> text=Add',
    '#missing >> text=Add',
    'text=OnlyLink',
    'text=hunter2',
    'text=SecretEdit',
  ]) {
    const res = await send({ action: 'click', selector });
    assert.equal(res.code, 'not_found', `${selector}: ${JSON.stringify(res)}`);
    assert.match(res.hint, /No element matches; take a new browser_snapshot/, `${selector}: ${res.hint}`);
  }

  // Bounded cap: pages with more than 500 buttons skip scanning without guessing.
  const manyButtons = Array.from({ length: 505 }, (_, i) =>
    h('button', { 'aria-label': i === 0 ? 'UniqueOne' : `Btn ${i}` }, h('svg', {})));
  const hugeBody = h('body', {}, ...manyButtons);
  const sendHuge = load({ html: h('html', {}, hugeBody), body: hugeBody });
  const capped = await sendHuge({ action: 'click', selector: 'text=UniqueOne' });
  assert.equal(capped.code, 'not_found');
  assert.match(capped.hint, /No element matches; take a new browser_snapshot/);
}

(async () => {
  await testReportedSelectorsResolve();
  await testPlaywrightSelectorsStayStrict();
  await testAmbiguousSectionAndRowLabels();
  await testAmbiguityOmitsUnsafeOrSharedContext();
  await testTextIsReadRedacted();
  await testSelectorCorrectionsAreHintsOnly();
  await testUnsupportedSyntaxIsNotRetryable();
  await testPlainCssIsUnchanged();
  await testMethodSelectorContractMatrix();
  await testElementWaitsResolveActionSelectors();
  await testImagesMatchByAlternativeName();
  await testRoleButtonNamesWhatSnapshotsListAsButton();
  await testRemainingPlaywrightForms();
  await testRefStartsChain();
  await testParentStepLeavesShadowRoot();
  await testSelectorListsAndScopedMisses();
  await testSelectorListNamesPlaywrightItems();
  await testRegexValuesAndQuotesInChains();
  await testXPathGuardCoversShadowRootsAndFrames();
  await testScriptTextNeverMatchesAndShadowTextDoes();
  await testEquivalentMatchesAreOneTarget();
  await testDiagnosticRootScans();
  await testImplicitRolesAndRoleTagCollisionHints();
  await testTextMissIconButtonNameHint();
  console.log('Playwright selector checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
