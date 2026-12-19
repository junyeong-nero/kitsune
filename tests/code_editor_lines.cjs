// Run with: node tests/code_editor_lines.cjs (no browser or npm dependencies).
// Issue #777: an editor with preformatted text (CodeMirror's .cm-content) reads, when asked, as
// its lines, each as it is and with its number in the file, and says what of its file it has not
// mounted. A query's text field trims a line and Markdown collapses its spaces. Redaction is
// kept: an editor with sensitive text is not read this way.
// From the review of #793: rich-text editors are preformatted too and read as Markdown as
// before; the cursor's line stays mounted, so a read has runs of lines; a gap of one line
// counts; and what an editor shows in place of text is not read as text.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const byId = new Map();
class Element {
  // nodes: strings (text nodes) and Elements, in document order. style: its computed style.
  constructor(tagName, props = {}, nodes = []) {
    const { style = {}, height = 0, ...rest } = props;
    Object.assign(this, { tagName, nodeType: 1, isConnected: true, id: '', attrs: {}, height,
      style: { display: ['BR', 'SPAN', 'A', 'B', 'IMG'].includes(tagName) ? 'inline' : 'block', visibility: 'visible', ...style } }, rest);
    this.childNodes = nodes.map(node => typeof node === 'string' ? { nodeType: 3, textContent: node } : node);
    this.children = this.childNodes.filter(node => node.nodeType === 1);
    this.children.forEach(child => { child.parentElement = this; });
    if (this.id) byId.set(`#${this.id}`, this);
  }
  get firstChild() { return this.childNodes[0] || null; }
  get textContent() { return this.childNodes.map(node => node.textContent).join(''); }
  get descendants() { return this.children.flatMap(child => [child, ...child.descendants]); }
  // Editable when it or an ancestor says so, unless it says not.
  get isContentEditable() {
    return this.contentEditable === 'true' || (this.contentEditable !== 'false' && !!this.parentElement?.isContentEditable);
  }
  getAttribute(key) { return this.attrs[key] ?? null; }
  hasAttribute(key) { return key in this.attrs; }
  matches() { return false; }
  closest() { return null; }
  contains(other) { return other === this || this.descendants.includes(other); }
  querySelector(selector) { return selector === 'br' ? this.descendants.find(el => el.tagName === 'BR') || null : null; }
  querySelectorAll(selector) {
    return this.descendants.filter(el => selector === '[contenteditable]' ? el.contentEditable !== undefined
      : selector === ':scope > li' ? el.parentElement === this && el.tagName === 'LI'
        : selector.startsWith('.') ? el.className === selector.slice(1) : el.tagName === selector.toUpperCase());
  }
  getBoundingClientRect() { return { x: 0, y: 0, width: 300, height: this.height }; }
}
const h = (tagName, props, ...nodes) => new Element(tagName, props, nodes);
const line = (text, props = {}) => h('DIV', { className: 'cm-line', height: 20, ...props }, ...(text ? [text] : [h('BR')]));
const gap = height => h('DIV', { className: 'cm-gap', contentEditable: 'false', height });
const pre = { whiteSpace: 'pre' };
const editor = (id, style, ...nodes) => h('DIV', { id, contentEditable: 'true', style }, ...nodes);

const FILE = ['def area(width, height):', '    if not width:', '        return 0', '    return width * height', '', '',
  'def volume(area, depth):', '    if not area:', '        return 0', '    return area * depth'];
// Lines 4 to 6 of 10 are mounted: three above and four below are gaps of their height.
const mounted = editor('mounted', pre, gap(60), line(FILE[3], { id: 'a-line' }), ...FILE.slice(4, 6).map(text => line(text)), gap(80));
// As CodeMirror builds one, in the elements around it that an agent may name.
const whole = h('DIV', { id: 'frame', className: 'cm-editor' },
  h('DIV', { className: 'cm-scroller' }, editor('whole', pre, ...FILE.map(text => line(text)))));
// Text and <br> without line blocks, a line in an inline span, and spacing that is no gap.
const loose = editor('loose', { whiteSpace: 'pre-wrap' },
  'first\n  second', h('BR'), h('SPAN', {}, '\tthird'), h('BR'), h('BR'), h('DIV', { height: 20 }, 'fifth  '),
  h('DIV', { height: 8 }), h('DIV', { height: 20 }, 'sixth', h('BR')));
