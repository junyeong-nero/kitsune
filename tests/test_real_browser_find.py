"""Issue #152 in a real browser: browser_find matches query terms, not every interactive element.

Opt-in and built on tests/real_browser_harness.py, which documents how to run it.
tests/find_query_scoring.cjs checks the scoring on a mocked DOM; here one page with a
header nav above a filter bar checks that descriptive queries find their control first,
that the header never fills the results, and that a nonsense query returns nothing.
Issue #160: on a crowded page browser_dom is capped with truncated=true, and a scoped
read returns only its subtree.
Issue #779: in a design tool's sidebar a field's caption sits in nested wrappers beside the
field. A query for the caption lists the field first and each nest of matches once.
"""
from http.server import BaseHTTPRequestHandler
import json
import re
import unittest

import real_browser_harness as harness

SECRET = "KITSUNE_FAKE_PASSWORD_000"
NAV = ["Sign in", "Store", "Home", "Discovery Queue", "Wishlist", "Points Shop", "News", "Stats"]

PAGE = """<!doctype html><title>Reviews</title>
<header><nav>%s</nav></header>
<main>
<h2>Customer reviews</h2>
<div class="filters">
<button id="review-type" aria-haspopup="listbox">Review Type</button>
<button id="playtime">Playtime</button>
<button id="filter-ko">리뷰 유형</button>
<label for="sort">Sort by</label><select id="sort"><option>Most helpful</option><option>Recent</option></select>
</div>
<p id="summary">Showing 1,234 reviews that match the filters above</p>
<label for="pw">Password</label><input id="pw" type="password">
</main>
<script>document.getElementById('pw').value = %s;</script>""" % (
    "".join(f'<a href="#">{text}</a>' for text in NAV), json.dumps(SECRET))

# A sticky-header page like the kitsune-benchmark gallery: hundreds of links before the content.
CROWDED_PAGE = """<!doctype html><title>Crowded</title>
<header><nav>%s</nav></header>
<main><section id="target"><h2>Target section</h2><button>Target action</button></section></main>""" % (
    "".join(f'<a href="#l{i}">Header link {i} with a longer label</a>' for i in range(800)))


# #779: a design tool's sidebar. Each field's caption is in three nested wrappers with the same
# text, the field itself has a one-letter label and no name, and neighbors share words ("Width",
# "Min width", "Fit width"). Rotation is named by its wrapper's title, Corner radius by a <label for>,
# Min width by its own aria-label.
def _field(caption, letter, value, field=""):
    return (f'<div class="field"><div class="field-label"><div class="tip"><span class="caption">{caption}</span>'
            f'</div></div><div class="control"><span class="unit">{letter}</span>'
            f'<input type="number" value="{value}"{field}></div></div>')


DESIGN_PAGE = """<!doctype html><meta charset="utf-8"><title>Design</title>
<style>body { margin: 0; display: flex } main { flex: 1 } aside { width: 260px } .row, .control { display: flex }
input { width: 60px }</style>
<main><h1>Board</h1><p id="note">Width is measured in pixels.</p></main>
<aside aria-label="Design"><div class="panel">
<div class="panel-title"><div class="title-inner"><span>Layout</span></div></div>
<div class="rows">
<div class="row">%s%s</div>
<div class="row">%s%s</div>
<div class="row"><div class="field" title="Rotation"><div class="control"><span class="unit">R</span>
<input type="number" value="0" placeholder="--"></div></div>
<div class="field"><label for="radius">Corner radius</label><div class="control"><span class="unit">C</span>
<input id="radius" type="number" value="4"></div></div></div>
<div class="row">%s<div class="field"><div class="tip"><button><span>Fit width</span></button></div></div></div>
</div></div></aside>""" % (
    _field("Width", "W", 320), _field("Height", "H", 200), _field("X position", "X", 40),
    _field("Y position", "Y", 64), _field("Min width", "W", 0, ' aria-label="Min width"'))


