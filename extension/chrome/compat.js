// Chrome build only (scripts/build_extension.py chrome, #589): the Firefox `browser` API the
// extension is written against, over Chrome's `chrome`. Loaded before every other script in the
// service worker, the content scripts and the extension pages.

'use strict';

(() => {
  if (typeof globalThis.browser !== 'undefined') return; // Firefox, or already shimmed
  const api = globalThis.chrome;
  globalThis.browser = api;

  // A Firefox onMessage listener answers with the promise it returns; Chrome only answers through
  // sendResponse, after the listener returned true. A rejection travels as KITSUNE_ERROR so that
  // sendMessage rejects as it does in Firefox.
  const KITSUNE_ERROR = '__kitsuneError';
  const onMessage = api.runtime.onMessage;
  const addListener = onMessage.addListener.bind(onMessage);
  const removeListener = onMessage.removeListener.bind(onMessage);
  const wrappers = new WeakMap();
  onMessage.addListener = listener => {
    const wrapper = (message, sender, sendResponse) => {
      const result = listener(message, sender, sendResponse);
      if (!result || typeof result.then !== 'function') return result === true;
      result.then(sendResponse, error => sendResponse({ [KITSUNE_ERROR]: String(error?.message ?? error) }));
      return true;
    };
    wrappers.set(listener, wrapper);
    addListener(wrapper);
  };
  onMessage.removeListener = listener => removeListener(wrappers.get(listener) || listener);

  const unwrap = value => {
    if (value && typeof value === 'object' && KITSUNE_ERROR in value) throw new Error(value[KITSUNE_ERROR]);
    return value;
  };
  for (const [namespace, name] of [[api.runtime, 'sendMessage'], [api.tabs, 'sendMessage']]) {
    const send = namespace?.[name]?.bind(namespace);
    if (send) namespace[name] = (...args) => send(...args).then(unwrap);
  }

  // Chrome has no session tab values, which keep the agent's tabs (background.js, #376) across a
  // service worker restart. storage.session survives that restart; Chrome clears it when the browser
  // quits and when the extension is reloaded, updated or disabled, and only the extension itself
  // reads it. A value goes with its tab. Unlike Firefox, a duplicated or reopened tab gets no copy:
  // it is the user's either way.
  if (api.storage?.session && api.sessions && !api.sessions.getTabValue) {
    const store = api.storage.session;
    const prefix = tabId => `kitsune.tab.${tabId}.`;
    api.sessions.getTabValue = (tabId, key) => store.get(prefix(tabId) + key).then(found => found[prefix(tabId) + key]);
    api.sessions.setTabValue = (tabId, key, value) => store.set({ [prefix(tabId) + key]: value });
    api.sessions.removeTabValue = (tabId, key) => store.remove(prefix(tabId) + key);
    api.tabs.onRemoved.addListener(tabId => store.get(null)
      .then(all => store.remove(Object.keys(all).filter(key => key.startsWith(prefix(tabId)))))
      .catch(() => {}));
  }

  // Chrome's back button, and tabs.goBack/goForward, skip history entries that a page added without
  // user activation, such as those of the agent's synthetic clicks. Firefox goes to them, and so does
  // the page's own history.back()/forward(), across origins too; at either end of the history it
  // does nothing. So a page that runs scripts steps through its own history; Chrome's
  // tabs.goBack/goForward remain for one that does not (chrome:// pages, the Web Store).
  for (const [name, step] of [['goBack', 'back'], ['goForward', 'forward']]) {
    const go = api.scripting && api.tabs?.[name]?.bind(api.tabs);
    if (!go) continue;
    api.tabs[name] = async (tabId, ...rest) => {
      const [{ result } = {}] = await api.scripting.executeScript({ target: { tabId },
        func: step => { history[step](); return true; }, args: [step] }).catch(() => []);
      if (result !== true) await go(tabId, ...rest);
    };
  }

  // Chrome has no tabs.captureTab, which renders a tab whether or not it is shown. captureVisibleTab
  // captures the tab shown in a window, so a tab that is not shown fails with code background_tab
  // instead of capturing another tab: showing it would break "no capture shows the tab".
  // screenshotFailure in background.js reports the error's screenshotResult. The tab is checked
  // again after the capture, in case it was hidden meanwhile. captureVisibleTab has no scale option:
  // it captures at the display's pixel ratio, and element screenshots scale that.
  // Chrome allows two captures a second (MAX_CAPTURE_VISIBLE_TAB_CALLS_PER_SECOND), so captures
  // queue at least CAPTURE_INTERVAL_MS apart, with a margin for the browser's clock.
  const CAPTURE_INTERVAL_MS = 600;
  if (api.tabs?.captureVisibleTab && !api.tabs.captureTab) {
    const notShown = tab => Object.assign(new Error(`Chrome captures only the tab shown in its window; tab ${tab.id} is in the background`), {
      screenshotResult: { code: 'background_tab', retryable: false,
        state: { windowId: tab.windowId },
        hint: 'Nothing was shown or captured. If the tab is yours, move it into a window of its own (browser_detach_tab, ' +
          'or tab.detach() in a script), where it is shown, and capture it there; otherwise ask the user to show it. ' +
          'Firefox captures background tabs.' },
    });
    let queue = Promise.resolve(), lastCapture = 0;
    api.tabs.captureTab = (tabId, { format, quality } = {}) => {
      const capture = queue.then(async () => {
        const wait = lastCapture + CAPTURE_INTERVAL_MS - Date.now();
        if (wait > 0) await new Promise(resolve => setTimeout(resolve, wait));
        const tab = await api.tabs.get(tabId);
        if (!tab.active) throw notShown(tab);
        lastCapture = Date.now();
        const dataUrl = await api.tabs.captureVisibleTab(tab.windowId, { format, quality });
        const [shown] = await api.tabs.query({ active: true, windowId: tab.windowId });
        if (shown?.id !== tabId) throw notShown(tab);
        return dataUrl;
      });
      queue = capture.catch(() => {});
      return capture;
    };
  }

  // MV3 has no tabs.executeScript; Firefox's file form maps to scripting.executeScript. The compat
  // shim goes first so the injected script finds `browser`. content.js also goes into the page's
  // main world, as the manifest has it (as page-world.js, its main-world copy in the build).
  if (api.scripting && api.tabs && !api.tabs.executeScript) {
    api.tabs.executeScript = async (tabId, { file, allFrames, frameId } = {}) => {
      const target = { tabId, ...(allFrames ? { allFrames: true } : frameId ? { frameIds: [frameId] } : {}) };
      if (file === '/content/content.js') {
        await api.scripting.executeScript({ target, files: ['/chrome/page-world.js'], world: 'MAIN' }).catch(() => {});
      }
      const results = await api.scripting.executeScript({ target, files: ['/chrome/compat.js', file] });
      return results.map(entry => entry.result);
    };
  }
})();
