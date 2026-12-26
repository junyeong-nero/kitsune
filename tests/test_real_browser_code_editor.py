"""Issue #777 in a real browser: a code editor is read as its lines, and says what it has not mounted.

Opt-in and built on tests/real_browser_harness.py, which documents how to run it.
The page has an editor as CodeMirror 6 builds one: an editable .cm-content with preformatted text,
one .cm-line per line, and empty .cm-gap blocks as tall as the lines it has not mounted. As
CodeMirror does, it keeps the line with the cursor (the first) mounted when that is out of view.
Its file has 120 lines: indented code, a line that repeats, and blank lines. A query's text field
trims a line and Markdown collapses its spaces, so neither reads such a file; tab.editor does,
with the number of each line in the file.

From the review of #793: rich-text editors are preformatted too (ProseMirror, Quill) and read as
Markdown as before; what an editor shows in place of text (a fold, a placeholder) is not read as
text; and a read whose line numbers may be wrong says so.
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import re
import textwrap
import unittest
from unittest.mock import patch

from kitsune import script_runner
import real_browser_harness as harness
from test_real_browser_unnamed_controls import _SuiteBridge

FILE = [line for n in range(20) for line in
        (f"def step_{n}(value):", "    if value:", "        return value", "    return None", "", "")]
SECRET = "KITSUNE_FAKE_EDITOR_SECRET"

PAGE = """<!doctype html><meta charset="utf-8"><title>Editor</title>
<style>
  .cm-scroller { height: 200px; overflow: auto; font: 12px/20px monospace; width: 500px }
  .cm-content, #plain, #masked, .code { white-space: pre; outline: none; font: 12px/20px monospace }
  .cm-line, .code > div { height: 20px }
  #masked { -webkit-text-security: disc }
  #pm, #wrap { white-space: pre-wrap }
</style>
<h1>notes.py</h1>
<div class="cm-editor"><div class="cm-scroller"><div class="cm-content" contenteditable="true"></div></div></div>
<div id="plain" contenteditable="true"><div>for item in items:</div><div>    print(item)</div><div><br></div><div>done = True  </div></div>
<div class="code" id="caret" contenteditable="true"><div>a<b>😀bc</b></div><div>xy</div><div><br></div></div>
<div class="code" id="windowed" contenteditable="true"><div contenteditable="false" style="height: 60px"></div><div>xy</div></div>
<div id="rich" contenteditable="true"><p>A <b>bold</b>   claim</p></div>
<div id="pm" contenteditable="true"><h2>Release notes</h2><p>See <a href="https://example.com/changelog">the changelog</a> first.</p><ul><li>one</li><li>two</li></ul><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="chart" style="display: block; height: 300px"></div>
<div id="masked" contenteditable="true"><div>    %s</div></div>
<div id="empty" class="code" contenteditable="true"><div><span class="cm-placeholder" aria-hidden="true" contenteditable="false">Type your code</span><br></div></div>
<div id="folded" class="code" contenteditable="true"><div>function f() {<span title="unfold" contenteditable="false">…</span></div><div>}</div></div>
<div id="wrap" class="code" contenteditable="true" style="white-space: pre-wrap"><div>one</div><div>two</div><div contenteditable="false" style="height: 200px"></div></div>
<div style="display: none"><div id="hidden" class="code" contenteditable="true"><div contenteditable="false" style="height: 60px"></div><div>x</div><div>y</div></div></div>
<script>
const lines = %s;
const lineHeight = 20, scroller = document.querySelector('.cm-scroller'), content = document.querySelector('.cm-content');
const gap = height => Object.assign(document.createElement('div'),
  { className: 'cm-gap', contentEditable: 'false', style: `height: ${height}px` });
