"""scripts/count_tool_tokens.py (#698) without the count_tokens API: the definitions it counts, and
how it turns request counts into per-tool figures and totals."""
import importlib.util
import os
from pathlib import Path
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "count_tool_tokens.py"
_spec = importlib.util.spec_from_file_location("count_tool_tokens", SCRIPT)
count_tool_tokens = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(count_tool_tokens)


class CountToolTokensTests(unittest.TestCase):
    def test_code_first_lists_browser_recover_only_on_demand(self):
        code_first = count_tool_tokens.surface_definitions("1")
        self.assertIn("browser_run_python", [tool["name"] for tool in code_first["tools"]])
        self.assertEqual([tool["name"] for tool in code_first["onDemand"]], ["browser_recover"])
        self.assertTrue(code_first["instructions"])
        self.assertEqual(count_tool_tokens.surface_definitions("0")["onDemand"], [])

    def test_definitions_ignore_the_callers_kitsune_settings(self):
        plain = count_tool_tokens.surface_definitions("1")
        with mock.patch.dict(os.environ, {"KITSUNE_USER_TABS": "read-only", "KITSUNE_SCRIPTING": "0"}):
            self.assertEqual(count_tool_tokens.surface_definitions("1"), plain)

    def test_per_tool_figures_are_net_of_the_preamble_and_totals_include_it(self):
        def count(tools=(), system=""):  # 10 for the request, 300 for any tool, a token per character
            return 10 + (300 if tools else 0) + sum(len(tool["description"]) for tool in tools) + len(system)

        tools = [{"name": "a", "description": "x" * 40, "input_schema": {}},
                 {"name": "b", "description": "x" * 2, "input_schema": {}}]
        result = count_tool_tokens.measure(count, {"s": {"instructions": "x" * 7, "tools": tools, "onDemand": []}})
        self.assertEqual(result["preamble"], 300)
        self.assertEqual(result["surfaces"]["s"], {"tools": {"a": 40, "b": 2}, "toolTokens": 342,
                                                   "instructions": 7, "total": 349})

    def test_a_name_with_another_definition_on_another_surface_gets_its_own_figure(self):
        def count(tools=(), system=""):
            return 10 + (300 if tools else 0) + sum(len(tool["description"]) for tool in tools) + len(system)

        def surface(description):
            return {"instructions": "", "onDemand": [],
                    "tools": [{"name": "browser_tabs", "description": description, "input_schema": {}}]}

        result = count_tool_tokens.measure(count, {"code-first": surface("x" * 5), "legacy": surface("x" * 50)})
        self.assertEqual(result["surfaces"]["code-first"]["tools"], {"browser_tabs": 5})
        self.assertEqual(result["surfaces"]["legacy"]["tools"], {"browser_tabs": 50})

    def test_an_api_key_wins_over_an_oauth_token_which_needs_the_beta_header(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "key", "ANTHROPIC_AUTH_TOKEN": "token"}):
            self.assertEqual(count_tool_tokens.auth_headers(), {"x-api-key": "key"})
        with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "token"}):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            self.assertEqual(count_tool_tokens.auth_headers(),
                             {"authorization": "Bearer token", "anthropic-beta": "oauth-2025-04-20"})
        with mock.patch.dict(os.environ, {}):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
            with self.assertRaises(SystemExit):
                count_tool_tokens.auth_headers()

    def test_an_api_error_exits_with_the_status_and_body_not_the_credentials(self):
        class Client:
            def post(self, url, json, timeout, headers):
                self.headers = headers
                return mock.Mock(status_code=401, text='{"error": "invalid x-api-key"}')

        client = Client()
        with self.assertRaises(SystemExit) as raised:
            count_tool_tokens.counter(client, {"x-api-key": "secret-key"})()
        self.assertEqual(client.headers["x-api-key"], "secret-key")
        self.assertIn("HTTP 401", str(raised.exception.code))
        self.assertNotIn("secret-key", str(raised.exception.code))


if __name__ == "__main__":
    unittest.main()
