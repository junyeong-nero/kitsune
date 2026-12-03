# Kitsune

<!-- mcp-name: io.github.junyeong-nero/kitsune -->

![Kitsune: an orange fox in a browser window, connecting your browser and your AI agent](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/kitsune-hero.png)

[![kitsune-browser-mcp on PyPI](https://img.shields.io/pypi/v/kitsune-browser-mcp?label=kitsune-browser-mcp)](https://pypi.org/project/kitsune-browser-mcp/)
[![kitsune-browser on PyPI](https://img.shields.io/pypi/v/kitsune-browser?label=kitsune-browser)](https://pypi.org/project/kitsune-browser/)
[![Python](https://img.shields.io/pypi/pyversions/kitsune-browser-mcp)](https://pypi.org/project/kitsune-browser-mcp/)
[![Release](https://img.shields.io/github/v/release/junyeong-nero/kitsune)](https://github.com/junyeong-nero/kitsune/releases/latest)
[![License: MIT](https://img.shields.io/github/license/junyeong-nero/kitsune)](https://github.com/junyeong-nero/kitsune/blob/main/LICENSE)
[![Website](https://img.shields.io/badge/website-junyeong--nero.github.io%2Fkitsune-0c282a)](https://junyeong-nero.github.io/kitsune/)
[![Docs](https://img.shields.io/badge/docs-junyeong--nero.github.io%2Fkitsune%2Fdocs-orange)](https://junyeong-nero.github.io/kitsune/docs/)

**Delegate browser tasks. Keep your browser yours.**

Kitsune is an MCP server and browser extension that connects Claude Code, Codex, Pi and other
MCP clients to a recent Firefox-based browser you already use. It's built for personal
browser tasks—researching products, comparing pages, and drafting forms—rather than
cross-browser testing. Your agent opens its own background tabs while you keep working in yours.

![Claude Code asks for the user's Wikipedia tab after researching in background tabs; the user approves in Kitsune's toolbar popup, the agent jumps the tab to the right section, and the user takes the tab back and closes the agent's tabs from the popup](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/demo-handoff.gif)

<sub>Your agent asks for a tab. You approve, then take it back. <a href="https://github.com/user-attachments/assets/532e8a65-2801-4a4c-89b4-2ec8cec7322b">Watch the 45-second demo →</a></sub>

## Why Kitsune?

I built Kitsune after getting tired of switching back to my tab whenever my Playwright setup
took focus, and opening Chrome for my agent when I already used a Firefox-based browser.
I wanted browser automation that worked alongside me, not in my way.

- **Keep working while the agent works.** Agent-created tabs open in the background. Selecting a tab for the agent doesn't switch the tab you see.
- **Your tabs stay yours.** By default, the agent can read your tabs but cannot type, navigate, scroll or close them. It must request a handoff before changing one; you approve and can take it back.
- **Stay in your supported Firefox-based browser.** Reuse your existing sessions without opening a separate Chrome browser or installing WebDriver.
- **A small tool surface.** Three tools: Python for browser actions, tabs and screenshots, plus direct controls for handoff, user help and recovery.

Kitsune is designed to reduce interruptions, not eliminate them: site-opened popups and
OS-level trusted input can still move focus. See the
[shared-browser limits](https://junyeong-nero.github.io/kitsune/docs/api-reference/#shared-browser).

## Benchmark: Firefox MCP servers and agentic browsers

**On 13 realistic web tasks, pass rate did not separate Kitsune from the other tools; cost did.** In the 2026-12-03
run, Kitsune used 36% of Playwright MCP's input and 21% of mozilla/firefox-mcp's.

The MCP servers ran 13 [WebArena-Pro](https://arxiv.org/abs/2611.17955) tasks under Claude Code on 2026-12-03,
graded by the sites' backend state and the agent's answer. The Aside and EgoLite numbers are the same 13 tasks in an
earlier run, on 2026-11-20. In that run Kitsune used 100k input per attempt on these tasks, against 227k for Aside and 176k
for EgoLite.

- Playwright MCP passed 13/13; Kitsune, mozilla, Aside and EgoLite passed 12/13.
- Every miss is the same task, whose check needs a flight number: each of those agents found the right flight but
  left its number out.

[![WebArena-Pro, 13 tasks, Claude Code. MCP servers, 2026-12-03: Kitsune 12/13, 86k input tokens and 8.1 tool calls per attempt; Playwright MCP 13/13, 239k, 16.4; mozilla/firefox-mcp 12/13, 411k, 32.8. Agentic browsers, the same 13 tasks from the 2026-11-20 run: Aside 12/13, 227k, 11.6; EgoLite 12/13, 176k, 7.8.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-grouped.svg)](https://junyeong-nero.github.io/kitsune/docs/benchmark/)

<sub>claude-opus-5-5 on a Claude subscription, one attempt per task. MCP servers: 2026-12-03, Kitsune main `571ca21`
(the code of the 0.9.0 release), headless Firefox on throwaway profiles. Aside and EgoLite: 2026-11-20, in their own
apps on existing profiles. Both runs count calls and input the same way; an Aside or EgoLite call is one CLI command
running a JavaScript snippet. Input includes cache and is not billed cost. These are tasks the tools already passed,
so the set compares cost, not success. Grading has no LLM judge, so the scores are not comparable to the WebArena-Pro
paper's. The full 2026-12-03 run (four MCP servers) and the 26-task comparison with Aside and EgoLite are on the <a href="https://junyeong-nero.github.io/kitsune/docs/benchmark/">benchmark page</a>.
<a href="https://junyeong-nero.github.io/kitsune/docs/benchmark/">Results, methodology and limitations →</a></sub>

## Get started

1. [Install the browser extension](https://junyeong-nero.github.io/kitsune/docs/installation/#1-install-the-browser-extension)
    in Firefox or another [supported Firefox-based browser](https://junyeong-nero.github.io/kitsune/docs/browsers/).
2. Register the MCP server with your agents:

    <pre><code><a href="https://docs.astral.sh/uv/getting-started/installation/" title="Install uv (includes uvx)">uvx</a> kitsune-browser-mcp@latest setup</code></pre>

    Setup checks the clients it finds. Use **Space** to change the selection and **Enter** to save it.
    Restart those clients, or run `/reload` in Pi.

With the browser open, try asking:

> Research these three products in background tabs and compare them with links.
> Leave my current tab alone.

> Fill in a draft of this form. Don't submit it.

**Trust note:** Python runs locally, not in a sandbox; set `KITSUNE_SCRIPTING=0` to disable it.
Approvals do not prevent prompt injection. Use a separate profile for sensitive accounts and
read the [security guide](https://junyeong-nero.github.io/kitsune/docs/security/).

## Documentation

The website, [junyeong-nero.github.io/kitsune](https://junyeong-nero.github.io/kitsune/), has an
interactive demo of background tabs and handoff. The full documentation is at
**[junyeong-nero.github.io/kitsune/docs](https://junyeong-nero.github.io/kitsune/docs/)**:

- [Installation](https://junyeong-nero.github.io/kitsune/docs/installation/): every MCP client, version pinning, upgrades
- [Your tabs and approvals](https://junyeong-nero.github.io/kitsune/docs/your-tabs/): what limits the agent: protected tabs, per-tool approvals, ask-before-act
- [Tools](https://junyeong-nero.github.io/kitsune/docs/tools/): the default and legacy tool lists
- [Python API](https://junyeong-nero.github.io/kitsune/docs/python-api/): drive the browser from your own scripts with `pip install kitsune-browser`
- [Troubleshooting](https://junyeong-nero.github.io/kitsune/docs/troubleshooting/) ·
  [FAQ](https://junyeong-nero.github.io/kitsune/docs/faq/) ·
  [Benchmarks](https://github.com/junyeong-nero/kitsune-benchmark) ·
  [API reference](https://junyeong-nero.github.io/kitsune/docs/api-reference/)