// As CodeMirror leaves the page after a scroll: the cursor's line 1, a gap for lines 2 to 7, the
// lines in view, and a gap for the 111 after them.
const cursor = editor('cursor', pre, line('line 1'), gap(120), line('line 8'), line('line 9'), gap(2220));
// One line left out above, and one below.
const edge = editor('edge', pre, gap(20), line('second'), line('third'), gap(20));
// An editor that wraps lines: the count of a gap is a guess.
const wrapping = editor('wrapping', { whiteSpace: 'break-spaces' }, line('one'), line('two'), gap(200));
// Under a display: none ancestor nothing has a height.
const undisplayed = editor('undisplayed', pre, gap(0), line('x', { height: 0 }), line('y', { height: 0 }), gap(0));
// What CodeMirror shows in place of text: a placeholder in an empty editor, a fold, and the
// middle of a very long line. None of it is the file's text.
const widget = (tagName, attrs, text, style) => h(tagName, { contentEditable: 'false', attrs, ...(style && { style }) }, ...(text ? [text] : []));
const empty = editor('empty', pre, h('DIV', { className: 'cm-line', height: 20 },
  widget('SPAN', { 'aria-hidden': 'true', class: 'cm-placeholder' }, 'Type your code'), h('BR')));
const folded = editor('folded', pre,
  h('DIV', { className: 'cm-line', height: 20 }, 'function f() {', widget('SPAN', { title: 'unfold' }, '…')),
  line('}'),
  h('DIV', { className: 'cm-line', height: 20 }, 'start xxx', widget('DIV', {}, '', { display: 'inline-block' })));
// Rich-text editors are preformatted as well: ProseMirror, Quill, Slate and Lexical set pre-wrap
// or break-spaces. An image in one is no gap.
const article = (id, whiteSpace) => editor(id, { whiteSpace },
  h('H2', { height: 30 }, 'Release notes'),
  h('P', { height: 20 }, 'See ', h('A', { attrs: { href: 'https://example.com/changelog' } }, 'the changelog'), ' first.'),
  h('UL', { height: 40 }, h('LI', { height: 20 }, 'one'), h('LI', { height: 20 }, 'two')),
  h('IMG', { height: 300, style: { display: 'block' }, attrs: { src: 'chart.png', alt: 'chart' } }));
const SECRET = 'KITSUNE_FAKE_EDITOR_SECRET';
const masked = editor('masked', { ...pre, webkitTextSecurity: 'disc' }, line(`    ${SECRET}`));
const body = h('BODY', {}, h('H1', { id: 'title' }, 'notes.py'), mounted, whole, loose, cursor, edge, wrapping, undisplayed,
  empty, folded, article('rich', 'normal'), article('pm', 'pre-wrap'), masked);

let listener;
const context = vm.createContext({
  console, crypto: webcrypto, CSS: { escape: x => x }, setTimeout,
  Event: class { constructor(type, options) { Object.assign(this, { type }, options); } },
  HTMLInputElement: class {}, HTMLTextAreaElement: class {},
  window: { getComputedStyle: el => ({ ...el.style, getPropertyValue: () => '' }) },
  document: { body, getElementById: () => null,
    querySelector: selector => byId.get(selector) || null,
    querySelectorAll: selector => {
      if (byId.has(selector)) return [byId.get(selector)];
      const [host, inner] = selector.split(' ');
      return inner && byId.has(host) ? byId.get(host).querySelectorAll(inner) : [];
    } },
  browser: { runtime: { onMessage: { addListener: fn => { listener = fn; } }, sendMessage: () => Promise.resolve(null) } },
});
vm.runInContext(fs.readFileSync('extension/content/content.js', 'utf8'), context);
const send = msg => new Promise(resolve => listener(msg, {}, resolve)).then(reply => JSON.parse(JSON.stringify(reply)));
const lines = selector => send({ action: 'getMarkdown', selector, lines: true });
const markdown = selector => send({ action: 'getMarkdown', selector });
const query = (selector, fields) => send({ action: 'query', selector, fields });

