"""Compare fixed sleep with a page-specific click outcome on an isolated pagination fixture.

KITSUNE_E2E_BROWSER=/path/to/firefox uv run python scripts/action_timing.py --pages 12
The diagnostic script instruments only the harness's temporary extension copy. No model calls.
"""
import argparse
from http.server import BaseHTTPRequestHandler
import json
import math
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tests'))
import real_browser_harness as harness  # noqa: E402


# One serial tab. Sample the watch after settling but before the snapshot clears it.
TRACE = '''(() => {
  const run = runCommand, dispatch = dispatchCommand, settle = settleAfterAction;
  let trace;
  runCommand = async (params, options) => {
    if (params.action !== 'click') return run(params, options);
    trace = {};
    try { return {...await run(params, options), trace}; }
    finally { trace = null; }
  };
  dispatchCommand = async params => {
    if (!trace || params.action !== 'click') return dispatch(params);
    const start = performance.now();
    const reply = await dispatch(params);
    trace.dispatch = performance.now() - start;
    return reply;
  };
  settleAfterAction = async (id, pending, params) => {
    if (!trace || params.action !== 'click') return settle(id, pending, params);
    const start = performance.now();
    await settle(id, pending, params);
    trace.settle = performance.now() - start;
    const state = await browser.tabs.sendMessage(id, {action: 'settleState'}, {frameId: 0});
    trace.quiet = state.quietMs;
    trace.hidden = state.hidden;
  };
})();'''

PAGE = '''<!doctype html><title>Pages</title><button>Next</button><p>Page 0.</p>
<script>
let clicks = 0;
const statusLine = document.querySelector('p');
document.querySelector('button').onclick = async () => {
  const n = ++clicks, start = performance.now();
  let network = 0;
  if (n % 3 === 2) {
    await (await fetch('/slow')).text();
    network = performance.now() - start;
  }
  if (n % 3 === 0) await new Promise(resolve => setTimeout(resolve, 750));
  statusLine.textContent = `Page ${n}.`;
  document.body.dataset.sample = JSON.stringify({page:n, first:performance.now()-start, network});
};
</script>'''


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/slow':
            time.sleep(0.5)
        body = PAGE.encode() if self.path == '/' else b'ok'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Browser(harness.RealBrowserTestCase):
    @classmethod
    def extension_scripts(cls):
        return {'action-trace.js': TRACE}


def measure(url, pages):
    tab = Browser.call('/api/new-tab', {'url': url, 'wait': True})['tabId']
    try:
        for n in range(1, 2 * pages + 1):
            # In each six clicks both strategies see each response pattern once.
            fixed = n % 2 == 1
            target = f'Page {n}.'
            body = {'tabId': tab, 'selector': 'button'}
            if not fixed:
                body['expect'] = {'text': target, 'timeout': 3000}
            start = time.monotonic()
            reply = Browser.call('/api/click', body)
            if not reply.get('ok'):
                raise RuntimeError(reply)
            returned = time.monotonic()
            if fixed:
                time.sleep(1)
            end = time.monotonic()
            # Independent check after both strategies; do not include it in the caller timing.
            sample = json.loads(Browser.call('/api/js', {'tabId': tab, 'code': 'document.body.dataset.sample'})['result'])
            if sample['page'] != n:
                raise RuntimeError(f'Missed or duplicate transition: expected page {n}, got {sample["page"]}')
            yield dict(mode='sleep' if fixed else 'expect', total=(end-start)*1000, extra=(end-returned)*1000,
                       **reply['trace'], **sample)
    finally:
        Browser.call('/api/close-tab', {'tabId': tab})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pages', type=int, default=12, help='transitions per strategy, a positive multiple of three')
    args = parser.parse_args()
    if not harness.BROWSER or args.pages < 3 or args.pages % 3:
        parser.error('set KITSUNE_E2E_BROWSER and choose a positive multiple of three')
    site = harness.FixtureServer(Site)
    try:
        Browser.setUpClass()
        rows = list(measure(site.origin + '/', args.pages))
        for mode in ('sleep', 'expect'):
            group = [row for row in rows if row['mode'] == mode]
            summary = {'mode': mode, 'verified': len(group), 'hidden': sum(r['hidden'] for r in group)}
            for name in ('dispatch', 'first', 'network', 'settle', 'quiet', 'extra', 'total'):
                values = sorted(row[name] for row in group)
                summary[name + '_ms'] = {'median': round(statistics.median(values), 1),
                                         'p95': round(values[math.ceil(len(values) * .95)-1], 1)}
            print(json.dumps(summary))
    finally:
        Browser.doClassCleanups()
        site.stop()


if __name__ == '__main__':
    main()
