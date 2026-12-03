// Chrome build only (#589): the MV3 service worker loads the background scripts that Firefox's
// manifest lists as its background page.

'use strict';

// scripts/build_extension.py fills this in from manifest.json's background.scripts.
const BACKGROUND_SCRIPTS = [];
importScripts('/chrome/compat.js', ...BACKGROUND_SCRIPTS.map(name => `/${name}`));

// Chrome suspends an idle service worker, and with it the reconnect timer: a worker suspended
// while the bridge is down would never reconnect. An open connection keeps it running, since
// the heartbeat exchanges a message every 10 s (Chrome 116+). The alarm wakes a suspended worker
// to try again (Chrome runs alarms at most every 30 s). It leaves a connection that a newer
// Kitsune connection replaced closed (see CLOSE_REPLACED in background.js).
const RECONNECT_ALARM = 'kitsune-reconnect';
chrome.alarms.create(RECONNECT_ALARM, { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === RECONNECT_ALARM) connectUnlessConnected();
});
