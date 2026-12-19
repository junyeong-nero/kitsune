// Run with: node tests/find_query_scoring.cjs (no browser or npm dependencies).
// Issue #152: browser_find scores query terms, so descriptive queries find their target
// and unmatched elements (such as a header nav) never pass the filter.
// Issue #779: a field is found by its label or the caption beside it, and nested matches are
// listed once. What the review of #792 found is at the end: text inside a dialog or a focusable
// wrapper, a wrapper's own text, a select's caption, ties, a long aria-labelledby, and the cost.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const MARKER = 'KITSUNE_FAKE';
const CANDIDATE_TAGS = new Set(['A', 'BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'LABEL', 'H1', 'H2', 'H3',
  'H4', 'H5', 'H6', 'P', 'SPAN', 'DIV', 'LI', 'TD', 'TH', 'IMG']);

class Element {
  // nodes: strings (text nodes) and Elements, in document order.
  constructor(tagName, attrs = {}, nodes = [], props = {}) {
    Object.assign(this, { tagName, attrs, nodeType: 1, isConnected: true, id: '' }, props);
    this.childNodes = nodes.map(node => typeof node === 'string' ? { nodeType: 3, textContent: node } : node);
    this.children = this.childNodes.filter(node => node.nodeType === 1);
    this.children.forEach(child => { child.parentElement = this; });
  }
  get firstElementChild() { return this.children[0] || null; }
  get textContent() { return this.childNodes.map(node => node.textContent).join(''); }
  get descendants() { return this.children.flatMap(child => [child, ...child.descendants]); }
  get siblings() { return this.parentElement?.children || []; }
  get previousElementSibling() { return this.siblings[this.siblings.indexOf(this) - 1] || null; }
  get nextElementSibling() { return this.siblings[this.siblings.indexOf(this) + 1] || null; }
  contains(other) { for (let node = other; node; node = node.parentElement) if (node === this) return true; return false; }
  // Only what a label search asks for: the fields, or the controls, inside this element.
  querySelectorAll(selector) {
    if (selector === 'input, select, textarea') {
      return this.descendants.filter(el => ['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName));
    }
    if (!selector.startsWith('a, button, input, select, textarea,')) return [];
    counted.controls += this.descendants.length;
    return this.descendants.filter(el => ['A', 'BUTTON', 'INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName) ||
      ['role', 'onclick', 'tabindex'].some(name => el.hasAttribute(name)));
  }
  getAttribute(key) { return this.attrs[key] ?? null; }
  hasAttribute(key) { return key in this.attrs; }
  matches() { return false; }
  closest() { return null; }
  getBoundingClientRect() { return { x: 0, y: 0, width: 100, height: 30 }; }
}
const counted = { controls: 0 };  // elements a search for controls has walked
const h = (tagName, attrs, ...nodes) => new Element(tagName, attrs, nodes);
const field = (tagName, attrs, props, nodes = []) => new Element(tagName, attrs, nodes, props);

// The content script on a page with this body: find(query).
function page(body) {
  let listener;
  const context = vm.createContext({
    console, crypto: webcrypto, CSS: { escape: x => x }, setTimeout,
    Event: class { constructor(type, options) { Object.assign(this, { type }, options); } },
    HTMLInputElement: class {}, HTMLTextAreaElement: class {},
    window: { getComputedStyle: () => ({ display: 'block', visibility: 'visible', getPropertyValue: () => '' }) },
    document: { body,
      getElementById: id => body.descendants.find(el => el.id === id) || null,
      querySelector: () => null,
      // Only find's candidate list matches; natural-language queries match no CSS selector.
      querySelectorAll: selector => selector.startsWith('a, button, input')
        ? body.descendants.filter(el => CANDIDATE_TAGS.has(el.tagName) || el.hasAttribute('role')) : [],
    },
    browser: { runtime: { onMessage: { addListener: fn => { listener = fn; } },
      sendMessage: () => Promise.resolve(null) } },
  });
  vm.runInContext(fs.readFileSync('extension/content/content.js', 'utf8'), context);
  return query => new Promise(resolve => listener({ action: 'find', query }, {}, resolve));
}

(async () => {
  const nav = h('NAV', {}, ...['Sign in', 'Store', 'Home', 'Discovery Queue', 'Wishlist', 'Points Shop',
    '홈', '신작', '인기', '할인'].map(text => h('A', { href: '#' }, text)));
  const reviewType = new Element('BUTTON', { 'aria-haspopup': 'listbox' }, ['Review Type'], { id: 'review-type' });
  const koreanReviewType = new Element('BUTTON', {}, ['리뷰 유형'], { id: 'filter-ko' });
  const search = field('INPUT', {}, { id: 'search', type: 'search', placeholder: 'Search the store', value: '' });
  const sort = new Element('SELECT', { 'aria-label': 'Sort by' }, [], { id: 'sort', value: 'helpful' });
  const password = field('INPUT', { 'aria-label': 'Password' },
    { id: 'password', type: 'password', value: `${MARKER}_PASSWORD_000` });
  const main = h('MAIN', {},
    h('H2', {}, 'Customer reviews'),
    h('DIV', {}, reviewType, h('BUTTON', {}, 'Playtime'), h('BUTTON', {}, 'Language'), koreanReviewType),
    h('P', {}, 'Showing 1,234 reviews that match the filters above'),
    search, sort, password);
  // #779: a design tool's sidebar. A caption in nested wrappers beside an unnamed field with a
  // one-letter label, and a button whose text is in a span.
  const captioned = (caption, letter, id) => h('DIV', { class: 'field' },
    h('DIV', {}, h('DIV', {}, h('SPAN', {}, caption))),
    h('DIV', {}, h('SPAN', {}, letter), field('INPUT', {}, { id, type: 'number', value: '1' })));
  const sidebar = h('ASIDE', {},
    h('DIV', { class: 'row' }, captioned('Opacity', 'O', 'opacity-field'), captioned('Blur radius', 'B', 'blur-field')),
    h('DIV', {}, h('BUTTON', {}, h('SPAN', {}, 'Apply blur'))));
  const body = h('BODY', {}, nav, main, sidebar);

  const find = page(body);
  const navTexts = new Set(nav.children.map(link => link.textContent));
  const assertNoNav = (query, found) => {
    const leaked = found.results.filter(result => navTexts.has(result.text)).map(result => result.text);
    assert.equal(leaked.join(), '', `${query} returns unmatched header links`);
  };

  // Descriptive queries, with filler words, role words and a quoted label, find their target first.
  for (const [query, selector] of [
    ["'Review Type' dropdown button in Customer reviews filters", '#review-type'],
    ['Review Type dropdown', '#review-type'],
    ['리뷰 유형 드롭다운', '#filter-ko'],
    ['search bar', '#search'],
    ['sort dropdown', '#sort'],
  ]) {
    const found = await find(query);
    assert.equal(found.results[0]?.selector, selector, `${query}: ${JSON.stringify(found.results)}`);
    assertNoNav(query, found);
    assert.equal(found.hint, undefined, query);
  }

  // Text matches outrank a container whose text runs the labels together.
  const reviewsText = await find('text Showing N reviews that match the filters');
  assert.equal(reviewsText.results[0].tag, 'p', JSON.stringify(reviewsText.results));
  assertNoNav('reviews text', reviewsText);

  // Nothing matches: no interactive fallback, just a hint. A role word alone is no match.
  for (const query of ['xyzzy frobnicate', 'xyzzy button']) {
    const found = await find(query);
    assert.equal(found.results.length, 0, query);
    assert.match(found.hint, /No element matches/, query);
  }

  // A sensitive value is never matched: its words find the field only by its label, exactly
  // as a decoy with the same label does, and the value's own words find nothing.
  const secret = await find(`${MARKER}_PASSWORD_000`);
  const decoy = await find('KITSUNE_DECOY_PASSWORD_000');
  assert.ok(!JSON.stringify(secret).includes(MARKER), 'find leaks the password value');
  const summary = found => Array.from(found.results, ({ selector, text, score }) => [selector, text, score]);
  assert.deepEqual(summary(secret), summary(decoy));
  assert.deepEqual(summary(secret), [['#password', '', summary(secret)[0][2]]]);
  assert.equal((await find(MARKER)).results.length, 0);

  // #779: the field a caption stands beside is first, with the caption as its label, then the
  // caption's innermost element. The wrappers that repeat the caption's text are not listed.
  const listed = async query => Array.from((await find(query)).results, r => [r.tag, r.text || r.label, r.score]);
  assert.deepEqual(await listed('opacity'), [['input', 'Opacity O', 10], ['span', 'Opacity', 6]]);
  // A button is listed once, not with its inner span; a word two neighbors share finds both.
  assert.deepEqual(await listed('blur'),
    [['input', 'Blur radius B', 10], ['button', 'Apply blur', 7], ['span', 'Blur radius', 6]]);
  const field779 = (await find('opacity')).results[0];
  assert.deepEqual([field779.selector, field779.interactive, /^s\d+e\d+$/.test(field779.ref)], ['#opacity-field', true, true]);
  // A wrapper that matches more of the query than anything inside it is still the best match.
  const both = await listed('opacity blur');
  assert.deepEqual(both[0].slice(0, 2), ['div', 'Opacity O Blur radius B']);
  assert.deepEqual(both.slice(1).map(([tag]) => tag).sort(), ['button', 'input', 'input', 'span', 'span']);

  // From the review of #792. What is listed: [tag, text, label].
  const on = async (body, query) => Array.from((await page(body)(query)).results, r => [r.tag, r.text.slice(0, 30), r.label]);
  // A dialog and a wrapper that is only focusable are not buttons: the heading and the paragraphs
  // inside them are their own matches, as before #779. Each was left out as "the control's text".
  const filler = Array.from({ length: 6 }, (_, i) =>
    h('P', {}, `Paragraph ${i} of filler copy that makes this page longer than two hundred characters.`));
  assert.deepEqual(await on(h('BODY', {}, h('DIV', { tabindex: '-1' }, h('H2', {}, 'Delete file'), ...filler,
    h('P', {}, 'Choose delete file to remove it for good.'))), 'delete file'),
  [['div', 'Delete file Paragraph 0 of fil', undefined], ['h2', 'Delete file', undefined],
    ['p', 'Choose delete file to remove i', undefined]]);
  assert.deepEqual(await on(h('BODY', {}, h('DIV', { role: 'dialog', tabindex: '-1' }, h('H2', {}, 'Delete file'),
    h('P', {}, 'You cannot undo a delete.'), h('BUTTON', {}, 'Delete'))), 'delete'),
  [['button', 'Delete', undefined], ['div', 'Delete file You cannot undo a ', undefined],
    ['h2', 'Delete file', undefined], ['p', 'You cannot undo a delete.', undefined]]);
  // A short line of a card that is a link is not the link. What is most of a link's text is the
  // link: the paragraph here, and a link's whole text in a span.
  assert.deepEqual(await on(h('BODY', {}, h('A', { href: '/a' }, h('H3', {}, 'Refunds'),
    h('P', {}, 'How long a refund takes and where the money goes.'))), 'refund'),
  [['a', 'Refunds How long a refund take', undefined], ['h3', 'Refunds', undefined]]);
  assert.deepEqual(await on(h('BODY', {}, h('A', { href: '/a' }, h('SPAN', {}, 'Refunds'))), 'refund'),
    [['a', 'Refunds', undefined]]);
  // A wrapper with text of its own beside its children is listed: that text is in no other match.
  const nested = () => h('BODY', {},
    h('UL', {}, h('LI', {}, 'Settings', h('UL', {}, h('LI', {}, 'Display settings'), h('LI', {}, 'Sound settings')))),
    h('DIV', {}, 'Invoice 1042 ', h('SPAN', {}, 'Invoice paid')));
  assert.deepEqual((await on(nested(), 'settings')).map(([, text]) => text),
    ['Sound settings', 'Display settings', 'Settings Display settings Soun']);
  assert.deepEqual((await on(nested(), 'invoice')).map(([, text]) => text), ['Invoice paid', 'Invoice 1042 Invoice paid']);
  // A select's options are its own content, not its caption's: with many of them it is still
  // found by the caption, and it has the label though it has text.
  const select = (id, count) => field('SELECT', {}, { id, value: '' },
    Array.from({ length: count }, (_, i) => h('OPTION', {}, `Font family ${i}`)));
  const selects = h('BODY', {},
    h('DIV', {}, h('DIV', {}, h('SPAN', {}, 'Typeface')), h('DIV', {}, select('face', 30))),
    h('DIV', {}, h('DIV', {}, h('SPAN', {}, 'Fallback')), h('DIV', {}, select('fallback', 2))));
  assert.deepEqual((await on(selects, 'typeface')).map(([tag, , label]) => [tag, label]),
    [['select', 'Typeface'], ['span', undefined]]);
  assert.deepEqual((await on(selects, 'fallback'))[0], ['select', 'Font family 0 Font family 1', 'Fallback']);
  // A field with a placeholder or a title in words keeps that for its name and gets no caption.
  const hinted = h('BODY', {}, h('DIV', {}, h('SPAN', {}, 'Coupon'),
    field('INPUT', {}, { id: 'code', type: 'text', value: '', placeholder: 'Enter a code' })));
  assert.deepEqual(await on(hinted, 'coupon'), [['span', 'Coupon', undefined]]);
  // Two controls of one name and no text tie, and stay in the page's order, as before #779.
  assert.deepEqual(Array.from((await page(h('BODY', {},
    field('INPUT', { 'aria-label': 'Search' }, { id: 'q', type: 'search', value: '', ariaLabel: 'Search' }),
    field('BUTTON', { 'aria-label': 'Search' }, { id: 'go' })))('search')).results, r => r.selector), ['#q', '#go']);
  // A paragraph that aria-labelledby points at is cut as a <label> is: a word far into it does
  // not find the checkbox, and one at its start does.
  const legal = 'By ticking this box you accept the conditions of sale, the acceptable use rules, the returns terms, ' +
    'the delivery terms for every region we ship to, the cookie notice and, last of all, the privacy notice of this shop.';
  const consent = () => h('BODY', {}, field('P', {}, { id: 'legal' }, [`${legal} ${legal}`]),
    field('INPUT', { 'aria-labelledby': 'legal' }, { id: 'agree', type: 'checkbox', value: 'on' }),
    h('A', { href: '/privacy' }, 'Privacy notice'));
  assert.deepEqual(await on(consent(), 'privacy'), [['a', 'Privacy notice', undefined]]);
  assert.deepEqual((await on(consent(), 'ticking'))[0], ['input', '', legal.slice(0, 80)]);
  // The fields of a grid share a wrapper: its controls are counted once for a find, not once for
  // each field, which took time with the square of their number.
  const walked = async count => {
    const find = page(h('BODY', {}, h('DIV', {}, ...Array.from({ length: count }, (_, i) =>
      h('DIV', {}, field('INPUT', {}, { id: `c${i}`, type: 'checkbox', value: 'on' }))))));
    counted.controls = 0;
    await find('submit button');
    return counted.controls;
  };
  const [small, large] = [await walked(200), await walked(800)];
  assert.ok(large < small * 6, `controls walked for 200 and 800 fields: ${small}, ${large}`);

  console.log('find query scoring checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
