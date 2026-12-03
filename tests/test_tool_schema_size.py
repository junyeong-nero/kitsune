"""Track the size of the core MCP tool definitions, full and first-paragraph views (#88, #31, #135),
and of the server instructions (#386)."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "tool_schema_size.py"
SNAPSHOT = ROOT / "tests" / "tool_schema_sizes.json"
CODE_FIRST_SNAPSHOT = ROOT / "tests" / "tool_schema_sizes_code_first.json"

_spec = importlib.util.spec_from_file_location("tool_schema_size", SCRIPT)
tool_schema_size = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool_schema_size)


def run_script(*args) -> str:
    env = {**os.environ, "KITSUNE_SCRIPTING": "0"}
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          env=env, capture_output=True, text=True, check=True).stdout


def measured_sizes() -> dict:
    return json.loads(run_script("--json"))


class ToolSchemaSizeTests(unittest.TestCase):
    def test_sizes_match_snapshot(self):
        if measured_sizes() == json.loads(SNAPSHOT.read_text()):
            return
        report = run_script()
        self.fail("Tool definition sizes changed (every tool is resent with each model request).\n"
                  f"{report}\nIf the change is intended, run `uv run python scripts/tool_schema_size.py "
                  "--update` and commit tests/tool_schema_sizes.json.")

    def test_core_still_has_27_tools(self):
        self.assertEqual(len(measured_sizes()), 27)

    def test_sizes_within_budget(self):
        problems = tool_schema_size.over_budget(measured_sizes())
        self.assertEqual(problems, [], "Tool definitions grew past their budget (#88). Trim them, or "
                         "raise TOTAL_BUDGETS/FIRST_PARAGRAPH_BUDGETS/TOOL_BUDGET in scripts/tool_schema_size.py "
                         "deliberately.")

    def test_budget_catches_growth(self):
        sizes = json.loads(SNAPSHOT.read_text())

        def grow_click(field, size):  # browser_click counts towards every budgeted total
            return tool_schema_size.over_budget({**sizes, "browser_click": {**sizes["browser_click"],
                                                                            field: size}})

        budget = tool_schema_size.TOOL_BUDGET
        self.assertIn(f"browser_click: {budget + 1} > per-tool budget {budget}", grow_click("total", budget + 1))
        for view, (field, budgets) in tool_schema_size.VIEWS.items():
            for label, total_budget in budgets.items():
                self.assertTrue(any(problem.startswith(f"{label} ({view}): ")
                                    for problem in grow_click(field, total_budget)), (view, label))
        self.assertEqual(set(tool_schema_size.FIRST_PARAGRAPH_BUDGETS), set(tool_schema_size.TOTAL_BUDGETS))

    def test_code_first_sizes_match_snapshot(self):
        # #691: the surface agents get by default is tracked like the legacy one.
        if tool_schema_size.measure_code_first() == json.loads(CODE_FIRST_SNAPSHOT.read_text()):
            return
        self.fail("Code-first tool definition sizes changed (resent with each model request).\n"
                  f"{run_script()}\nIf the change is intended, run `uv run python scripts/tool_schema_size.py "
                  "--update` and commit tests/tool_schema_sizes_code_first.json.")

    def test_code_first_lists_two_tools_and_browser_recover_on_demand_within_budget(self):
        sizes = tool_schema_size.measure_code_first()
        # #698: scripts take screenshots and manage tabs; browser_tabs lists only the handoff request.
        self.assertEqual(set(sizes), {"browser_tabs", "browser_run_python", "browser_recover"})
        # #698: browser_recover is listed once a session needs it.
        self.assertEqual({name for name, tool in sizes.items() if tool.get("onDemand")}, {"browser_recover"})
        self.assertEqual(tool_schema_size.code_first_over_budget(sizes), [],
                         "The code-first tool definitions grew past their budget (#691). Trim them, or raise "
                         "CODE_FIRST_TOTAL_BUDGET/CODE_FIRST_AFTER_STOP_BUDGET/CODE_FIRST_TOOL_BUDGET in "
                         "scripts/tool_schema_size.py deliberately.")

    def test_code_first_budget_catches_growth_and_stays_below_its_size_before_698(self):
        sizes = json.loads(CODE_FIRST_SNAPSHOT.read_text())
        total, tool = tool_schema_size.CODE_FIRST_TOTAL_BUDGET, tool_schema_size.CODE_FIRST_TOOL_BUDGET
        after_stop = tool_schema_size.CODE_FIRST_AFTER_STOP_BUDGET
        grown = {**sizes, "browser_run_python": {**sizes["browser_run_python"], "total": tool + 1}}
        self.assertIn(f"code-first browser_run_python: {tool + 1} > per-tool budget {tool}",
                      tool_schema_size.code_first_over_budget(grown))
        padded = {**sizes, "extra": {**sizes["browser_tabs"], "total": total}}
        self.assertTrue(any(problem.startswith("code-first: ")
                            for problem in tool_schema_size.code_first_over_budget(padded)))
        # An on-demand tool counts only towards the list after a stop.
        later = {**sizes, "extra": {**sizes["browser_tabs"], "total": after_stop, "onDemand": True}}
        self.assertEqual([problem.split(":")[0] for problem in tool_schema_size.code_first_over_budget(later)],
                         ["code-first after a stop", "code-first extra"])
        # 8,655 characters of definitions before #691, 6,019 before #698 merged the recovery tools,
        # 5,433 before #698 listed browser_recover on demand, and 3,918 at session start (5,433 after a
        # stop) before #698 moved screenshots and tab management into scripts.
        self.assertLess(total, 3_918)
        self.assertLess(after_stop, 5_433)

    def test_instructions_within_budget(self):
        sizes = tool_schema_size.measure_instructions()
        self.assertEqual(set(sizes), {"legacy", "code-first"})
        self.assertEqual(tool_schema_size.instructions_over_budget(sizes), [],
                         "The server instructions grew past their budget (#386); they are resent with every model "
                         "request. Trim them, or raise INSTRUCTIONS_BUDGETS in scripts/tool_schema_size.py "
                         "deliberately.")

    def test_instruction_budget_does_not_exceed_v071(self):
        self.assertLessEqual(tool_schema_size.INSTRUCTIONS_BUDGETS["legacy"], 747)

    def test_instructions_budget_catches_growth(self):
        budgets = tool_schema_size.INSTRUCTIONS_BUDGETS
        self.assertEqual(tool_schema_size.instructions_over_budget(budgets), [])
        for mode in ("legacy", "code-first"):
            self.assertEqual(tool_schema_size.instructions_over_budget({**budgets, mode: budgets[mode] + 1}),
                             [f"instructions ({mode}): {budgets[mode] + 1} > budget {budgets[mode]}"])
        # 843 characters of code-first instructions before #691, 627 before #698.
        self.assertLess(budgets["code-first"], 627)


if __name__ == "__main__":
    unittest.main()
