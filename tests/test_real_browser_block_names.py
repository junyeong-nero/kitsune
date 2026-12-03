"""Names built from block-level children, in a real browser (issue #679).

Opt-in and built on tests/real_browser_harness.py, which documents how to run it.
The text of children that are not inline by computed display (and <br>, table cells, list items)
is joined with a space, as a browser's accessibility tree does: <button><div>Chicago</div>
<div>ORD</div></button> is button "Chicago ORD", and so are flex items. Inline children with no
whitespace between them stay joined. browser_find shows and matches the same text.
"""
from http.server import BaseHTTPRequestHandler
import unittest

import real_browser_harness as harness

LONG = "".join(f"<div>Feature{i:02d}</div>" for i in range(40))
PAGES = {
    "/blocks": f"""<!doctype html><title>Blocks</title>
<button><div>Chicago</div><div>USA</div><div>ORD</div><div>$128</div></button>
<ul role="listbox"><li role="option"><div>Seoul (ICN)</div><div>Incheon International Airport</div></li></ul>
<button><span>All Items</span><span>8</span></button>
<button style="display:flex"><span>Shared</span><span>3</span></button>
<button><div style="display:inline">Inline</div><div style="display:inline">Div</div></button>
<button>Line one<br>Line two</button>
<label for=email><div>Email</div><div>required</div></label><input id=email>
<button>{LONG}</button>""",
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        page = PAGES.get(self.path)
        if page is None:
            self.send_error(404)
            return
        data = page.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class RealBrowserBlockNameTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(Handler)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def test_block_level_children_are_joined_with_a_space(self):
        tab = self.open_tab(f"{self.site.origin}/blocks")
        snapshot = self.call("/api/snapshot", {"tabId": tab})["snapshot"]
        for line in ('button "Chicago USA ORD $128"', 'option "Seoul (ICN) Incheon International Airport"',
                     'button "All Items8"', 'button "Shared 3"', 'button "InlineDiv"',
                     'button "Line one Line two"', 'textbox "Email required"'):
            with self.subTest(line=line):
                self.assertIn(line, snapshot)
        long_line = next(line for line in snapshot.splitlines() if "Feature00" in line)
        self.assertIn('"Feature00 Feature01 ', long_line)
        self.assertLessEqual(len(long_line.split('"')[1]), 160, "the length cut applies after spacing")

        for selector in ('role=button[name="Chicago USA ORD $128"]',
                         'role=option[name="Seoul (ICN) Incheon International Airport"]',
                         'role=button[name="All Items8"]', 'role=button[name="Shared 3"]',
                         'role=textbox[name="Email required"]', 'text="Chicago USA ORD $128"'):
            with self.subTest(selector=selector):
                self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": selector}))
        self.assert_error(self.call("/api/hover", {"tabId": tab, "selector": 'role=button[name="ChicagoUSAORD$128"]'}),
                          "not_found", True)

        found = self.call("/api/find", {"tabId": tab, "query": '"Chicago USA"'})["results"]
        self.assertEqual(found[0]["text"], "Chicago USA ORD $128", found)
        self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": f'text="{found[0]["text"]}"'}))


if __name__ == "__main__":
    unittest.main()
