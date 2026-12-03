"""Count the tokens of Kitsune's MCP fixed cost with Anthropic's count_tokens API (#691, #698).

    ANTHROPIC_API_KEY=... uv run python scripts/count_tool_tokens.py
    ANTHROPIC_AUTH_TOKEN=... uv run python scripts/count_tool_tokens.py   # OAuth token, bearer auth

The fixed cost is what tools/list and the initialize instructions add to every request. Each
figure is the input tokens of a one-word request with the definitions minus the same request
without them, the method of kitsune-benchmark's scripts/mcp_tools_cost.py: the tools as `tools`
(name, description, inputSchema), the instructions as system text. A request with any tool also
carries a tool-use preamble, measured as what one empty tool adds; the per-tool figures are net of
it, the totals include it. Surfaces: code-first at session start, code-first after a needs_user
stop (with the tools it lists on demand, browser_recover), and legacy (KITSUNE_SCRIPTING=0).
tool_schema_size.py budgets the same definitions in characters, which need no API key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys

MODEL = "claude-opus-5-5"
COUNT_TOKENS_URL = "https://api.anthropic.com/v1/messages/count_tokens"
EMPTY_TOOL = {"name": "t", "description": "", "input_schema": {"type": "object"}}


def definitions(scripting: str) -> dict:
    """Instructions and tool definitions the server publishes with KITSUNE_SCRIPTING=scripting, and
    the ones it lists only once a session needs them (ON_DEMAND_TOOLS, absent before #698). The
    server reads the variable at import, so one process gives one surface."""
    os.environ["KITSUNE_SCRIPTING"] = scripting
    from kitsune import server

    def anthropic(tool) -> dict:
        return {"name": tool.name, "description": tool.description or "", "input_schema": tool.inputSchema}

    listed = asyncio.run(server.mcp.list_tools())
    names = {tool.name for tool in listed}
    on_demand = getattr(server, "ON_DEMAND_TOOLS", frozenset()) if scripting == "1" else frozenset()
    extra = [tool for name, tool in asyncio.run(server.mcp.all_tools()).items()
             if name in on_demand and name not in names] if on_demand else []
    return {"instructions": server.mcp._mcp_server.instructions or "",
            "tools": [anthropic(tool) for tool in listed], "onDemand": [anthropic(tool) for tool in extra]}


def surface_definitions(scripting: str) -> dict:
    """definitions(scripting), in a new process without the caller's KITSUNE_* settings, which change
    the instructions (KITSUNE_USER_TABS) or stop the server from importing (KITSUNE_CAPS)."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("KITSUNE_")}
    try:
        return json.loads(subprocess.run([sys.executable, __file__, "--definitions", scripting],
                                         env={**env, "KITSUNE_SCRIPTING": scripting},
                                         capture_output=True, text=True, check=True).stdout)
    except subprocess.CalledProcessError as error:
        sys.exit(f"listing the KITSUNE_SCRIPTING={scripting} surface failed:\n{error.stderr}")


def auth_headers() -> dict:
    if key := os.environ.get("ANTHROPIC_API_KEY"):
        return {"x-api-key": key}
    if token := os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return {"authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"}
    sys.exit("set ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN")


def counter(client, headers: dict):
    def count(**extra) -> int:
        body = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], **extra}
        response = client.post(COUNT_TOKENS_URL, json=body, timeout=60,
                               headers={**headers, "anthropic-version": "2023-06-01"})
        if response.status_code != 200:
            sys.exit(f"count_tokens: HTTP {response.status_code}: {response.text[:500]}")
        return response.json()["input_tokens"]
    return count


def measure(count, surfaces: dict) -> dict:
    base = count()
    preamble = count(tools=[EMPTY_TOOL]) - base
    # By definition, not name: a name can have another definition on another surface (browser_tabs).
    per_tool = {}
    for defs in surfaces.values():
        for tool in defs["tools"] + defs["onDemand"]:
            key = json.dumps(tool, sort_keys=True)
            if key not in per_tool:
                per_tool[key] = count(tools=[tool]) - base - preamble
    rows = {}
    for label, defs in surfaces.items():
        tools = defs["tools"]
        instructions = count(system=defs["instructions"]) - base if defs["instructions"] else 0
        tool_tokens = count(tools=tools) - base
        rows[label] = {"tools": {tool["name"]: per_tool[json.dumps(tool, sort_keys=True)] for tool in tools},
                       "toolTokens": tool_tokens, "instructions": instructions, "total": tool_tokens + instructions}
    return {"model": MODEL, "preamble": preamble, "surfaces": rows}


def report(result: dict) -> str:
    lines = [f"model {result['model']}; tool-use preamble {result['preamble']} (in totals, not in per-tool figures)"]
    for label, row in result["surfaces"].items():
        lines.append(f"{label}:")
        by_size = sorted(row["tools"].items(), key=lambda item: -item[1])
        lines += [f"  {name:<32}{tokens:>7,}" for name, tokens in by_size]
        lines.append(f"  {'initialize instructions':<32}{row['instructions']:>7,}")
        lines.append(f"  {'total (%d tools + instructions)' % len(row['tools']):<32}{row['total']:>7,}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the counts as JSON")
    parser.add_argument("--definitions", choices=("0", "1"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.definitions:
        print(json.dumps(definitions(args.definitions)))
        return 0
    headers = auth_headers()
    code_first, legacy = surface_definitions("1"), surface_definitions("0")
    surfaces = {"code-first": code_first}
    if code_first["onDemand"]:
        surfaces["code-first after a needs_user stop"] = {
            **code_first, "tools": code_first["tools"] + code_first["onDemand"], "onDemand": []}
    surfaces["legacy (KITSUNE_SCRIPTING=0)"] = legacy
    import httpx

    with httpx.Client() as client:
        result = measure(counter(client, headers), surfaces)
    print(json.dumps(result, indent=2) if args.json else report(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
