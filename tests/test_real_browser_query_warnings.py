"""#633, #829, #851, #852: query warnings, dense form reads, rerender folder snapshots, and recovery probes.

Opt-in through KITSUNE_E2E_BROWSER; uses only the isolated real_browser_harness profile.
"""
from http.server import BaseHTTPRequestHandler
import json
import os
import re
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


# #851: rerendering folder view with surrounding chrome and a redacted share pin.
FOLDER = (
    '<!doctype html><meta charset="utf-8"><title>MyDrive</title><nav id="chrome">'
    + ''.join(f'<a href="/drive/s{i}">Drive section {i}</a><button type="button">Pin {i}</button>' for i in range(24))
    + '<input type="password" id="share-pin" value="folder-pin-secret"></nav>'
    '<main><button id="open-inbox" type="button">Inbox</button><button id="open-archive" type="button">Archive</button>'
    '<section id="folder-panel"><h2 id="folder-heading">Inbox</h2><ul id="folder-list"></ul></section></main>'
    '<script>const s={inbox:["alpha.pdf","beta.csv","trash.tmp","notes.md"],archive:["keep.txt"],cur:"inbox",writes:[],renders:0};'
    'function render(){s.renders++;document.getElementById("folder-heading").textContent=s.cur==="inbox"?"Inbox":"Archive";'
    'document.getElementById("folder-list").replaceChildren(...s[s.cur].map(f=>{const li=document.createElement("li"),'
    'a=document.createElement("a");a.href="#file-"+f;a.textContent=f;li.append(a);if(s.cur==="inbox"){'
    'for(const [act,lbl] of [["move","Move"],["delete","Delete"]]){const b=document.createElement("button");'
    'b.type="button";b.textContent=lbl+" "+f;b.onclick=()=>{s.inbox=s.inbox.filter(x=>x!==f);'
    'if(act==="move")s.archive.push(f);s.writes.push(act+":"+f);render();};li.append(" ",b);}}return li;}));'
    'document.body.dataset.state=JSON.stringify({inbox:s.inbox,archive:s.archive,writes:s.writes,renders:s.renders});}'
    'document.getElementById("open-inbox").onclick=()=>{s.cur="inbox";render();};'
    'document.getElementById("open-archive").onclick=()=>{s.cur="archive";render();};render();</script>'
)

