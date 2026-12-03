"""scripts/count_tool_tokens.py (#698) without the count_tokens API: the definitions it counts, and
how it turns request counts into per-tool figures and totals."""
import importlib.util
from pathlib import Path
import unittest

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

    def test_per_tool_figures_are_net_of_the_preamble_and_totals_include_it(self):
        def count(tools=(), system=""):  # 10 for the request, 300 for any tool, a token per character
            return 10 + (300 if tools else 0) + sum(len(tool["description"]) for tool in tools) + len(system)

        tools = [{"name": "a", "description": "x" * 40, "input_schema": {}},
                 {"name": "b", "description": "x" * 2, "input_schema": {}}]
        result = count_tool_tokens.measure(count, {"s": {"instructions": "x" * 7, "tools": tools, "onDemand": []}})
        self.assertEqual(result["preamble"], 300)
        self.assertEqual(result["surfaces"]["s"], {"tools": {"a": 40, "b": 2}, "toolTokens": 342,
                                                   "instructions": 7, "total": 349})


if __name__ == "__main__":
    unittest.main()
