"""Site helpers (#743): matching, the result hint, loading in script workers and the MCP session hint."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from kitsune import script_runner, site_helpers

SHOP = '''"""Shop helpers."""
from dataclasses import dataclass


@dataclass
class Price:
    amount: int


def search(tab, query):
    """Search the shop."""
    return f"{query} on {tab.id}"


async def read_prices(tab):
    return []


def _private():
    pass
'''


class Client:
    def __init__(self):
        self.calls = []

    def request(self, method, route, **kwargs):
        self.calls.append(route)
        return {"ok": True, "tabId": 9} if route == "/api/new-tab" else {"ok": True}


class HelperDirectoryTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = os.path.join(temporary.name, "helpers")
        os.mkdir(self.directory)

    def save(self, name, text):
        Path(self.directory, name).write_text(text, encoding="utf-8")


class MatchingTests(unittest.TestCase):
    def test_site_domain_is_the_http_hostname_without_www(self):
        cases = {"https://www.example.com/a?b": "example.com", "http://Docs.Example.com:8080/": "docs.example.com",
                 "https://wwwx.example.com/": "wwwx.example.com", "http://127.0.0.1:5000/": "127.0.0.1",
                 "about:blank": None, "file:///tmp/example.com.html": None, "moz-extension://abc/x": None,
                 "": None, None: None}
        for url, domain in cases.items():
            with self.subTest(url=url):
                self.assertEqual(site_helpers.site_domain(url), domain)

    def test_exact_file_then_the_nearest_parent_domain(self):
        domains = {"example.com", "docs.example.com", "localhost", "127.0.0.1", "0.0.1"}
        cases = {"docs.example.com": "docs.example.com", "api.docs.example.com": "docs.example.com",
                 "shop.example.com": "example.com", "example.com": "example.com", "a.localhost": "localhost",
                 "example.org": None, "127.0.0.1": "127.0.0.1", "10.0.0.1": None}
        for domain, helper in cases.items():
            with self.subTest(domain=domain):
                self.assertEqual(site_helpers.helper_domain(domain, domains), helper)

    def test_attribute_replaces_dots_and_hyphens(self):
        self.assertEqual(site_helpers.attribute("my-shop.example.com"), "my_shop_example_com")


class HintTests(HelperDirectoryTestCase):
    def test_hint_names_public_callables_notes_and_modification_date_once(self):
        self.save("example.com.py", SHOP)
        self.save("example.com.md", "Search is under the magnifier.")
        os.utime(os.path.join(self.directory, "example.com.py"), (0, time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))))
        shown = set()
        line = site_helpers.hint(self.directory, ["https://www.docs.example.com/x", "about:blank", None], shown)
        self.assertEqual(line, "example.com (Price, search, read_prices; notes example.com.md; modified 2026-12-01) "
                               "-> help(helpers.example_com)")
        self.assertEqual(shown, {"example.com"})
        self.assertIsNone(site_helpers.hint(self.directory, ["https://example.com/"], shown))

    def test_hint_lists_eight_names_each_cut_to_forty_characters(self):
        long = "search_" + "x" * 50
        self.save("example.com.py", "".join(f"def {name}(tab):\n    pass\n" for name in
                                             [long, *(f"read_{i}" for i in range(11))]))
        line = site_helpers.hint(self.directory, ["https://example.com/"], set())
        names = line[line.index("(") + 1:line.index(";")].split(", ")
        self.assertEqual(names, [long[:39] + "…", *(f"read_{i}" for i in range(7)), "+4 more"])
        self.assertEqual(len(names[0]), 40)

    def test_hint_without_a_matching_file_or_directory_is_none(self):
        self.save("example.com.py", SHOP)
        shown = set()
        self.assertIsNone(site_helpers.hint(self.directory, ["https://example.org/", "about:blank"], shown))
        self.assertEqual(shown, set())
        self.assertIsNone(site_helpers.hint(os.path.join(self.directory, "missing"), ["https://example.com/"], set()))
        self.assertEqual(site_helpers.available(None), set())

    def test_hint_names_several_domains_a_file_that_does_not_parse_and_an_address(self):
        self.save("example.com.py", "def search(tab):\n    pass\n")
        self.save("shop.example.org.py", "def broken(:\n")
        self.save("127.0.0.1.py", "def local(tab):\n    pass\n")
        line = site_helpers.hint(self.directory, ["https://example.com/", "https://shop.example.org/",
                                                  "http://127.0.0.1:8000/", "https://example.com/again"], set())
        clauses = line.split("; modified ")
        self.assertTrue(line.startswith("example.com (search"), line)
        self.assertIn("shop.example.org (does not parse: line 1", line)
        self.assertIn("""-> help(getattr(helpers, '127_0_0_1'))""", line)
        self.assertEqual(len(clauses), 4)


class WorkerTests(HelperDirectoryTestCase):
    def run_script(self, code, client=None, **options):
        import asyncio

        return asyncio.run(script_runner.run_python(code, client or Client(), helpers=self.directory, **options))

    def test_a_script_calls_a_helper_with_its_tab(self):
        self.save("example.com.py", SHOP)
        result = self.run_script("result = [helpers.example_com.search(tab, 'tea'), "
                                 "repr(helpers.example_com.Price(3)), helpers.example_com.__name__]", tab_id=7)
        self.assertEqual(result["result"], ["tea on 7", "Price(amount=3)", "helpers.example_com"], result)

    def test_each_run_loads_the_file_from_disk(self):
        # Same size, same second: a bytecode cache keyed on mtime and size would return the old code.
        self.save("example.com.py", "VALUE = 'one'\n")
        self.assertEqual(self.run_script("result = helpers.example_com.VALUE")["result"], "one")
        self.save("example.com.py", "VALUE = 'two'\n")
        self.assertEqual(self.run_script("result = helpers.example_com.VALUE")["result"], "two")
        self.assertEqual(sorted(os.listdir(self.directory)), ["example.com.py"])  # no __pycache__

    def test_a_helper_that_fails_to_import_fails_only_the_script_that_uses_it(self):
        self.save("example.com.py", "x = 1\nraise RuntimeError('boom')\n")
        self.save("example.org.py", "def broken(:\n")
        self.assertEqual(self.run_script("result = 1")["result"], 1)
        failed = self.run_script("helpers.example_com")
        self.assertEqual(failed["code"], "script_error")
        path = os.path.join(self.directory, "example.com.py")
        self.assertIn(f"ImportError: Site helper {path} failed to import at line 2: RuntimeError: boom",
                      failed["output"])
        failed = self.run_script("helpers.example_org")
        self.assertIn(f"Site helper {os.path.join(self.directory, 'example.org.py')} failed to import: SyntaxError",
                      failed["output"])

    def test_missing_helpers_and_listing(self):
        self.save("example.com.py", SHOP)
        result = self.run_script("result = [hasattr(helpers, 'example_org'), repr(helpers)]\nhelpers.example_org")
        self.assertIn("No site helper example_org", result["output"])
        listed = self.run_script("result = repr(helpers)")["result"]
        self.assertEqual(listed, f"<site helpers in {self.directory}: example_com>")

    def test_two_files_with_the_same_name_raise_naming_both(self):
        self.save("a-b.com.py", "VALUE = 1\n")
        self.save("a.b.com.py", "VALUE = 2\n")
        result = self.run_script("result = hasattr(helpers, 'a_b_com')\nhelpers.a_b_com")
        self.assertIn(f"AttributeError: Site helper a_b_com is ambiguous: a-b.com.py, a.b.com.py in {self.directory} "
                      "all map to it", result["output"])

    def test_helpers_off_raise_on_access(self):
        import asyncio

        self.save("example.com.py", SHOP)
        result = asyncio.run(script_runner.run_python("helpers.example_com", Client()))
        self.assertIn("AttributeError: Site helpers are off (KITSUNE_HELPERS=0)", result["output"])

    def test_used_tabs_get_operation_tabs_and_opened_tabs(self):
        used = {3}
        result = self.run_script("browser.tab(5).click('#go')\nbrowser.new_tab('https://example.com/', wait=False)",
                                 used_tabs=used)
        self.assertTrue(result["ok"], result)
        self.assertEqual(used, {3, 5, 9})


PROBE = '''
import asyncio, json
from unittest.mock import patch
from mcp.shared.memory import create_connected_server_and_client_session
from kitsune import server

calls = []

def request(method, route, **kwargs):
    calls.append(route)
    if route == "/api/tabs":
        return {"tabs": [{"id": 7, "url": "https://docs.example.com/a", "active": True},
                         {"id": 9, "url": "https://shop.example.org/"}]}
    if route == "/api/new-tab":
        return {"ok": True, "tabId": 9}
    return {"ok": True}

async def main():
    results = []
    with patch.object(server._client, "request", side_effect=request):
        async with create_connected_server_and_client_session(server.mcp) as session:
            for code in ("result = helpers.example_com.search(tab)", "result = 2",
                         "browser.new_tab('https://shop.example.org/', wait=False)", "result = 4"):
                reply = await session.call_tool("browser_run_python", {"code": code})
                results.append(json.loads(reply.content[0].text))
    return {"results": results, "tabs_requests": calls.count("/api/tabs")}
print(json.dumps(asyncio.run(main())))
'''


class SessionHintTests(unittest.TestCase):
    def probe(self, helpers=True, setting=None):
        with tempfile.TemporaryDirectory() as home:
            if helpers:
                os.mkdir(os.path.join(home, "helpers"))
                Path(home, "helpers", "example.com.py").write_text("def search(tab):\n    return tab.id\n")
                Path(home, "helpers", "example.org.py").write_text("def order(tab):\n    pass\n")
            env = {key: value for key, value in os.environ.items() if not key.startswith("KITSUNE_")}
            env.update(HOME=home, KITSUNE_HOME=home, KITSUNE_SCRIPTING="1",
                       **({"KITSUNE_HELPERS": setting} if setting is not None else {}))
            reply = subprocess.run([sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        return json.loads(reply.stdout)

    def test_first_result_per_domain_in_a_session_carries_the_hint(self):
        probe = self.probe()
        first, second, opened, last = probe["results"]
        self.assertEqual(first["result"], 7)
        self.assertRegex(first["helpers"], r"^example\.com \(search; modified \d{4}-\d\d-\d\d\) "
                                           r"-> help\(helpers\.example_com\)$")
        self.assertNotIn("helpers", second)
        # A tab the script opened is on another helper's domain.
        self.assertRegex(opened["helpers"], r"^example\.org \(order; modified .*\) -> help\(helpers\.example_org\)$")
        self.assertNotIn("helpers", last)
        # Each script looks up its viewed tab. Tabs are listed again for the hint while a helper is not
        # yet named (the first three scripts), not once both are.
        self.assertEqual(probe["tabs_requests"], 7)

    def test_without_the_directory_results_and_requests_are_unchanged(self):
        probe = self.probe(helpers=False)
        self.assertTrue(all("helpers" not in result for result in probe["results"]))
        self.assertEqual(probe["tabs_requests"], 4)
        self.assertIn("No site helper example_com", probe["results"][0]["output"])

    def test_zero_turns_off_loading_and_the_hint(self):
        probe = self.probe(setting="0")
        self.assertTrue(all("helpers" not in result for result in probe["results"]))
        self.assertEqual(probe["tabs_requests"], 4)
        self.assertIn("Site helpers are off (KITSUNE_HELPERS=0)", probe["results"][0]["output"])

    def test_other_values_are_refused_at_startup(self):
        for value in ("true", "2", "off"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as home:
                env = {**os.environ, "HOME": home, "KITSUNE_HOME": home, "KITSUNE_HELPERS": value}
                reply = subprocess.run([sys.executable, "-c", "import kitsune.server"], env=env,
                                       capture_output=True, text=True, timeout=30)
                self.assertNotEqual(reply.returncode, 0)
                self.assertIn("KITSUNE_HELPERS must be 0 or 1", reply.stderr)


if __name__ == "__main__":
    unittest.main()
