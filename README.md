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

Kitsune is an MCP server and browser extension that connects Claude Code, Codex, Pi, and other
MCP clients to the Firefox-based browser you already use. Built for everyday personal tasks—researching
products, comparing pages, and drafting forms—your agent works in its own background tabs while you
keep working in yours.

![An animated illustration in three scenes. The agent opens a shop in a background tab while your notes tab stays in front. The shop asks for a sign-in: you type your ID and password into your own terminal with kitsune login, and the agent never sees them. Then the agent asks for your notes tab, and you approve the handoff in Kitsune's toolbar popup](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/demo-overview.svg)

<sub>Background tabs, a password the agent never sees, and an explicit tab handoff. <a href="https://github.com/user-attachments/assets/532e8a65-2801-4a4c-89b4-2ec8cec7322b">Watch the 45-second screen recording →</a></sub>

## Why Kitsune?

I built Kitsune after getting tired of Playwright stealing focus from my active tab—and of keeping a
separate Chrome window open for my agent when I already use a Firefox-based browser.

- **Stay in your flow.** Agent tabs open in the background, collapsed into their own Firefox tab group. Selecting a tab for the agent never switches the tab you are viewing.
- **Your tabs stay read-only.** By default, agents can read your tabs but cannot type, navigate, scroll, or close them. To modify one of your tabs, the agent must request a handoff—and you can take it back anytime.
- **Keep your Firefox-based browser.** Reuse your existing sessions in Firefox, Zen, or LibreWolf without launching Chrome or installing WebDriver.
- **A small tool surface.** Three tools: local Python scripting for browser actions, tabs, and screenshots, plus dedicated controls for handoff, user help, and recovery.

> Kitsune reduces interruptions rather than eliminating them completely: site-opened popups and
> OS-level trusted input can still move focus. See
> [shared-browser limits](https://junyeong-nero.github.io/kitsune/docs/api-reference/#shared-browser).

## Get started

**1. Install the browser extension**

Download the signed `.xpi` from the [latest GitHub release](https://github.com/junyeong-nero/kitsune/releases/latest)
([step-by-step install guide](https://junyeong-nero.github.io/kitsune/docs/installation/#1-install-the-browser-extension))
for Firefox or another [supported Firefox-based browser](https://junyeong-nero.github.io/kitsune/docs/browsers/).

**2. Register the MCP server**

<pre><code><a href="https://docs.astral.sh/uv/getting-started/installation/" title="Install uv (includes uvx)">uvx</a> kitsune-browser-mcp@latest setup</code></pre>

Setup auto-detects installed clients and installs the `kitsune-browser` agent skill where supported.
Use **Space** to toggle clients, **Enter** to save, then restart those clients (or run `/reload` in Pi).

**3. Try a prompt**

With your browser open, ask your agent:

> Research these three products in background tabs and compare them with links. Leave my current tab alone.

> Fill in a draft of this form. Don't submit it.

### Trust and safety

- **Local Python is not a sandbox.** `browser_run_python` runs locally with your user permissions. Set `KITSUNE_SCRIPTING=0` to disable it.
- **Approvals do not stop prompt injection.** Use a dedicated browser profile for sensitive accounts, restrict agent navigation with `KITSUNE_ALLOWED_DOMAINS`, and read the [security guide](https://junyeong-nero.github.io/kitsune/docs/security/).

## Benchmark

Across 18 [WebArena-Pro](https://arxiv.org/abs/2611.17955) tasks on 16 sites (Pi + `antigravity-gemini-4-neon:high`, 2026-12-21),
**Kitsune `main (8f8841e)` led on pass rate (10/18, 0 timeouts) with the lowest cache-inclusive input per attempt — 4.7×–6.2× less than the other MCP servers**
(16% of Chrome DevTools MCP's, 18% of Playwright MCP's, 21% of `mozilla/firefox-mcp`'s [8 timeouts], 62% of Aside's, and 47% of EgoLite's), with **0/107** policy-compliance flags.
Earlier runs on `claude-opus-5-5` (2026-12-16) and `antigravity-gemini-4-neon` `medium` (2026-12-14–15) showed the same input split.

[![WebArena-Pro, 18 tasks on 16 sites, Pi + antigravity-gemini-4-neon:high, 2026-12-21. MCP servers: Kitsune main (8f8841e) 10/18 (0 TO), 415k mean input and 20.4 calls; Chrome DevTools MCP 9/18 (1 TO), 2,582k, 43.2; Playwright MCP 8/18 (2 TO), 2,358k, 54.5; mozilla/firefox-mcp 6/18 (8 TO), 1,965k, 71.8. Agentic browsers: Aside 8/17 (0 TO), 674k, 20.8; EgoLite 9/18 (1 TO), 891k, 20.1.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-pi-neon-high.svg)](https://junyeong-nero.github.io/kitsune/docs/benchmark/)

| Tool | Passed (`Neon high` / `Opus`) | Timeouts (`high`) | Mean input (`high`) | Calls / attempt (`high`) |
| --- | ---: | ---: | ---: | ---: |
| **Kitsune** `main (8f8841e)` | **10/18** / **10/18** | **0** | **415k** | 20.4 |
| Aside (`2.26.1213`) | 8/17 / 8/17 | **0** | 674k | 20.8 |
| EgoLite (`0.6.5.39`) | 9/18 / 9/18 | 1 | 891k | **20.1** |
| Chrome DevTools MCP (`1.16.0`) | 9/18 / **10/18** | 1 | 2,582k | 43.2 |
| Playwright MCP (`0.0.87`) | 8/18 / **10/18** | 2 | 2,358k | 54.5 |
| `mozilla/firefox-mcp` (`0.11.2`) | 6/18 / 9/18 | 8 | 1,965k | 71.8 |

- **Code execution vs. single-action MCP:** On Neon `high`, code-first tools averaged 20.1–20.8 calls and 415k–891k cache-inclusive input per attempt (`input + cacheWrite + cacheRead`, not billed dollar cost); the other MCP servers acted strictly single-action (Playwright MCP made 0 `browser_run_code_unsafe` calls) and averaged 43.2–71.8 calls and 1,965k–2,582k input. Tool calls are not equivalent units of work across execution modes.
- **Zero timeouts under thinking `high`:** Raising thinking from `medium` to `high` pushed total timeouts across the matrix from 5 to 12 under the 600 s budget; only Kitsune (10/18, 0 timeouts, 177.0 s median) and Aside (8/17, 0 timeouts) finished without timing out.

<details>
<summary>Methodology and limitations</summary>

- **Setup:**
  - `pi 1.10.0` with `google/antigravity-gemini-4-neon:high` on 2026-12-21, 108 attempts across two same-day runs (Kitsune `main (8f8841e)` + 5 comparison arms). Opus column shows the 2026-12-16 `claude-opus-5-5` (thinking `medium`) run with Kitsune `0.9.1` (`851b0d4`).
  - MCP `exposure: "direct"`, one attempt per task, 600 s timeout, on a local Apple Silicon Colima site host.
  - `wap-057` (firefly) and `wap-171` (nextcloud) were excluded for arm64 Rosetta PHP segfaults.
- **Environments:** MCP servers ran isolated headless browsers (fresh profile per attempt); Aside and EgoLite ran in their own Chromium apps on an existing profile (each call is a CLI command running a JS snippet). Aside ran 17 tasks because a shared `localhost` cookie blocked sign-in on `wap-227`.
- **Accounting & compliance:**
  - Input tokens are cache-inclusive provider usage counters (`input + cacheWrite + cacheRead`), not billed dollar cost.
  - Timed-out cells (EgoLite 1, Chrome DevTools 1, Playwright 2, mozilla 8) include Pi `partial_stream` tokens up to the 600 s cutoff as a lower bound. Excluding them: EgoLite 831k (17), Chrome DevTools 2,401k (17), Playwright 2,083k (16), mozilla 800k (10).
  - Policy-compliance audit flagged **0/107** graded cells across all six arms on the 2026-12-21 run.
- **Grading:** Backend state and exact-answer checks without an LLM judge, so scores are not directly comparable to the WebArena-Pro paper.
- **More data:** See the <a href="https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-21-webarena-pro-six-arm-pi-neon-high.md">Neon high report (2026-12-21)</a>, the <a href="https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-16-webarena-pro-six-arm-pi-opus.md">Opus report (2026-12-16)</a>, the <a href="https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-15-webarena-pro-six-arm-pi-neon.md">Neon medium report (2026-12-15)</a>, and the <a href="https://junyeong-nero.github.io/kitsune/docs/benchmark/">benchmark page</a> for history.

</details>

[Read full results, methodology, and limitations →](https://junyeong-nero.github.io/kitsune/docs/benchmark/)

## Documentation

Explore the interactive demo at **[junyeong-nero.github.io/kitsune](https://junyeong-nero.github.io/kitsune/)**
or browse the full docs at **[junyeong-nero.github.io/kitsune/docs](https://junyeong-nero.github.io/kitsune/docs/)**:

| Guide | What it covers |
| --- | --- |
| [Installation](https://junyeong-nero.github.io/kitsune/docs/installation/) | Setup for every MCP client, version pinning, and upgrades |
| [Your tabs and approvals](https://junyeong-nero.github.io/kitsune/docs/your-tabs/) | Protected tabs, handoffs, Pause, per-tool approvals, and ask-before-act |
| [Tools](https://junyeong-nero.github.io/kitsune/docs/tools/) | Default code-first tools vs. the legacy Playwright-compatible surface |
| [Python API](https://junyeong-nero.github.io/kitsune/docs/python-api/) | Automate your browser from Python scripts (`pip install kitsune-browser`) |
| [Security](https://junyeong-nero.github.io/kitsune/docs/security/) | Threat model, navigation domain restrictions, and best practices |

More:
[Troubleshooting](https://junyeong-nero.github.io/kitsune/docs/troubleshooting/) ·
[FAQ](https://junyeong-nero.github.io/kitsune/docs/faq/) ·
[Benchmarks](https://github.com/junyeong-nero/kitsune-benchmark) ·
[API reference](https://junyeong-nero.github.io/kitsune/docs/api-reference/)

## Help test the Blood port

[Kitsune Blood](https://github.com/junyeong-nero/kitsune-blood) is an experiment in porting Kitsune’s
MCP server and browser bridge to [Blood](https://github.com/anomalyco/blood). The read-only prototype
can list tabs and take page snapshots. Interested in helping? Try it on your browser, report differences
from the Python version, or send a pull request.
