"""#796: document replacement in real CodeMirror 6, not a DOM approximation.

Opt in to npm downloads in a temporary directory as well as the isolated browser:
KITSUNE_E2E_CODEMIRROR=1 KITSUNE_E2E_BROWSER=/path/to/firefox \
    uv run --locked --python 3.13 python -m unittest discover -s tests -p test_real_browser_codemirror_fill.py -v
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kitsune import script_runner
import real_browser_harness as harness
from test_real_browser_code_editor import docs_block
from test_real_browser_unnamed_controls import _SuiteBridge

ORIGINAL = "\n".join(["# original start", *(["    repeated()", "", "    repeated()"] * 75), "# original end"])
REPLACEMENT = "\n".join(["# new start", *(["    changed()", ""] * 102), "# new end"])
PAGE = b'''<!doctype html><meta charset=utf-8><title>CodeMirror</title>
<style>.cm-editor { height: 180px } .cm-scroller { overflow: auto }</style>
<body><script src="/fixture.js"></script>'''
FIXTURE = """
import {EditorView} from '@codemirror/view';
let changes = 0;
const events = [];
const view = new EditorView({parent: document.body, doc: %s,
  extensions: [EditorView.updateListener.of(update => { if (update.docChanged) changes++; })]});
for (const type of ['beforeinput', 'input', 'change', 'keydown']) {
  view.contentDOM.addEventListener(type, () => events.push(type), true);
}
// Only the fixture knows the model. Wait for DOM observation and layout before sampling it.
window.selectMiddle = () => {
  view.focus();
  view.dispatch({selection: {anchor: view.state.doc.line(115).from + 6,
                             head: view.state.doc.line(113).from + 4}, scrollIntoView: true});
};
window.report = async position => {
  const scroller = view.scrollDOM;
  if (position != null) scroller.scrollTop = position * (scroller.scrollHeight - scroller.clientHeight);
  await new Promise(resolve => setTimeout(resolve, 100));
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  return JSON.stringify({doc: view.state.doc.toString(), changes, events, focused: view.hasFocus,
    selection: view.state.selection.toJSON(), mounted: view.contentDOM.querySelectorAll('.cm-line').length,
    position: scroller.scrollTop / (scroller.scrollHeight - scroller.clientHeight)});
};
""" % json.dumps(ORIGINAL)


def build_fixture():
    with tempfile.TemporaryDirectory() as root:
        subprocess.run(["npm", "install", "--prefix", root, "--ignore-scripts", "--no-audit", "--no-fund", "--no-save",
                        "@codemirror/view@6.44.3", "@codemirror/state@6.7.6", "esbuild@0.28.2"], cwd=root, check=True)
        Path(root, "fixture.js").write_text(FIXTURE, encoding="utf-8")
        build = "require('esbuild').buildSync({entryPoints:['fixture.js'], bundle:true})"
        return subprocess.check_output(["node", "-e", build], cwd=root)


class _Page(BaseHTTPRequestHandler):
    bundle: bytes

    def do_GET(self):
        script = self.path == "/fixture.js"
        body = self.bundle if script else PAGE
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript" if script else "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@unittest.skipUnless(harness.BROWSER and os.environ.get("KITSUNE_E2E_CODEMIRROR") == "1",
                     "set KITSUNE_E2E_BROWSER and KITSUNE_E2E_CODEMIRROR=1 to build the npm fixture")
class RealBrowserCodeMirrorFillTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        _Page.bundle = build_fixture()
        cls.site = harness.FixtureServer(_Page)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def setUp(self):
        self.tab = self.open_tab(self.site.origin + "/")
        # CodeMirror measures its viewport on animation frames, throttled in hidden tabs.
        self.assert_ok(self.call("/api/switch-tab", {"tabId": self.tab}))

    def report(self, position=None):
        code = f"window.wrappedJSObject.report({json.dumps(position)})"
        result = self.call("/api/js", {"tabId": self.tab, "code": code})
        self.assertNotIn("error", result)
        return json.loads(result["result"])

    def assert_unchanged(self, before):
        after = self.report()
        self.assertEqual(after["doc"], ORIGINAL)
        self.assertEqual(after["changes"], 0)
        self.assertEqual(after["events"], [])
        self.assertEqual(after["selection"], before["selection"])

    def test_fill_refuses_before_editing_at_each_scroll_position(self):
        for action in ("focus", "click"):
            for position in (0, 0.5, 1):
                with self.subTest(action=action, position=position):
                    body = {"tabId": self.tab, "selector": ".cm-content"}
                    self.assert_ok(self.call("/api/" + action, body))
                    # Selector clicks can center the editor. Check the actual scroll position at fill.
                    before = self.report(position)
                    self.assertTrue(before["focused"])
                    self.assertAlmostEqual(before["position"], position, delta=0.02)
                    self.assertTrue(0 < before["mounted"] < 227, before["mounted"])
                    self.assertEqual(before["doc"], ORIGINAL)
                    result = self.call("/api/fill", {**body, "value": REPLACEMENT})
                    self.assert_unchanged(before)
                    self.assert_error(result, "not_editable", False)
                    self.assertEqual(result["state"]["reason"], "codemirror_document")

    def test_documented_scan_covers_the_real_editor_despite_buffered_lines(self):
        # #799: the same mounted lines can span multiple viewport scrolls in CM6.
        ran = asyncio.run(script_runner.run_python(docs_block("**Collecting a numbered file."),
                                                   _SuiteBridge(self.call), tab_id=self.tab, timeout=60))
        self.assertTrue(ran.get("ok"), ran)
        scan = ran["result"]
        self.assertTrue(scan["complete"], (scan["stop"], scan["gaps"]))
        self.assertEqual(scan["lines"], {str(i): line for i, line in enumerate(ORIGINAL.split("\n"), 1)})
        self.assertEqual(self.report()["doc"], ORIGINAL)

    def test_editor_selection_matches_the_model_without_probe_edits(self):
        self.call('/api/js', {'tabId': self.tab, 'code': 'window.wrappedJSObject.selectMiddle()'})
        before = self.report()
        self.assertTrue(before['focused'])
        self.assertLess(before['mounted'], 227)
        result = asyncio.run(script_runner.run_python(
            "result = tab.editor('.cm-content', selection=True)['selection']", _SuiteBridge(self.call), tab_id=self.tab))
        self.assertEqual(result.get('result'), {'anchor': {'line': 115, 'column': 6},
                                                'focus': {'line': 113, 'column': 4},
                                                'estimated': True, 'collapsed': False}, result)
        self.assert_unchanged(before)

    def test_typing_at_the_caret_still_works(self):
        body = {"tabId": self.tab, "selector": ".cm-content"}
        self.assert_ok(self.call("/api/focus", body))
        self.assert_ok(self.call("/api/type", {**body, "text": "prefix", "clear": False}))
        self.assertEqual(self.report()["doc"], "prefix" + ORIGINAL)

    def test_other_whole_document_paths_leave_the_model_alone(self):
        self.assert_ok(self.call("/api/focus", {"tabId": self.tab, "selector": ".cm-content"}))
        before = self.report(0.5)
        modifier = self.call("/api/js", {"tabId": self.tab, "code": "/Mac/.test(navigator.platform) ? 'meta' : 'ctrl'"})
        for endpoint, params in [
            ("fill", {"selector": ".cm-editor", "value": ""}),
            ("type", {"selector": ".cm-line >> nth=0", "text": REPLACEMENT, "clear": True}),
            ("set-editable-content", {"selector": ".cm-content", "value": REPLACEMENT, "clear": True}),
            ("keypress", {"key": "a", "modifiers": {modifier["result"]: True}}),
            ("form-fill", {"fields": {".cm-content": REPLACEMENT}}),
        ]:
            with self.subTest(endpoint=endpoint):
                result = self.call("/api/" + endpoint, {"tabId": self.tab, **params})
                self.assert_unchanged(before)
                if endpoint == "form-fill":  # This endpoint only writes native fields.
                    self.assert_error(result["results"][".cm-content"], "not_fillable", True)
                else:
                    self.assert_error(result, "not_editable", False)
                    self.assertEqual(result["state"]["reason"], "codemirror_document")
