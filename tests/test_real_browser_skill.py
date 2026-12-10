"""The agent skill's examples (src/kitsune/skill/SKILL.md, #744) over a stdio MCP client and a real
browser: look, act and verify in separate scripts, and its Tabs block as written."""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
import re
import sys
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from kitsune import setup
import real_browser_harness as harness

PAGE = """<!doctype html><title>Order</title>
<main><h1>Order</h1>
<label>Name <input id=name></label>
<label>Email <input id=email></label>
<button id=place type=button>Place order</button>
<p id=status></p></main>
<script>
document.getElementById('place').addEventListener('click', () => setTimeout(() => {
  document.getElementById('status').textContent = 'Order placed';
}, 300));
</script>
"""


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        data = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def skill_block(heading):
    """The first python block under a ## heading of the packaged skill."""
    section = setup.SKILL_SOURCE.read_text(encoding="utf-8").split(f"\n## {heading}\n", 1)[1]
    return re.search(r"```python\n(.*?)```", section, re.S)[1]


class RealBrowserSkillTests(harness.RealBrowserTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = harness.FixtureServer(_Site)
        cls.addClassCleanup(cls.site.stop)
        super().setUpClass()

    def run_scenario(self, run):
        async def scenario():
            env = {**self.bridge.env, "KITSUNE_SCRIPTING": "1", "KITSUNE_OWNER_ID": "skill"}
            params = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"], env=env)
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                await run(session)
        asyncio.run(asyncio.wait_for(scenario(), 90))

    async def script(self, session, code):
        reply = await session.call_tool("browser_run_python", {"code": code})
        self.assertFalse(reply.isError, reply)
        return reply

    def test_look_then_act_on_the_refs_seen_and_verify(self):
        async def run(session):
            opened = await self.script(session, f"t = browser.new_tab({self.site.origin!r}); result = t.id")
            tab_id = json.loads(opened.content[0].text)["result"]
            self.addCleanup(self.call, "/api/close-tab", {"tabId": tab_id})

            look = skill_block("Look, act, verify").replace('result = tab.snapshot("main")',
                                                             f'tab = browser.tab({tab_id})\nresult = tab.snapshot("main")')
            snapshot = json.loads((await self.script(session, look)).content[0].text)["result"]
            refs = {name: re.search(rf'{role} "{name}".*?\[ref=(e\d+)\]', snapshot)[1]
                    for role, name in (("textbox", "Name"), ("textbox", "Email"), ("button", "Place order"))}

            # The skill's grouped script, on the refs the look returned, then its wait.
            group = skill_block("Group actions whose targets you know")
            for example, name in (("e12", "Name"), ("e13", "Email"), ("e15", "Place order")):
                group = group.replace(f'"{example}"', f'"{refs[name]}"')
            code = (f"tab = browser.tab({tab_id})\n" + group
                    + 'tab.wait_for(text="Order placed", timeout=10000)\n')
            result = json.loads((await self.script(session, code)).content[0].text)["result"]
            self.assertIsInstance(result, str)
            values = [field["value"] for field in self.call("/api/forms", {"tabId": tab_id})["fields"]]
            self.assertEqual(values, ["Ada", "ada@example.com"])
            self.assertIn("Order placed", self.call("/api/page-text", {"tabId": tab_id})["text"])

            # A script that prints nothing and sets no result returns its last action's snapshot.
            last = json.loads((await self.script(
                session, f'browser.tab({tab_id}).fill("{refs["Name"]}", "Bo")')).content[0].text)
            self.assertEqual(last["result"]["last_action"], "/api/fill", last)

            helped = json.loads((await self.script(session, "help(tab.query)")).content[0].text)
            self.assertIn("Help on method query", helped["output"])
        self.run_scenario(run)

    def test_the_tabs_example_runs_as_written(self):
        async def run(session):
            before = {tab["id"] for tab in self.call("/api/tabs")["tabs"]}
            code = skill_block("Tabs").replace('"https://example.com"', repr(self.site.origin))
            reply = await self.script(session, code)
            self.assertEqual(reply.content[0].type, "image", reply)
            reply_json = json.loads(reply.content[1].text)
            self.assertIn("Order", reply_json["output"])
            self.assertEqual({tab["id"] for tab in self.call("/api/tabs")["tabs"]}, before, "the tab was closed")
        self.run_scenario(run)


if __name__ == "__main__":
    unittest.main()