# #852: hidden duplicates, changing child rows, strict visible duplicates, and absent controls.
RECOVERY = (
    '<!doctype html><meta charset="utf-8"><title>Sales Order</title><nav id="desk-nav">'
    + ''.join(f'<a href="/erp/m{i}">Module {i}</a><button type="button">Quick {i}</button>' for i in range(20)) + '</nav>'
    + ''.join('<section hidden><input name="customer" value="inactive"><input name="qty" value="99">'
              '<input name="item_0" value="inactive-row"><input type="password" name="api_secret" value="erp-secret">'
              '<button type="button" aria-label="Add Row"><svg></svg></button></section>' for _ in range(6))
    + '<section id="active-panel"><input name="customer" value="Acme"><input name="qty" value="3">'
    '<input type="password" name="api_secret" value="erp-secret"><aside id="totals">Total 3</aside>'
    '<button id="add-row" type="button" aria-label="Add Row"><svg></svg></button>'
    '<button class="row-act" type="button">Apply</button><button class="row-act" type="button">Apply</button>'
    '<table><tbody id="line-rows"><tr><td><input name="item_0" value="SKU-1"></td></tr>'
    '<tr><td><input name="item_1" value="SKU-2"></td></tr></tbody></table></section>'
    '<script>const w={add:0,apply:0},sync=()=>document.body.dataset.writes=JSON.stringify(w);'
    'document.getElementById("add-row").onclick=()=>{w.add++;document.getElementById("line-rows").innerHTML='
    '\'<tr><td><input name="item_0" value="SKU-1-rev"></td></tr><tr><td><input name="item_1" value="SKU-2"></td></tr>'
    '<tr><td><input name="item_2" value="SKU-3"></td></tr>\';sync();};'
    'for(const b of document.querySelectorAll(".row-act"))b.onclick=()=>{w.apply++;sync();};sync();</script>'
)


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        pages = {'/dense': DENSE, '/folder': FOLDER, '/recovery': RECOVERY}
        data = pages.get(self.path, PAGE).encode()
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

    def _body_json(self, attr):
        return json.loads(self.tab.query('body', fields=[attr], limit=1)[0][attr])

    def test_folder_rerender_scoped_and_delta_reads_match_full_snapshots(self):
        def ref_of(snap, label):
            match = re.search(re.escape(label) + r' \[ref=(e\d+)\]', snap)
            self.assertIsNotNone(match, f'{label} missing from:\n{snap}')
            return match.group(1)

        def run_workflow(full, check_stale=False):
            self.tab.navigate(self.site.origin + '/folder')
            start = perf_counter()
            first = self.tab.snapshot() if full else self.tab.snapshot('#folder-panel')
            texts, snapshots = [first], 1
            stale_delete = ref_of(first, 'button "Delete trash.tmp"')
            moved = self.tab.click(ref_of(first, 'button "Move alpha.pdf"'))
            self.assertTrue(moved.get('snapshot_delta'), moved)
            texts.append(moved['snapshot'])
            if check_stale:
                with self.assertRaises(kitsune.KitsuneError) as stale:
                    self.tab.click(stale_delete)
                self.assertEqual((stale.exception.code, stale.exception.state.get('reason')),
                                 ('stale_ref', 'element_removed'))
                self.assertEqual(self._body_json('data-state')['writes'], ['move:alpha.pdf'])
            if full:
                texts.append(self.tab.snapshot())
                snapshots += 1
            delete_ref = ref_of(texts[-1], 'button "Delete trash.tmp"')
            for click_res in (self.tab.click(delete_ref), self.tab.click('#open-archive')):
                self.assertTrue(click_res.get('snapshot_delta'), click_res)
                texts.append(click_res['snapshot'])
            if full:
                texts.append(self.tab.snapshot())
                snapshots += 1
            elapsed_ms, verified = (perf_counter() - start) * 1000, texts[-1]
            self.assertFalse(any('folder-pin-secret' in text for text in texts))
            self.assertIn('link "alpha.pdf"', verified)
            self.assertIn('link "keep.txt"', verified)
            self.assertNotIn('link "trash.tmp"', verified)
            return self._body_json('data-state'), snapshots, sum(len(t.encode()) for t in texts), elapsed_ms

        expected = {'inbox': ['beta.csv', 'notes.md'], 'archive': ['keep.txt', 'alpha.pdf'],
                    'writes': ['move:alpha.pdf', 'delete:trash.tmp'], 'renders': 4}
        self.assertEqual(run_workflow(False, check_stale=True)[0], expected)
        samples = {True: [], False: []}
        for order in ((True, False), (False, True)):
            states = []
            for full in order:
                state, *metrics = run_workflow(full)
                samples[full].append(metrics)
                states.append(state)
            self.assertEqual(states, [expected, expected])
        (full_reads, full_bytes), (scoped_reads, scoped_bytes) = samples[True][0][:2], samples[False][0][:2]
        self.assertLess(scoped_reads, full_reads)
        self.assertLess(scoped_bytes, full_bytes)
        print(f'#851 folder rerender: full {full_reads} snapshots/{full_bytes} bytes/'
              f'{median(x[2] for x in samples[True]):.1f} ms vs scoped+delta {scoped_reads} snapshots/'
              f'{scoped_bytes} bytes/{median(x[2] for x in samples[False]):.1f} ms '
              f'(writes={len(expected["writes"])}, renders={expected["renders"]})')

    def test_recovery_scoped_css_and_hints_avoid_repeated_probes(self):
        def run_path(individual):
            self.tab.navigate(self.site.origin + '/recovery')
            queries = errors = nbytes = 0
            start = perf_counter()

            def q(selector, fields=('name', 'value')):
                nonlocal queries, errors, nbytes
                queries += 1
                try:
                    rows, said = self.query(selector, fields=list(fields), limit=100)
                except kitsune.KitsuneError as exc:
                    errors += 1
                    nbytes += len(str(exc).encode())
                    raise
                nbytes += len(json.dumps(rows, separators=(',', ':')).encode())
                return rows, said

            def fail_click(target, code, retryable):
                nonlocal errors, nbytes
                with self.assertRaises(kitsune.KitsuneError) as err:
                    self.tab.click(target)
                errors += 1
                nbytes += len(str(err.exception).encode())
                self.assertEqual((err.exception.code, err.exception.retryable), (code, retryable))
                return err.exception

            if individual:
                for bad in ('button:has-text("Add Row")', 'input[name='):
                    with self.assertRaises(kitsune.KitsuneError) as err:
                        q(bad)
                    self.assertEqual((err.exception.code, err.exception.retryable), ('unsupported_selector', False))
                unscoped, _ = q('input[name="customer"]')
                self.assertEqual((len(unscoped), 'inactive' in json.dumps(unscoped)), (7, True))
                found = {n: (q(f'#active-panel input[name="{n}"]')[0] or [None])[0]
                         for n in ('customer', 'qty', 'api_secret', 'coupon_code', 'tax_id')}
                empty, said = q('complementary', fields=('text',))
                self.assertEqual((empty, any('aside' in m for m in said)), ([], True))
                summary = q('#active-panel aside', fields=('text',))[0][0]['text']
                fail_click('text=Add Row', 'not_found', True)
                self.assertNotIn('role=button', fail_click('text=Apply Discount', 'not_found', True).hint or '')
                self.assertEqual(fail_click('#active-panel button.row-act', 'ambiguous_target', False).state.get('matches'), 2)
                self.assertEqual(self._body_json('data-writes'), {'add': 0, 'apply': 0})
                self.tab.click('#add-row')
                rows_after = {n: r[0]['value'] for n in ('item_0', 'item_1', 'item_2', 'item_3')
                              if (r := q(f'#line-rows input[name="{n}"]')[0])}
            else:
                panel, _ = q('#active-panel input[name], #active-panel aside', fields=('name', 'value', 'text'))
                found = {r['name']: r for r in panel if 'name' in r}
                summary = next(r['text'] for r in panel if r['tag'] == 'aside')
                hinted = re.search(r'role=button\[name="Add Row"\]', fail_click('text=Add Row', 'not_found', True).hint or '')
                self.assertIsNotNone(hinted)
                self.assertEqual(self._body_json('data-writes'), {'add': 0, 'apply': 0})
                self.tab.click(hinted.group(0))
                rows_after = {r['name']: r['value'] for r in q('#line-rows input[name]')[0]}
            elapsed_ms = (perf_counter() - start) * 1000
            self.assertEqual(self._body_json('data-writes'), {'add': 1, 'apply': 0})
            result = {'customer': found['customer']['value'], 'qty': found['qty']['value'],
                      'api_secret_redacted': bool(found['api_secret'].get('redacted')),
                      'coupon_code': found.get('coupon_code'), 'summary': summary, 'rows_after': rows_after}
            encoded = json.dumps(result, separators=(',', ':'))
            self.assertNotIn('erp-secret', encoded)
            self.assertNotIn('inactive', encoded)
            return result, queries, errors, nbytes, elapsed_ms

        expected = {'customer': 'Acme', 'qty': '3', 'api_secret_redacted': True, 'coupon_code': None,
                    'summary': 'Total 3', 'rows_after': {'item_0': 'SKU-1-rev', 'item_1': 'SKU-2', 'item_2': 'SKU-3'}}
        samples = {True: [], False: []}
        for order in ((True, False), (False, True)):
            results = []
            for individual in order:
                res, *metrics = run_path(individual)
                samples[individual].append(metrics)
                results.append(res)
            self.assertEqual(results, [expected, expected])
        full_snap_bytes = len(self.tab.snapshot().encode())
        (ind_q, ind_err, ind_bytes), (scp_q, scp_err, scp_bytes) = samples[True][0][:3], samples[False][0][:3]
        self.assertLess(scp_q, ind_q)
        self.assertLess(scp_err, ind_err)
        self.assertLess(scp_bytes, ind_bytes)
        self.assertLess(scp_bytes, full_snap_bytes)
        print(f'#852 recovery: individual {ind_q} queries/{ind_err} errors/{ind_bytes} bytes/'
              f'{median(x[3] for x in samples[True]):.1f} ms vs scoped+hint {scp_q} queries/{scp_err} errors/'
              f'{scp_bytes} bytes/{median(x[3] for x in samples[False]):.1f} ms '
              f'(useful_fields=6, full_snapshot={full_snap_bytes} bytes)')
