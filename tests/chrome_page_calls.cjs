// Run with: node tests/chrome_page_calls.cjs (no browser or npm dependencies; needs python3).
// Issue #589: the Chrome build runs content.js in the page's main world as chrome/page-world.js,
// where it installs the dialog functions, and the content script calls them through a DOM event.
// Two vm contexts share one document, as the two worlds share the page's.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

function buildChrome() {
  const out = fs.mkdtempSync(path.join(os.tmpdir(), 'kitsune-chrome-'));
  const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  execFileSync(python, ['scripts/build_extension.py', 'chrome', '--out', out], { stdio: 'pipe' });
  return out;
}

function pageDocument() {
  const document = new EventTarget();
  Object.assign(document, {
    title: 'Page', readyState: 'complete', visibilityState: 'visible', baseURI: 'https://example.test/',
    body: null, documentElement: { lang: 'en', scrollWidth: 800, scrollHeight: 600, appendChild() {} },
    createElement: () => ({ remove() {} }), getElementById: () => null,
    querySelector: () => null, querySelectorAll: () => [],
  });
  return document;
}

// The page's main world: its own globals, among them a `browser` of the page's.
function mainWorld(source, document) {
  const window = new EventTarget();
  Object.assign(window, {
    document, browser: { page: true },
    alert: () => { throw new Error('native alert'); },
    confirm: () => { throw new Error('native confirm'); },
    prompt: () => { throw new Error('native prompt'); },
    open: () => null,
  });
  const context = vm.createContext({ window, document, browser: window.browser, CustomEvent, console });
  vm.runInContext(source, context);
  return window;
}

// The content script's isolated world, with the extension API.
function isolatedWorld(source, document) {
  let listener;
  const window = { innerWidth: 800, innerHeight: 600, scrollX: 0, scrollY: 0,
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', getPropertyValue: () => '' }) };
  window.top = window;
  const context = vm.createContext({
    console, URL, crypto: webcrypto, Event, CustomEvent, setTimeout, clearTimeout,
    CSS: { escape: x => x }, HTMLInputElement: class {}, HTMLTextAreaElement: class {},
    location: { href: 'https://example.test/', origin: 'https://example.test', pathname: '/' },
    window, document,
    browser: { runtime: {
      onMessage: { addListener: fn => { listener = fn; } },
      sendMessage: () => Promise.resolve(null),
    } },
  });
  vm.runInContext(source, context);
  const send = msg => new Promise(resolve => {
    const result = listener(msg, {}, resolve);
    if (result !== true) resolve(result);
  }).then(result => JSON.parse(JSON.stringify(result)));
  return { window, send };
}

async function main() {
  const out = buildChrome();
  try {
    const content = fs.readFileSync(path.join(out, 'content', 'content.js'), 'utf8');
    const pageWorld = fs.readFileSync(path.join(out, 'chrome', 'page-world.js'), 'utf8');

    // Without page-world.js there is nothing to call.
    const alone = isolatedWorld(content, pageDocument());
    assert.deepEqual(await alone.send({ action: 'handleDialog', accept: false }),
      { error: 'Page-world dialog capture unavailable' });

    const document = pageDocument();
    // The page's own `browser` global does not stop page-world.js from installing the functions.
    const page = mainWorld(pageWorld, document);
    assert.equal(typeof page.__kitsuneDialogSnapshot, 'function');
    assert.equal(typeof page.__kitsuneWindowOpenCalls, 'function');
    const isolated = isolatedWorld(content, document);
    assert.equal(isolated.window.__kitsuneDialogSnapshot, undefined);

    // A policy the content script sets answers the page's dialogs; it reads them back.
    const handled = await isolated.send({ action: 'handleDialog', accept: true, prompt_text: 'yes' });
    assert.equal(handled.ok, true);
    assert.deepEqual(handled.policy, { accept: true, prompt_text: 'yes' });
    assert.equal(page.confirm('Sure?'), true);
    assert.equal(page.prompt('Name?', 'x'), 'yes');
    const { dialogs } = await isolated.send({ action: 'dialogsSince', since: 0 });
    assert.deepEqual(dialogs.map(d => [d.type, d.message, d.response]),
      [['confirm', 'Sure?', true], ['prompt', 'Name?', 'yes']]);

    // The agent-tab flag reaches the page: without a policy, its dialogs are dismissed.
    assert.equal((await isolated.send({ action: 'handleDialog', accept: null })).default, 'native');
    assert.deepEqual(await isolated.send({ action: 'setDialogAgentTab', agentTab: true }), { ok: true });
    assert.equal(page.confirm('Again?'), false);
    assert.equal((await isolated.send({ action: 'handleDialog', accept: null })).default, 'dismiss');

    // The page answers calls of its __kitsune functions only.
    let answer;
    document.addEventListener('__kitsunePageCallResult', event => { answer = event.detail; });
    document.dispatchEvent(new CustomEvent('__kitsunePageCall', { detail: JSON.stringify({ name: 'open', arg: 'x' }) }));
    assert.equal(answer, 'null');
    document.dispatchEvent(new CustomEvent('__kitsunePageCall',
      { detail: JSON.stringify({ name: '__kitsuneWindowOpenCalls' }) }));
    assert.deepEqual(JSON.parse(answer), { value: '[]' });
  } finally {
    fs.rmSync(out, { recursive: true, force: true });
  }
  console.log('chrome_page_calls: ok');
}

main().catch(error => { console.error(error); process.exit(1); });