const line = text => {
  const el = Object.assign(document.createElement('div'), { className: 'cm-line' });
  if (text) el.textContent = text; else el.append(document.createElement('br'));
  return el;
};
// As CodeMirror does: the lines in view and a few around them, the line with the cursor (the
// first) though it is out of view, and a gap for the rest.
function render() {
  const first = Math.max(0, Math.floor(scroller.scrollTop / lineHeight) - 3), last = Math.min(lines.length, first + 18);
  content.replaceChildren();
  if (first > 0) content.append(line(lines[0]));
  if (first > 1) content.append(gap((first - 1) * lineHeight));
  for (let i = Math.max(first, 1) - (first ? 0 : 1); i < last; i++) content.append(line(lines[i]));
  if (last < lines.length) content.append(gap((lines.length - last) * lineHeight));
}
scroller.addEventListener('scroll', render);
render();
</script>""" % (SECRET, json.dumps(FILE))


def docs_block(heading):
    """The first python block after heading in docs/python-api.md, as a script is given it."""
    section = Path(__file__).parent.parent.joinpath("docs/python-api.md").read_text(encoding="utf-8").split(heading, 1)[1]
    return textwrap.dedent(re.search(r"```python\n(.*?)```", section, re.S)[1])


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RealBrowserCodeEditorTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Page)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def script(self, tab, code):
        return asyncio.run(script_runner.run_python(code, _SuiteBridge(self.call), tab_id=tab))

    def test_an_editor_reads_as_its_lines_with_their_numbers_and_what_it_has_not_mounted(self):
        tab = self.open_tab(self.site.origin + "/")
        ran = self.script(tab, "result = tab.editor('.cm-content')")
        self.assertTrue(ran.get("ok"), ran)
        # The 18 lines the editor has mounted, with their indentation, the repeated line and the
        # blank lines, and the 102 it has not.
        top = {"lines": FILE[:18], "numbers": list(range(1, 19)), "partial": True, "above": 0, "below": 102, "estimated": False}
        self.assertEqual(ran["result"], top)
        self.assertIn("        return value", ran["result"]["lines"])
        self.assertEqual(ran["result"]["lines"][4:6], ["", ""])
        # The element around the editor, and a line in it, mean the editor.
        for target in (".cm-editor", ".cm-scroller", ".cm-line >> nth=2"):
            self.assertEqual(self.script(tab, f"result = tab.editor({target!r})").get("result"), top, target)

        # A query trims each row; the warning says what was lost and names the read.
        ran = self.script(tab, "result = [row['text'] for row in tab.query('.cm-line', ['text'])][:3]")
        self.assertEqual(ran["result"], ["def step_0(value):", "if value:", "return value"])
        self.assertIn("These rows are lines of an editor: the text field trimmed their indentation, and the editor holds 18 "
                      "lines of its file in the page and has not mounted about 102 others. tab.editor(target) reads its "
                      "lines as they are, with the number of each in the file", ran["output"])
        # Markdown reads the editor as it reads any element, as on main, and warns of nothing.
        ran = self.script(tab, "result = tab.markdown('.cm-content')")
        self.assertEqual((ran["output"], "    if value" in ran["result"]), ("", False), ran)
        # The direct replies: lines when asked for, with the runs of line numbers.
        direct = self.call("/api/markdown", {"tabId": tab, "selector": ".cm-content", "lines": True})
        self.assertEqual(direct["markdown"], "\n".join(FILE[:18]))
        self.assertEqual(direct["editor"], {"lines": 18, "partial": True, "above": 0, "below": 102, "runs": [[1, 18]]})
        self.assertNotIn("editor", self.call("/api/markdown", {"tabId": tab, "selector": ".cm-content"}))
        self.assertEqual(self.call("/api/query", {"tabId": tab, "selector": ".cm-line"})["editor"],
                         {**direct["editor"], "trimmed": True})

    def test_selection_is_opt_in_directional_and_does_not_edit(self):
        tab = self.open_tab(self.site.origin + '/')
        def js(code):
            return self.call('/api/js', {'tabId': tab, 'code': code})['result']

        js("""(() => {
          const host = document.querySelector('#caret');
          host.focus();
          getSelection().setBaseAndExtent(host.children[1].firstChild, 1, host.querySelector('b').firstChild, 2);
          host.addEventListener('input', () => host.dataset.edited = 'yes');
          host.addEventListener('blur', () => host.dataset.blurred = 'yes');
        })()""")
        before = js('document.activeElement.outerHTML')
        result = self.script(tab, "result = tab.editor('#caret', selection=True)")['result']
        self.assertEqual(result['selection'], {'anchor': {'line': 2, 'column': 1},
                                               'focus': {'line': 1, 'column': 3},
                                               'collapsed': False, 'estimated': False})
        self.assertEqual(result['lines'], ['a😀bc', 'xy', ''])
        self.assertNotIn('selection', self.script(tab, "result = tab.editor('#caret')")['result'])
        self.assertIsNone(self.script(tab, "result = tab.editor('#plain', selection=True)")['result']['selection'])
        self.assertEqual(js('document.activeElement.outerHTML'), before)
        self.assertEqual(js('getSelection().anchorOffset'), '1')
        js("getSelection().collapse(document.querySelector('#caret').lastChild, 0)")
        caret = self.script(tab, "result = tab.editor('#caret', selection=True)['selection']")['result']
        self.assertTrue(caret['collapsed'])
        self.assertEqual(caret['focus'], {'line': 3, 'column': 0})
        js("getSelection().setBaseAndExtent(document.querySelector('#caret b').firstChild, 0, "
           "document.querySelector('h1').firstChild, 1)")
        self.assertIsNone(self.script(tab, "result = tab.editor('#caret', selection=True)")['result']['selection'])

    def test_selection_in_virtualized_folded_and_masked_editors(self):
        tab = self.open_tab(self.site.origin + '/')
        for target in ('#windowed', '#wrap', '#folded', '#masked'):
            with self.subTest(target=target):
                code = (f"(() => {{const h = document.querySelector('{target}'); h.focus(); "
                        "getSelection().collapse(h.querySelector('div:not([contenteditable])').firstChild, 1)})()")
                self.call('/api/js', {'tabId': tab, 'code': code})
                r = self.call('/api/markdown', {'tabId': tab, 'selector': target, 'lines': True, 'selection': True})
                if target == '#masked':
                    self.assertNotIn('editor', r)
                    self.assertNotIn(SECRET, str(r))
                elif target == '#folded':
                    self.assertIsNone(r['editor']['selection'])
                else:
                    pos = r['editor']['selection']
                    self.assertTrue(pos['estimated'])
                    self.assertEqual(pos['anchor'], {'line': 4 if target == '#windowed' else 1, 'column': 1})

    def test_a_background_editor_that_stops_rendering_reports_the_unread_tail(self):
        tab = self.open_tab(self.site.origin + "/")
        # Hidden tabs may stop delivering scroll events. Freeze the window deterministically.
        self.assertNotIn("error", self.call("/api/js", {"tabId": tab, "code": (
            "document.querySelector('.cm-scroller').addEventListener('scroll', "
            "event => event.stopImmediatePropagation(), true)")}))
        ran = self.script(tab, docs_block("**Collecting a numbered file."))
        self.assertTrue(ran.get("ok"), ran)
        self.assertEqual(ran["result"], {"complete": False, "stop": "no progress", "gaps": [[19, 120]],
                                         "lines": {str(n): line for n, line in enumerate(FILE[:18], 1)}})

    def test_a_script_reads_a_whole_file_by_scrolling_its_editor(self):
        tab = self.open_tab(self.site.origin + "/")
        # In this isolated profile, allow the fixture to render every viewport. Hidden Zen tabs
        # can throttle scroll events for seconds; the stalled case is tested separately.
        self.assert_ok(self.call("/api/switch-tab", {"tabId": tab}))
        # docs/python-api.md, "Code editors", as it is written there.
        loop = docs_block("**Collecting a numbered file.")
        ran = self.script(tab, loop)
        self.assertTrue(ran.get("ok"), ran)
        self.assertEqual(ran["result"], {"complete": True, "stop": "covered", "gaps": [],
                                         "lines": {str(n): line for n, line in enumerate(FILE, 1)}})
        self.assertEqual(ran["output"], "")
        # #799: 9 lines per step instead of the old loop's 10. On this fixture that takes
        # 13 scrolls (top included) instead of 12. With one read per scroll and bounds,
        # that is 27 calls instead of 25; only reads may repeat while rendering.
        operations = ran["operations"]["by_route"]
        self.assertEqual(operations["/api/scroll"], 13)
        self.assertLessEqual(operations["/api/markdown"], 5 + 12 * 2)
        # Start at the bottom, wait for the top to mount, and stop before a refused call.
        with patch.object(script_runner, "OPERATION_LIMIT", 15):
            cut = self.script(tab, loop)
        self.assertTrue(cut.get("ok"), cut)
        partial = cut["result"]
        self.assertEqual((partial["complete"], partial["stop"]), (False, "budget"))
        self.assertEqual(partial["lines"]["19"], FILE[18])
        self.assertEqual(partial["gaps"], [[len(partial["lines"]) + 1, len(FILE)]])
        # In the middle of the file the first line is still mounted, as the cursor's line is in
        # CodeMirror: the numbers jump from it to the lines in view.
        middle = self.script(tab, "tab.scroll('top', target='.cm-scroller'); tab.scroll('down', 1000, target='.cm-scroller')\n"
                                  "time.sleep(0.3)\nresult = tab.editor('.cm-content')")
        self.assertEqual(middle["result"], {"lines": [FILE[0], *FILE[47:65]], "numbers": [1, *range(48, 66)], "partial": True,
                                            "above": 0, "below": 55, "estimated": False}, middle)

    def test_an_editor_that_holds_all_its_text_is_not_partial_and_rich_text_reads_as_markdown(self):
        tab = self.open_tab(self.site.origin + "/")
        plain = ["for item in items:", "    print(item)", "", "done = True  "]
        ran = self.script(tab, "result = tab.editor('#plain')")
        self.assertEqual(ran.get("result"), {"lines": plain, "numbers": [1, 2, 3, 4], "partial": False, "above": 0, "below": 0,
                                             "estimated": False}, ran)
        self.assertEqual(ran["output"], "")
        # Rich-text editors read as Markdown, as before, whatever their white-space: ProseMirror's
        # and Quill's is preformatted, as a code editor's is.
        ran = self.script(tab, "result = [tab.markdown('#rich'), tab.markdown('#pm'), tab.query('#pm a', ['text', 'href']),"
                               " tab.query('#pm p', ['text'])]")
        self.assertEqual(ran["output"], "", ran)
        self.assertEqual(ran["result"][0], "A **bold** claim")
        self.assertEqual(ran["result"][1], "## Release notes\n\nSee [the changelog](https://example.com/changelog) first.\n\n"
                                           "- one\n- two\n\n![chart](data:image/gif;base64,R0lGODlhAQABAAAAACw=)")
        self.assertEqual(ran["result"][2:], [[{"tag": "a", "text": "the changelog", "href": "https://example.com/changelog"}],
                                             [{"tag": "p", "text": "See the changelog first."}]])
        # An editor that is not preformatted has no lines to give. One that is gives them when
        # asked, and its image is not lines it has left out.
        refused = self.script(tab, "tab.editor('#rich')")
        self.assertEqual(refused["code"], "script_error", refused)
        self.assertIn("ValueError: '#rich' is no editor with preformatted text (such as CodeMirror's .cm-content) and holds "
                      "none", refused["output"])
        asked = self.script(tab, "result = tab.editor('#pm')")
        self.assertEqual((asked["result"]["lines"], asked["result"]["partial"], asked["result"]["estimated"]),
                         (["Release notes", "See the changelog first.", "one", "two"], False, False), asked)
        # The page as a whole reads as before too: no editor field, and a query outside an editor has none.
        self.assertNotIn("editor", self.call("/api/markdown", {"tabId": tab}))
        self.assertNotIn("editor", self.call("/api/query", {"tabId": tab, "selector": "h1"}))

    def test_a_read_whose_numbers_may_be_wrong_says_so_and_a_stand_in_is_not_read_as_text(self):
        tab = self.open_tab(self.site.origin + "/")
        ran = self.script(tab, "result = {name: tab.editor('#' + name) for name in ('empty', 'folded', 'wrap', 'hidden')}")
        self.assertTrue(ran.get("ok"), ran)
        read = ran["result"]
        # A placeholder is not the file's text, and hides nothing.
        self.assertEqual(read["empty"], {"lines": [""], "numbers": [1], "partial": False, "above": 0, "below": 0, "estimated": False})
        # A fold stands for lines that are not in the page: its text is not read, and the read is
        # not one to take for the whole file.
        self.assertEqual(read["folded"], {"lines": ["function f() {", "}"], "numbers": [1, 2], "partial": False, "above": 0,
                                          "below": 0, "estimated": True, "replaced": 1})
        # Lines that can wrap: the space left for ten lines may hold fewer.
        self.assertEqual(read["wrap"], {"lines": ["one", "two"], "numbers": [1, 2], "partial": True, "above": 0, "below": 10,
                                        "estimated": True})
        # An editor that is not displayed has nothing to measure.
        self.assertEqual(read["hidden"], {"lines": ["x", "y"], "numbers": None, "partial": True, "above": 0, "below": 0,
                                          "estimated": True})
        loop = docs_block("**Collecting a numbered file.")
        wrapped = self.script(tab, loop.replace('".cm-content", ".cm-scroller"', '"#wrap", "#wrap"'))
        self.assertEqual(wrapped.get("result"), {"complete": False, "stop": "estimated", "gaps": None, "lines": {}}, wrapped)

    def test_a_masked_editor_is_not_read(self):
        tab = self.open_tab(self.site.origin + "/")
        for route, body in (("/api/markdown", {"selector": "#masked", "lines": True}), ("/api/markdown", {"selector": "#masked"}),
                            ("/api/query", {"selector": "#masked div"})):
            with self.subTest(route=route, body=body):
                reply = self.call(route, {"tabId": tab, **body})
                self.assertNotIn(SECRET, json.dumps(reply))
                self.assertNotIn("editor", reply)
        refused = self.script(tab, "tab.editor('#masked')")
        self.assertNotIn(SECRET, json.dumps(refused))
        self.assertIn("or its text is masked", refused["output"])


if __name__ == "__main__":
    unittest.main()
