// Run with: node tests/chrome_compat.cjs (no browser or npm dependencies).
// Issue #589: extension/chrome/compat.js gives the Chrome build Firefox's `browser` API.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'extension', 'chrome', 'compat.js'), 'utf8');

// A chrome global whose onMessage passes messages to its listeners as Chrome does: a listener
// answers through sendResponse, and only after returning true if it answers later.
function chromeApi() {
  const listeners = new Set();
  const injected = [];
  const stored = {};
  const removedListeners = new Set();
  const deliver = message => new Promise((resolve, reject) => {
    let answered = false;
    const sendResponse = value => { answered = true; resolve(value); };
    const waits = [...listeners].map(fn => fn(message, { id: 'sender' }, sendResponse)).some(r => r === true);
    if (!waits && !answered) reject(new Error('The message port closed before a response was received.'));
  });
  return {
    injected,
    runtime: {
      id: 'kitsune',
      onMessage: { addListener: fn => listeners.add(fn), removeListener: fn => listeners.delete(fn) },
      sendMessage: deliver,
    },
    stored,
    closeTab: tabId => [...removedListeners].forEach(fn => fn(tabId)),
    // Tab 1 runs scripts; tabs 2 and 3 do not (a chrome:// page), and tab 3 has no history left.
    unscriptable: new Set([2, 3]),
    steps: [],
    tabsStep(name, tabId) {
      this.steps.push([name, tabId]);
      if (tabId === 3) throw new Error('Cannot find a next page in history.');
    },
    tabs: {
      sendMessage: (tabId, message) => deliver(message),
      onRemoved: { addListener: fn => removedListeners.add(fn) },
      goBack: async function (tabId) { this.owner.tabsStep('tabs.goBack', tabId); },
      goForward: async function (tabId) { this.owner.tabsStep('tabs.goForward', tabId); },
    },
    sessions: {},
    storage: {
      session: {
        get: async key => key === null ? { ...stored } : (key in stored ? { [key]: stored[key] } : {}),
        set: async items => { Object.assign(stored, items); },
        remove: async keys => { for (const key of [keys].flat()) delete stored[key]; },
      },
    },
    scripting: {
      executeScript: async function (details) {
        if (details.func) {
          const { tabId } = details.target;
          if (this.owner.unscriptable.has(tabId)) throw new Error('Cannot access a chrome:// URL');
          // The page's history, which goes to the entries Chrome's tabs.goBack skips.
          const { steps } = this.owner;
          const history = { back: () => steps.push(['history.back', tabId]),
            forward: () => steps.push(['history.forward', tabId]) };
          const result = new Function('history', `return (${details.func})(...arguments[1])`)(history, details.args);
          return [{ frameId: 0, result }];
        }
        injected.push(details);
        return [{ frameId: 0, result: 'done' }];
      },
    },
  };
}

function load(globals) {
  if (globals.chrome) globals.chrome.scripting.owner = globals.chrome.tabs.owner = globals.chrome;
  const context = vm.createContext({ ...globals });
  context.globalThis = context;
  vm.runInContext(SOURCE, context);
  return context;
}

(async () => {
  // Firefox: `browser` exists and stays untouched.
  const firefox = { runtime: {} };
  assert.equal(load({ browser: firefox, chrome: chromeApi() }).browser, firefox);

  const chrome = chromeApi();
  const { browser } = load({ chrome });
  assert.equal(browser, chrome);

  // A listener's promise answers the message; its rejection rejects sendMessage.
  const listener = async message => {
    if (message.fail) throw new Error('boom');
    return { echo: message.value };
  };
  browser.runtime.onMessage.addListener(listener);
  assert.deepEqual(await browser.runtime.sendMessage({ value: 1 }), { echo: 1 });
  assert.deepEqual(await browser.tabs.sendMessage(7, { value: 2 }), { echo: 2 });
  await assert.rejects(browser.runtime.sendMessage({ fail: true }), /boom/);
  browser.runtime.onMessage.removeListener(listener);
  await assert.rejects(browser.runtime.sendMessage({ value: 3 }), /port closed/);

  // A listener that answers through sendResponse and returns true keeps working.
  browser.runtime.onMessage.addListener((message, sender, sendResponse) => {
    setTimeout(() => sendResponse({ late: message.value }), 0);
    return true;
  });
  assert.deepEqual(await browser.runtime.sendMessage({ value: 4 }), { late: 4 });

  // tabs.executeScript's file form injects compat.js first, into the frames Firefox would;
  // content.js also into the main world.
  assert.deepEqual(await browser.tabs.executeScript(5, { file: '/content/content.js' }), ['done']);
  await browser.tabs.executeScript(5, { file: '/content/content.js', frameId: 3 });
  await browser.tabs.executeScript(5, { file: '/content/frame-input.js', allFrames: true, matchAboutBlank: true });
  assert.deepEqual(JSON.parse(JSON.stringify(chrome.injected)), [
    { target: { tabId: 5 }, files: ['/chrome/page-world.js'], world: 'MAIN' },
    { target: { tabId: 5 }, files: ['/chrome/compat.js', '/content/content.js'] },
    { target: { tabId: 5, frameIds: [3] }, files: ['/chrome/page-world.js'], world: 'MAIN' },
    { target: { tabId: 5, frameIds: [3] }, files: ['/chrome/compat.js', '/content/content.js'] },
    { target: { tabId: 5, allFrames: true }, files: ['/chrome/compat.js', '/content/frame-input.js'] },
  ]);

  // Session tab values live in storage.session, per tab, and go when the tab closes.
  await browser.sessions.setTabValue(1, 'kitsune.owned', { v: 2, owner: 'a' });
  await browser.sessions.setTabValue(10, 'kitsune.owned', { v: 1 });
  assert.deepEqual({ ...(await browser.sessions.getTabValue(1, 'kitsune.owned')) }, { v: 2, owner: 'a' });
  assert.equal(await browser.sessions.getTabValue(2, 'kitsune.owned'), undefined);
  chrome.closeTab(1);
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(await browser.sessions.getTabValue(1, 'kitsune.owned'), undefined);
  assert.deepEqual({ ...(await browser.sessions.getTabValue(10, 'kitsune.owned')) }, { v: 1 });
  await browser.sessions.removeTabValue(10, 'kitsune.owned');
  assert.deepEqual(Object.keys(chrome.stored), []);

  // goBack/goForward step through the page's own history, which keeps the entries Chrome's tabs API
  // skips, without asking Chrome first. A page that runs no scripts falls back to the tabs API,
  // whose error stays.
  await browser.tabs.goBack(1);
  await browser.tabs.goForward(1);
  assert.deepEqual(chrome.steps, [['history.back', 1], ['history.forward', 1]]);
  chrome.steps.length = 0;
  await browser.tabs.goBack(2);
  await browser.tabs.goForward(2);
  assert.deepEqual(chrome.steps, [['tabs.goBack', 2], ['tabs.goForward', 2]]);
  await assert.rejects(browser.tabs.goBack(3), /Cannot find a next page/);
  await assert.rejects(browser.tabs.goForward(3), /Cannot find a next page/);
  console.log('chrome_compat: ok');
})().catch(error => { console.error(error); process.exit(1); });