# From the review of #792: a page inside a wrapper that is focusable and nothing more, as a
# router's focus wrapper is, with an open dialog, a nested list, and a select with many options
# beside its caption.
WRAPPED_PAGE = """<!doctype html><meta charset="utf-8"><title>Files</title>
<div id="focus-wrapper" tabindex="-1">
<h2>Delete file</h2>%s<p id="how">Choose delete file to remove it for good.</p>
<ul><li id="settings">Settings<ul><li>Display settings</li><li>Sound settings</li></ul></li></ul>
<div class="field"><div><span>Typeface</span></div><div><select id="face">%s</select></div></div>
</div>
<div role="dialog" tabindex="-1" aria-label="Confirm"><h2>Discard draft</h2><p>You cannot undo a discard.</p>
<button>Discard</button></div>""" % (
    "".join(f"<p>Paragraph {i} of filler copy that makes this page longer than two hundred characters.</p>" for i in range(6)),
    "".join(f"<option>Font family {i}</option>" for i in range(30)))


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = {"/crowded": CROWDED_PAGE, "/design": DESIGN_PAGE, "/wrapped": WRAPPED_PAGE}.get(self.path, PAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RealBrowserFindTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Page)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def find(self, tab_id, query):
        return self.call("/api/find", {"query": query, "tabId": tab_id})

    def test_descriptive_queries_find_their_control_and_nonsense_finds_nothing(self):
        tab_id = self.open_tab(self.site.origin + "/reviews")
        for query, selector in (
            ("'Review Type' dropdown button in Customer reviews filters", "#review-type"),
            ("리뷰 유형 드롭다운", "#filter-ko"),
            ("sort dropdown", "#sort"),
            ("text Showing N reviews that match the filters", "#summary"),
        ):
            with self.subTest(query=query):
                results = self.find(tab_id, query)["results"]
                self.assertEqual(results[0]["selector"], selector, results)
                self.assertFalse([r for r in results if r["text"] in NAV], results)

        for query in ("xyzzy frobnicate", "xyzzy button"):
            with self.subTest(query=query):
                found = self.find(tab_id, query)
                self.assertEqual(found["results"], [], found)
                self.assertIn("No element matches", found["hint"])

        # The password's value is never matched: its words find the field only by its
        # label, exactly as a decoy with the same label does.
        secret = self.find(tab_id, SECRET)
        decoy = self.find(tab_id, SECRET.replace("FAKE", "DECOY"))
        self.assertNotIn(SECRET, json.dumps(secret))
        summary = lambda found: [(r["selector"], r["text"], r["score"]) for r in found["results"]]
        self.assertEqual(summary(secret), summary(decoy))

    def test_a_design_sidebar_lists_a_captions_field_first_and_each_nest_of_matches_once(self):
        tab_id = self.open_tab(self.site.origin + "/design")
        snapshot = self.call("/api/snapshot", {"tabId": tab_id})["snapshot"]
        fields = dict(zip(("Width", "Height", "X", "Y", "Rotation", "Corner radius", "Min width"),
                          re.findall(r'- spinbutton "[^"]*" \[ref=(e\d+)\]', snapshot)))
        self.assertEqual(len(fields), 7, snapshot)
        fit = re.search(r'- button "Fit width" \[ref=(e\d+)\]', snapshot).group(1)

        def found(query):
            results = self.find(tab_id, query)["results"]
            return results, [(r["tag"], r["text"] or r.get("label"), r["ref"] if r["interactive"] else None)
                             for r in results]

        # The field a caption stands beside is first, with the caption as its label; then the other
        # controls that have the word, then the texts that do. No wrapper of any of them is listed.
        _, width = found("width")
        self.assertEqual(width, [("input", "Width W", fields["Width"]), ("input", "Min width", fields["Min width"]),
                                 ("button", "Fit width", fit), ("span", "Width", None), ("span", "Min width", None),
                                 ("p", "Width is measured in pixels.", None)])
        self.assertEqual(found("height")[1], [("input", "Height H", fields["Height"]), ("span", "Height", None)])
        position, listed = found("X position")
        self.assertEqual(listed[:2], [("input", "X position X", fields["X"]), ("span", "X position", None)])
        self.assertNotIn("div", [tag for tag, _, _ in listed])
        self.assertGreater(position[0]["score"], 2 * position[1]["score"])
        # A wrapper's title, a <label for> and the field's own aria-label name a field as well.
        self.assertEqual(found("rotation")[1], [("input", "Rotation R", fields["Rotation"])])
        self.assertEqual(found("corner radius")[1], [("input", "Corner radius", fields["Corner radius"]),
                                                     ("label", "Corner radius", None)])
        self.assertEqual(found("min width")[1][0], ("input", "Min width", fields["Min width"]))
        # A button is listed once: not its inner span, and not the wrappers around it.
        self.assertEqual(found("fit width")[1][0], ("button", "Fit width", fit))
        self.assertEqual([text for _, text, _ in found("fit width")[1]].count("Fit width"), 1)
        # Text that names no control is still found, as its innermost element.
        self.assertEqual(found("measured in pixels")[1], [("p", "Width is measured in pixels.", None)])
        self.assertEqual(found("layout")[1], [("span", "Layout", None)])
        # A found field's ref acts on it.
        self.assert_ok(self.call("/api/fill", {"tabId": tab_id, "ref": found("height")[0][0]["ref"], "value": "240"}))
        self.assertIn(f'spinbutton "" [ref={fields["Height"]}] [value="240"]',
                      self.call("/api/snapshot", {"tabId": tab_id})["snapshot"])
        # A CSS selector is answered as before: every match in document order, wrappers too, unscored.
        wrappers = self.find(tab_id, "div.field")["results"]
        self.assertEqual((len(wrappers), {"score" in r or "label" in r for r in wrappers}), (8, {False}))
        # wap-204 printed three such searches: 7,039 characters for these three before #779.
        printed = sum(len(json.dumps(self.find(tab_id, query)["results"])) for query in ("width", "height", "X position"))
        self.assertLess(printed, 3000)

    def test_text_in_a_focusable_wrapper_or_a_dialog_is_found_as_itself_and_a_select_by_its_caption(self):
        tab_id = self.open_tab(self.site.origin + "/wrapped")

        def found(query):
            return [(r["tag"], r["text"][:29].strip(), r.get("label")) for r in self.find(tab_id, query)["results"]]
        # The wrapper around the page is focusable, which does not make the page's text its name:
        # the heading and the paragraph are listed, as they were before #779.
        self.assertEqual(found("delete file"), [("div", "Delete file Paragraph 0 of fi", None), ("h2", "Delete file", None),
                                                ("p", "Choose delete file to remove", None)])
        # Nor is a dialog its button: its heading and its paragraph are matches of their own.
        self.assertEqual(found("discard"), [("button", "Discard", None), ("div", "Discard draft You cannot undo", None),
                                            ("h2", "Discard draft", None), ("p", "You cannot undo a discard.", None)])
        # A list item with text of its own beside its sub-list is listed with the items inside it.
        self.assertEqual(sorted(text for _, text, _ in found("settings")),
                         ["Display settings", "Settings Display settings Sou", "Sound settings"])
        # A select's options are not its caption: it is found by the caption, and says so.
        self.assertEqual(found("typeface"), [("select", "Font family 0 Font family 1 F", "Typeface"), ("span", "Typeface", None)])

    def test_dom_on_a_crowded_page_is_capped_and_scoped_reads_return_the_subtree(self):
        tab_id = self.open_tab(self.site.origin + "/crowded")
        full = self.call("/api/dom", {"tabId": tab_id})
        self.assertTrue(full.get("truncated"), {key: full[key] for key in full if key != "tree"})
        self.assertIn("selector, ref or max_depth", full["hint"])
        self.assertLessEqual(len(json.dumps(full["tree"], separators=(",", ":"))), 20000)
        self.assertIn("Header link 0", json.dumps(full["tree"]))
        self.assertNotIn("Target action", json.dumps(full["tree"]))

        scoped = self.call("/api/dom", {"tabId": tab_id, "selector": "#target"})
        self.assertNotIn("truncated", scoped)
        self.assertEqual(scoped["tree"]["tag"], "section")
        self.assertEqual([node["text"] for node in scoped["tree"]["children"]],
                         ["Target section", "Target action"])
        self.assertNotIn("Header link", json.dumps(scoped))

        by_ref = self.call("/api/dom", {"tabId": tab_id, "ref": scoped["tree"]["ref"], "maxDepth": 0})
        self.assertEqual(by_ref["tree"]["tag"], "section")
        self.assertNotIn("children", by_ref["tree"])


if __name__ == "__main__":
    unittest.main()
