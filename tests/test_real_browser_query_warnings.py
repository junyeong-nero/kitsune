"""#633: tab.query names a field no row has, and gives truncation advice only for a limit it chose.

Opt-in through KITSUNE_E2E_BROWSER; uses only the isolated real_browser_harness profile.
"""
from http.server import BaseHTTPRequestHandler
import json
import os
from statistics import median
from time import perf_counter
from unittest.mock import patch
import warnings

import kitsune
from kitsune import bridge_client, bridge_control
import real_browser_harness as harness

PAGE = ('<!doctype html><title>Query warnings</title>'
        '<button class="p-2" title="Close" aria-label="Close dialog"></button>'
        + "".join(f'<a href="/item/{i}">Item {i}</a>' for i in range(60)))


# 70 named slots including an absent field, a duplicate and a masked value. Other panels
# reuse names but do not belong to this read. The active panel exceeds the default limit.
DENSE = ('<!doctype html><meta charset="utf-8"><title>Invoice</title>'
         + ''.join('<section hidden>' + ''.join(f'<input name="f{i}" value="inactive">' for i in range(70))
                   + '</section>' for _ in range(12))
         + '<section id="current">'
         + ''.join(f'<input name="f{i}" value="{i}">' for i in range(68) if i != 13)
         + '<input name="f67" value="second"><input name="f68" type="password" value="fixture-secret">'
         + '<input name="f69" value=""></section>')


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        data = (DENSE if self.path == '/dense' else PAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class RealBrowserQueryWarningsTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Site)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def setUp(self):
        # Point the library at this class's bridge, as KITSUNE_HTTP_PORT and KITSUNE_TOKEN would.
        url = f"http://127.0.0.1:{self.bridge.http_port}"
        token = self.bridge.auth()["Authorization"].removeprefix("Bearer ")
        for patcher in (patch.object(bridge_client, "BRIDGE", url), patch.object(bridge_control, "BRIDGE", url),
                        patch.object(bridge_client, "HTTP_PORT", self.bridge.http_port),
                        patch.dict(os.environ, {"KITSUNE_TOKEN": token})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.browser = kitsune.connect()
        self.tab = self.browser.new_tab(self.site.origin + "/")
        self.addCleanup(self.tab.close)

    def query(self, *args, **kwargs):
        """tab.query's rows and the messages of the warnings it gave."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            rows = self.tab.query(*args, **kwargs)
        return rows, [str(w.message) for w in caught]

    def test_a_field_no_row_has_is_named_and_outer_html_points_to_html(self):
        rows, said = self.query("button.p-2", fields=["text", "title", "aria-label", "outerHTML"], limit=1)
        self.assertEqual(rows, [{"tag": "button", "text": "", "title": "Close", "aria-label": "Close dialog"}])
        self.assertEqual(said, ["Query fields outerHTML: no such field or attribute on any row; use html for "
                                "the inner markup or tab.html(target) for one element's outerHTML"])
        rows, said = self.query("a", fields=["herf", "href"], limit=2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(said, ["Query fields herf: no such field or attribute on any row; the fields are text, "
                                "html, href, value, src, alt, id, name, bounds, attrs, and any other name is read "
                                "as an attribute"])
        # #740: a DOM property is named with the field that holds it, which then reads it.
        rows, said = self.query("a, button", fields=["innerText", "className"], limit=1)
        self.assertEqual(rows, [{"tag": "button"}])
        self.assertEqual(said, ["Query fields innerText, className: no such field or attribute on any row; "
                                "use text for innerText, class for className"])
        rows, said = self.query("a, button", fields=["text", "class"], limit=2)
        self.assertEqual((rows, said), ([{"tag": "button", "text": "", "class": "p-2"},
                                         {"tag": "a", "text": "Item 0"}], []))
        # A built-in or an attribute some row has is not unknown, and the MCP result carries the names.
        rows, said = self.query("a", fields=["html", "href"], limit=1)
        self.assertEqual(rows, [{"tag": "a", "html": "Item 0", "href": self.site.origin + "/item/0"}])
        self.assertEqual(said, [])
        reply = self.call("/api/query", {"tabId": self.tab.id, "selector": "button, a", "limit": 3,
                                         "fields": ["title", "innerHTML", "bounds"]})
        self.assertEqual(reply["unknownFields"], ["innerHTML"])
        self.assertNotIn("unknownFields", self.call("/api/query", {"tabId": self.tab.id, "selector": "a"}))

    def test_dense_form_scoped_read_matches_individual_fields(self):
        self.tab.navigate(self.site.origin + '/dense')
        names = [f'f{i}' for i in range(70)]
        scope = '#current input[name]'
        fields = ['name', 'value']

        def collect(separate):
            buckets = {name: [] for name in names}
            selectors = [f'{scope}[name="{name}"]' for name in names] if separate else [scope]
            start = perf_counter()
            for selector in selectors:
                for row in self.tab.query(selector, fields=fields, limit=100):
                    buckets[row['name']].append(row)
            return buckets, (perf_counter() - start) * 1000

        with self.assertWarnsRegex(UserWarning, 'truncated'):
            self.assertEqual(len(self.tab.query(scope, fields=fields)), 50)
        samples = {True: [], False: []}
        for order in ((True, False), (False, True), (True, False), (False, True)):
            results = []
            for separate in order:
                rows, ms = collect(separate)
                samples[separate].append(ms)
                results.append(rows)
            self.assertEqual(*results)
        self.assertEqual(rows['f13'], [])
        self.assertEqual([r['value'] for r in rows['f67']], ['67', 'second'])
        self.assertTrue(rows['f68'][0]['redacted'])
        self.assertEqual(rows['f69'][0]['value'], '')
        payload = json.dumps(rows, separators=(',', ':'))
        self.assertNotIn('fixture-secret', payload)
        self.assertNotIn('inactive', payload)
        self.tab.evaluate('''() => {
          const old = document.querySelector('#current input[name=f69]');
          const updated = old.cloneNode();
          updated.value = 'updated';
          old.replaceWith(updated);
        }''')
        refreshed, _ = collect(False)
        self.assertEqual(refreshed['f69'][0]['value'], 'updated')
        # Fixture only: isolate selector work from end-to-end timing (which also covers
        # field reads, redaction, transport and Python). Never use evaluation in a WAP run.
        css_ms = self.tab.evaluate('''() => {
          const scope = '#current input[name]';
          const individual = Array.from({length:70}, (_, i) => `${scope}[name="f${i}"]`);
          return [individual, [scope]].map(selectors => {
            const start = performance.now();
            for (let i = 0; i < 20; i++) for (const s of selectors) document.querySelectorAll(s);
            return (performance.now() - start) / 20;
          });
        }''')
        print(f'Dense form: 70 requests {median(samples[True]):.1f} ms, scoped {median(samples[False]):.1f} ms, '
              f'CSS only {css_ms}, equal output {len(payload)} chars')

    def test_truncation_advice_only_at_the_default_limit_or_the_ceiling(self):
        rows, said = self.query("a", limit=1)
        self.assertEqual([row["text"] for row in rows], ["Item 0"])
        self.assertEqual(said, [], "an explicit small limit took the rows it asked for")
        rows, said = self.query("a", fields=["text"])
        self.assertEqual(len(rows), 50)
        self.assertEqual(said, ["Query results were truncated; narrow the selector or increase limit"])
        reply = self.call("/api/query", {"tabId": self.tab.id, "selector": "a", "limit": 1})
        self.assertEqual((reply["count"], reply["total"], reply["truncated"]), (1, 60, True))
