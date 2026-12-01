"""A field named by a <label> that wraps it, in a real browser (issue #678).

Opt-in and built on tests/real_browser_harness.py, which documents how to run it.
A label's text names the control it holds without that control's own content: a <select>
inside its <label> is named by the label, not by its options, and a <textarea> not by its
text. Snapshots, browser_forms, role= and internal:label= use that same name; role= no
longer names a select or textarea labelled with <label for> by its content either.
"""
from http.server import BaseHTTPRequestHandler
import re
import unittest

import real_browser_harness as harness

PAGES = {
    "/form": """<!doctype html><title>Search</title>
<form>
  <label>City
    <select name="city"><option value="">Any city</option><option>Albany</option><option>Toronto</option></select>
  </label>
  <label for="amenity">Amenity</label>
  <select id="amenity" name="amenity"><option value="">Any amenity</option><option>Wifi</option></select>
  <label>Guests <input name="guests"></label>
  <label>Notes <textarea name="notes">draft text</textarea></label>
  <label for="bio">Bio</label><textarea id="bio" name="bio">hello</textarea>
</form>""",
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


class RealBrowserFieldLabelNameTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(Handler)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def test_a_label_names_the_field_it_wraps_without_the_fields_content(self):
        tab = self.open_tab(f"{self.site.origin}/form")
        snapshot = self.call("/api/snapshot", {"tabId": tab, "text": False})["snapshot"]
        lines = [re.sub(r"\[ref=\w+\]", "[ref]", line.strip()) for line in snapshot.splitlines()]
        for line in ('- combobox "City" [ref] [value=""]', '- combobox "Amenity" [ref] [value=""]',
                     '- textbox "Guests" [ref] [value=""]', '- textbox "Notes" [ref] [value="draft text"]',
                     '- textbox "Bio" [ref] [value="hello"]'):
            with self.subTest(line=line):
                self.assertIn(line, lines, snapshot)

        labels = {field["name"]: field["label"] for field in self.call("/api/forms", {"tabId": tab})["fields"]}
        self.assertEqual(labels, {"city": "City", "amenity": "Amenity", "guests": "Guests", "notes": "Notes",
                                  "bio": "Bio"})

        for selector in ('role=combobox[name="City"]', 'role=combobox[name="Amenity"]',
                         'role=textbox[name="Guests"]', 'role=textbox[name="Notes"]', 'role=textbox[name="Bio"]',
                         'internal:label="City"', 'internal:label="Notes"'):
            with self.subTest(selector=selector):
                self.assert_ok(self.call("/api/hover", {"tabId": tab, "selector": selector}))
        for selector in ('role=combobox[name="City Any city Albany Toronto"]', 'role=combobox[name*="Albany"]',
                         'role=textbox[name="hello"]'):
            with self.subTest(selector=selector):
                self.assert_error(self.call("/api/hover", {"tabId": tab, "selector": selector}), "not_found", True)


if __name__ == "__main__":
    unittest.main()