(async () => {
  // Every line as it is: indentation, a repeated line and blank lines. Nothing is left out.
  const all = await lines('#whole');
  assert.deepEqual(all, { markdown: FILE.join('\n'), length: FILE.join('\n').length, editor: { lines: 10 } });
  assert.equal(all.markdown.split('\n').filter(text => text === '        return 0').length, 2);
  // The element around the editor, which is what an agent sees first, means the editor in it.
  assert.deepEqual(await lines('#frame'), all);

  // An editor that has mounted part of its file says where its lines stand in it. A line of
  // the editor as the target reads the editor, with the same coverage.
  const part = { markdown: FILE.slice(3, 6).join('\n'), length: FILE.slice(3, 6).join('\n').length,
    editor: { lines: 3, partial: true, above: 3, below: 4, runs: [[4, 3]] } };
  assert.deepEqual(await lines('#mounted'), part);
  assert.deepEqual(await lines('#a-line'), part);
  // The cursor's line stays mounted out of view: two runs, and above counts none.
  assert.deepEqual(await lines('#cursor'), { markdown: 'line 1\nline 8\nline 9', length: 20,
    editor: { lines: 3, partial: true, above: 0, below: 111, runs: [[1, 1], [8, 2]] } });
  // A gap of one line is a line left out.
  assert.deepEqual((await lines('#edge')).editor, { lines: 2, partial: true, above: 1, below: 1, runs: [[2, 2]] });

  // Without line blocks: a newline in the text or a <br> ends a line, a block is a line, a <br>
  // that ends a block adds none, and a short empty block is spacing, not lines left out.
  assert.deepEqual(await lines('#loose'), { markdown: 'first\n  second\n\tthird\n\nfifth  \nsixth', length: 36, editor: { lines: 6 } });

  // The numbers are estimates where lines can wrap, and unknown where nothing has a height.
  assert.deepEqual((await lines('#wrapping')).editor, { lines: 2, partial: true, above: 0, below: 10, runs: [[1, 2]], estimated: true });
  assert.deepEqual((await lines('#undisplayed')).editor, { lines: 2, partial: true, estimated: true });

  // What the editor shows in place of text is not the file's text. A placeholder is nothing;
  // a fold and the cut middle of a long line hide text, which the read says.
  assert.deepEqual(await lines('#empty'), { markdown: '', length: 0, editor: { lines: 1 } });
  assert.deepEqual(await lines('#folded'), { markdown: 'function f() {\n}\nstart xxx', length: 26,
    editor: { lines: 3, estimated: true, replaced: 2 } });

  // Markdown reads every editor as it did: the request for lines is what makes a read one.
  // Rich-text editors are preformatted too, and keep their headings, links and lists.
  const notes = { markdown: '## Release notes\n\nSee [the changelog](https://example.com/changelog) first.\n\n- one\n- two\n\n![chart](chart.png)',
    length: 109 };
  assert.deepEqual(await markdown('#rich'), notes);
  assert.deepEqual(await markdown('#pm'), notes);
  assert.equal('editor' in await markdown('#mounted'), false);
  assert.equal('editor' in await send({ action: 'getMarkdown' }), false);
  // Asked for its lines, a rich-text editor gives them; its image is not lines left out.
  assert.deepEqual(await lines('#pm'), { markdown: 'Release notes\nSee the changelog first.\none\ntwo', length: 46, editor: { lines: 4 } });
  // What is no such editor and holds none has no lines to give: it reads as Markdown.
  assert.deepEqual(await lines('#title'), { markdown: '# notes.py', length: 10 });
  assert.equal('editor' in await lines('#rich'), false);

  // A query's rows say when they are an editor's lines and lose something by it: their
  // indentation to the text field, or the lines the editor has not mounted.
  const rows = await query('#mounted .cm-line', ['text']);
  assert.deepEqual(rows.items.map(row => row.text), ['return width * height', '', '']);
  assert.deepEqual(rows.editor, { lines: 3, partial: true, above: 3, below: 4, runs: [[4, 3]], trimmed: true });
  assert.deepEqual((await query('#whole .cm-line', ['text'])).editor, { lines: 10, trimmed: true });
  assert.deepEqual((await query('#mounted', ['html'])).editor, { lines: 3, partial: true, above: 3, below: 4, runs: [[4, 3]] });
  // Rows that lose nothing are rows like any other: an editor's lines read as html, a link or a
  // paragraph of a rich-text editor, an element outside any editor.
  for (const [selector, fields] of [['#whole .cm-line', ['html']], ['#pm a', ['text', 'href']], ['#pm p', ['text']],
    ['#title', ['text']]]) {
    assert.equal('editor' in await query(selector, fields), false, selector);
  }

  // A masked editor's text is not read, by any path.
  for (const reply of [await lines('#masked'), await markdown('#masked'), await query('#masked .cm-line', ['text', 'html'])]) {
    assert.ok(!JSON.stringify(reply).includes(SECRET), JSON.stringify(reply));
    assert.equal('editor' in reply, false);
  }
  console.log('code editor lines: ok');
})().catch(error => { console.error(error); process.exitCode = 1; });
