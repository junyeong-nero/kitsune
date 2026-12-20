// Run with: node tests/chrome_screenshots.cjs (no browser or npm dependencies).
// Issue #589: on the Chrome build, extension/chrome/compat.js gives background.js tabs.captureTab over
// captureVisibleTab, which captures only the tab shown in its window.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..');
const COMPAT = fs.readFileSync(path.join(ROOT, 'extension', 'chrome', 'compat.js'), 'utf8');
const BACKGROUND = fs.readFileSync(path.join(ROOT, 'extension', 'background', 'background.js'), 'utf8');
const copy = value => JSON.parse(JSON.stringify(value));
const event = () => ({ addListener() {}, removeListener() {} });

// Chrome's tabs API: tab 2 is shown in window 1, tab 3 is in its background. hideDuringCapture
// switches window 1 to tab 3 while a capture runs. delays records the shim's waits between captures.
function chromeShim() {
  const state = { now: 1000, captures: [], captureTimes: [], delays: [], shown: 2, hideDuringCapture: false };
  const tabs = { 2: { id: 2, windowId: 1, url: 'https://example.test/' }, 3: { id: 3, windowId: 1, url: 'https://example.test/b' } };
  const chrome = {
    runtime: { onMessage: event(), sendMessage: async () => {} },
    tabs: {
      get: async id => ({ ...tabs[id], active: state.shown === id }),
      query: async ({ active, windowId }) => Object.values(tabs)
        .filter(tab => tab.windowId === windowId && (!active || state.shown === tab.id))
        .map(tab => ({ ...tab, active: state.shown === tab.id })),
      captureVisibleTab: async (windowId, options) => {
        state.captureTimes.push(state.now);
        state.captures.push([windowId, copy(options)]);
        if (state.hideDuringCapture) state.shown = 3;
        return `data:image/${options.format};base64,/9j/2Q==`;
      },
      sendMessage: async () => {},
    },
  };
  const context = vm.createContext({
    chrome, Date: { now: () => state.now },
    setTimeout(fn, ms) { state.delays.push(ms); state.now += ms; fn(); },
  });
  context.globalThis = context;
  vm.runInContext(COMPAT, context);
  return { captureTab: context.browser.tabs.captureTab, state };
}

// background.js as screenshot_capture.cjs loads it, with the Chrome shim's captureTab. build sets
// KITSUNE_BUILD as scripts/build_extension.py does; tabFields are added to the tab it reads.
function background(captureTab, { build = 'dev', tabFields = {} } = {}) {
  const operations = [];
  const tab = { id: 3, url: 'https://example.test/b', width: 100, height: 100, ...tabFields };
  const source = BACKGROUND.replace("const KITSUNE_BUILD = 'dev';", `const KITSUNE_BUILD = '${build}';`);
  assert.ok(source.includes(`const KITSUNE_BUILD = '${build}';`));
  const context = vm.createContext({
    console: { log() {}, error() {} },
    WebSocket: class {},
    setTimeout: (fn, delay) => { if (delay <= 160) queueMicrotask(fn); return 1; }, clearTimeout() {},
    btoa: value => Buffer.from(value, 'binary').toString('base64'),
    browser: {
      tabs: { onCreated: event(), onUpdated: event(), onRemoved: event(), get: async () => tab, query: async () => [tab], captureTab,
        reload: async id => { operations.push(`reload ${id}`); } },
      storage: { local: { get: async () => ({}), set: async () => {} }, session: { get: async () => ({}), set: async () => {} } },
      runtime: { onMessage: event(), onStartup: event(), onInstalled: event() },
    },
    OffscreenCanvas: class {
      constructor(width, height) { Object.assign(this, { width, height }); }
      getContext() { return { drawImage() {}, fillRect() {} }; }
      async convertToBlob(options) { return { type: options.type, arrayBuffer: async () => new ArrayBuffer(4) }; }
    },
  });
  vm.runInContext(source, context);
  context.loadDataUrl = async () => ({ width: 100, height: 100 });
  context.forwardToContent = async action => {
    operations.push(action);
    if (action === 'markScreenshotTarget') return { selector: '[data-kitsune-capture-1]', attribute: 'data-kitsune-capture-1' };
    if (action === 'captureMeasure') return { x: 0, y: 0, w: 40, h: 30, vw: 100, vh: 100, sy: 0 };
    if (action === 'fullPageMetrics') return { viewportWidth: 100, viewportHeight: 100, docWidth: 100, docHeight: 100 };
    if (action === 'captureScroll') return { sy: 0 };
    return { ok: true };
  };
  return { context, operations };
}

