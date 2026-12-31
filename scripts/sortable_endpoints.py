"""Compare sortable insertion order, not just dispatch, for a list and a grid (#833).

Set KITSUNE_E2E_BROWSER to a Playwright Firefox binary. Run the two drivers separately:
  uv run --locked python scripts/sortable_endpoints.py
  python3 scripts/sortable_endpoints.py --mouse  # optional Playwright Python installation
"""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import threading

PAGE = b'''<!doctype html><style>
body {margin:0; display:grid; grid-template-columns:repeat(3,80px); width:max-content}
body.list {grid-template-columns:80px} div {height:40px; user-select:none}
</style><body><script>
function reset(layout) {
  document.body.className = layout;
  document.body.replaceChildren();
  for (const id of 'abcdef') {
    const row = document.createElement('div');
    row.id = row.textContent = id;
    row.onpointerdown = e => {
      row.setPointerCapture(e.pointerId);
      row.onpointerup = up => {
        const target = document.elementFromPoint(up.clientX, up.clientY);
        if (target.parentElement !== document.body || target === row) return;
        const box = target.getBoundingClientRect();
        const after = layout === 'list' ? up.clientY >= box.top + box.height/2
                                        : up.clientX >= box.left + box.width/2;
        if (after) target.after(row); else target.before(row);
      };
    };
    document.body.append(row);
  }
}
reset('list');
</script>'''


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


def cases(evaluate, drag):
    for layout in ('list', 'grid'):
        for source in ('a', 'c'):
            for edge in (-1, 0, 1):
                evaluate(f"window.reset('{layout}')")
                x, y = (40, 20 + edge * 16) if layout == 'list' else (40 + edge * 36, 20)
                drag(source, x, y)
                order = evaluate("Array.from(document.body.children, el => el.id).join('')")
                print(json.dumps(dict(layout=layout, source=source, target='b', offset=[x, y],
                                      order=order, index=order.index(source))))
                # This fixture inserts before the midpoint and after at or past it.
                expected = ('bacdef' if source == 'a' else 'abcdef') if edge >= 0 else (
                    'abcdef' if source == 'a' else 'acbdef')
                if order != expected:
                    raise RuntimeError(f'Expected {expected}, observed {order}')


def mouse(url):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.firefox.launch(executable_path=os.environ['KITSUNE_E2E_BROWSER'])
        page = browser.new_page()
        page.goto(url)

        def drag(source, x, y):
            start, end = (page.locator('#' + name).bounding_box() for name in (source, 'b'))
            page.mouse.move(start['x'] + 40, start['y'] + 20)
            page.mouse.down()
            page.mouse.move(end['x'] + x, end['y'] + y, steps=10)
            page.mouse.up()

        cases(page.evaluate, drag)
        browser.close()


def kitsune(url):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
    from real_browser_harness import RealBrowserTestCase as Browser
    try:
        Browser.setUpClass()
        tab = Browser.call('/api/new-tab', {'url': url, 'wait': True})['tabId']

        def evaluate(code):
            reply = Browser.call('/api/js', {'tabId': tab, 'code': code.replace('window.reset', 'window.wrappedJSObject.reset')})
            if 'error' in reply:
                raise RuntimeError(reply)
            return reply.get('result')

        def drag(source, x, y):
            reply = Browser.call('/api/drag', {'tabId': tab, 'from': '#' + source, 'to': '#b',
                                              'toOffset': {'x': x, 'y': y}, 'includeSnapshot': False})
            if not reply.get('ok'):
                raise RuntimeError(reply)

        cases(evaluate, drag)
    finally:
        Browser.doClassCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mouse', action='store_true')
    args = parser.parse_args()
    if not os.environ.get('KITSUNE_E2E_BROWSER'):
        parser.error('set KITSUNE_E2E_BROWSER')
    with HTTPServer(('127.0.0.1', 0), Page) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            (mouse if args.mouse else kitsune)(f'http://127.0.0.1:{server.server_port}/')
        finally:
            server.shutdown()