(async () => {
  // The shown tab is captured in its window. captureVisibleTab takes format and quality only; an
  // element screenshot's scale is left out. Captures queue at least 600 ms apart, Chrome's limit
  // being two a second.
  // Only the unelapsed part of the interval needs a timer, independent of runner load (#795).
  for (const [elapsed, delays] of [[0, [600]], [133, [467]], [600, []], [601, []]]) {
    const { captureTab, state } = chromeShim();
    assert.match(await captureTab(2, { format: 'jpeg', quality: 90 }), /^data:image\/jpeg;base64,/);
    state.now += elapsed;
    await captureTab(2, { format: 'png', scale: 2 });
    assert.deepEqual(state.captures, [[1, { format: 'jpeg', quality: 90 }], [1, { format: 'png' }]]);
    assert.deepEqual(state.delays, delays);
    assert.equal(state.captureTimes[1] - state.captureTimes[0], Math.max(600, elapsed));
  }

  // A background tab is not captured: nothing is shown, and the error says why and what to do.
  {
    const { captureTab, state } = chromeShim();
    const error = await captureTab(3, { format: 'png' }).then(() => null, e => e);
    assert.match(error.message, /only the tab shown in its window; tab 3 is in the background/);
    assert.deepEqual(copy(error.screenshotResult.state), { windowId: 1 });
    assert.equal(error.screenshotResult.code, 'background_tab');
    assert.equal(error.screenshotResult.retryable, false);
    assert.match(error.screenshotResult.hint, /If the tab is yours.*browser_detach_tab.*tab\.detach\(\).*otherwise ask the user to show it/);
    assert.deepEqual(state.captures, []);
    assert.equal(state.shown, 2);
    // A failed capture does not hold up the next one.
    assert.ok(await captureTab(2, { format: 'png' }));
  }

  // A tab hidden while it was captured: the image may show another tab, so it is not returned.
  {
    const { captureTab, state } = chromeShim();
    state.hideDuringCapture = true;
    const error = await captureTab(2, { format: 'png' }).then(() => null, e => e);
    assert.equal(error.screenshotResult.code, 'background_tab');
    assert.equal(state.captures.length, 1);
  }

  // Through background.js, every capture of a background tab fails with that code and hint, and
  // element and full-page captures still restore the page (its marker, its scroll position).
  for (const [command, cleanup] of [[{ action: 'screenshot', tabId: 3 }, null],
    [{ action: 'elementScreenshot', tabId: 3, selector: 's1e0' }, 'unmarkScreenshotTarget'],
    [{ action: 'fullPageScreenshot', tabId: 3 }, 'captureScroll']]) {
    const { captureTab, state } = chromeShim();
    const { context, operations } = background(captureTab);
    const result = copy(await context.dispatchCommand(command));
    assert.equal(result.code, 'background_tab', JSON.stringify(result));
    assert.equal(result.retryable, false);
    assert.match(result.hint, /browser_detach_tab/);
    assert.equal(result.state.tabId, 3);
    assert.equal(result.state.windowId, 1);
    assert.equal(result.state.stage, 'tabs.captureTab');
    assert.equal(result.dataUrl, undefined);
    assert.deepEqual(state.captures, []);
    if (cleanup) assert.equal(operations.at(-1), cleanup);
  }

  // The Chrome build does not wake (reload) a discarded background tab for a capture it refuses.
  {
    const { captureTab, state } = chromeShim();
    const { context, operations } = background(captureTab, { build: 'chrome', tabFields: { discarded: true, active: false } });
    const result = copy(await context.dispatchCommand({ action: 'screenshot', tabId: 3 }));
    assert.equal(result.code, 'background_tab', JSON.stringify(result));
    assert.equal(result.state.stage, 'tabs.captureTab');
    assert.deepEqual(operations, []);
    assert.deepEqual(state.captures, []);
  }
  console.log('chrome_screenshots: ok');
})().catch(error => { console.error(error); process.exit(1); });
