# Benchmark and comparison

## WebArena-Pro, six tools, 20 tasks on 18 sites (2026-12-04)

Kitsune, [`dh1011/firefox-mcp`](https://github.com/dh1011/firefox-mcp),
[Playwright MCP](https://github.com/microsoft/playwright-mcp),
[`mozilla/firefox-mcp`](https://github.com/mozilla/firefox-mcp), Aside and EgoLite ran 20 tasks from
[WebArena-Pro](https://arxiv.org/abs/2611.17955). Each tool got one attempt per task under Claude Code
(`claude-opus-5-5`, subscription): 120 attempts with a 600 s budget each. An attempt passes only with a full score
from the task's backend-state and answer checks.

- **Tasks:** a sample over 18 of WebArena-Pro's 20 sites, one or two tasks per site, drawn with a fixed seed from the
  85 single-site tasks the benchmark can grade without an LLM judge. No tool's results were used to choose them.
- **Kitsune:** `1104bad`, the 0.9.0 release.
- **Browsers:** the four MCP servers ran Playwright's Firefox, headless, on a new profile per attempt. Aside and
  EgoLite ran in their own Chromium apps on one existing profile.

![WebArena-Pro, 20 tasks on 18 sites, Claude Code, 2026-12-04. MCP servers: Kitsune 11/20, 209k input tokens and 13.4 tool calls per attempt; Playwright MCP 10/20, 649k, 37.3; mozilla/firefox-mcp 11/20, 1,421k, 76.4. Agentic browsers, the same run: Aside 9/19, 319k, 14.9; EgoLite 12/20, 532k, 17.8.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-20.svg)

The figure shows five of the six tools; `dh1011/firefox-mcp` is in the table below. Its input and calls leave out one
task (`wap-247`) for every tool, because four tools timed out on it and a timeout has no usage record.

| Tool | Passed | Mean calls | Tool errors | Input on the 9 tasks every tool passed |
| --- | ---: | ---: | ---: | ---: |
| EgoLite 0.6.4 | **12/20** | 17.9 | 41 | 4,368k |
| **Kitsune** `1104bad` | 11/20 | **13.7** | **23** | **1,427k** |
| `mozilla/firefox-mcp` `a8e26ab` | 11/20 | 74.4 | 106 | 15,880k |
| `dh1011/firefox-mcp` `64212a5` | 10/20 | 17.5 | 57 | 2,218k |
| Playwright MCP 0.0.83 | 10/20 | 36.5 | 34 | 6,800k |
| Aside 1.26 | 9/19 | 14.6 | 57 | 2,678k |

- **Pass rate did not rank the tools.** Nine tasks passed on every tool and seven on none, so 16 of the 20 gave the
  same result everywhere.
- **One task separated the tools, and Kitsune lost it.** The task draws a board, shapes and text on Penpot's canvas.
  - mozilla and EgoLite passed. Playwright MCP and Aside reached 0.67 of the score.
  - Kitsune and dh1011 scored 0. Both send synthetic pointer events from an extension, and Penpot's canvas rejects
    them. Kitsune's real-mouse click needs an OS helper and Accessibility permission that the benchmark runtime
    does not have.
- **Two other splits were not about the tool.**
  - On a flight task all six agents chose the same flight, and only Kitsune's answer passed the check.
  - On a Notion task all six built the two tables, and only the kind EgoLite's agent chose was accepted.
- **Kitsune used the least input on the tasks every tool passed:** 64% of dh1011's, 53% of Aside's, 33% of
  EgoLite's, 21% of Playwright MCP's and 9% of mozilla's. Most of the gap to dh1011 comes from two file-management
  tasks, and there is one repeat, so read that order as provisional.
- **The tasks nobody passed** include two that need the content of songs, which no agent could hear, and one that
  four tools could not finish in 600 seconds.

Limits:

- One attempt per task.
- Aside and EgoLite did not run under the same conditions as the MCP servers: another browser engine, one profile
  shared by all 18 sites, and a Korean UI on two sites. Aside is 9 of 19 because the benchmark could not sign it in
  for one task.
- Input includes cache reads and is not billed cost.
- Grading has no LLM judge, so the scores are not comparable to the WebArena-Pro paper's.

Per-task results, setup and the problems found while running are in the
[full report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-04-webarena-pro-six-arm-claude.md).

## WebArena-Pro, four Firefox MCP servers, 13 tasks (2026-12-03)

Kitsune, [`dh1011/firefox-mcp`](https://github.com/dh1011/firefox-mcp),
[Playwright MCP](https://github.com/microsoft/playwright-mcp) and
[`mozilla/firefox-mcp`](https://github.com/mozilla/firefox-mcp) ran 13 tasks from
[WebArena-Pro](https://arxiv.org/abs/2611.17955) (NeurIPS 2026 E&D). The tasks are multi-step work on self-hosted
apps, such as registering for a course that fits a schedule or replying to email. Each server got one attempt per
task under Claude Code (`claude-opus-5-5`, subscription): 52 attempts with a 600 s budget each. An attempt passes
only with a full score from the task's backend-state and answer checks.

Kitsune is main `571ca21`, the code of the 0.9.0 release: the release commit changes only version numbers. All four
servers ran Playwright's Firefox, headless, on throwaway profiles, signed in before the timer started.

![WebArena-Pro, 13 tasks, Claude Code. MCP servers, 2026-12-03: Kitsune 12/13, 86k input tokens and 8.1 tool calls per attempt; Playwright MCP 13/13, 239k, 16.4; mozilla/firefox-mcp 12/13, 411k, 32.8. Agentic browsers, the same 13 tasks from the 2026-11-20 run: Aside 12/13, 227k, 11.6; EgoLite 12/13, 176k, 7.8.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-grouped.svg)

The figure shows three of the four servers; `dh1011/firefox-mcp` is in the table below. Its second group is Aside and
EgoLite on the same 13 tasks, taken from the [2026-11-20 run](#webarena-pro-four-way-26-tasks-2026-11-20): a
different day, in their own apps on existing profiles. Kitsune's row is from 2026-12-03; in the 2026-11-20 run
Kitsune passed all 13 with 100k input and 8.2 calls per attempt. Both runs count calls and input the same
way; an Aside or EgoLite call is one CLI command running a JavaScript snippet. Aside and EgoLite missed only the
flight-number task below, with the same flight and no number.

| Server | Fixed tokens | Passed | Tool calls | Tool errors | Input, incl. cache | Median s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `dh1011/firefox-mcp` `64212a5` | **904** | 13/13 | **90** | 8 | **1,061k** | **29.3** |
| **Kitsune** `571ca21` | 1,500 | 12/13 | 105 | **4** | 1,113k | 32.6 |
| Playwright MCP 0.0.83 | 6,796 | 13/13 | 213 | 7 | 3,112k | 30.9 |
| `mozilla/firefox-mcp` `a8e26ab` | 7,978 | 12/13 | 426 | 22 | 5,338k | 45.5 |

Fixed tokens are the `tools/list` definitions plus the `initialize` instructions, which are sent with every request
(see [below](#fixed-cost-in-tokens-2026-12-03)). Calls, errors and input are totals over the 13 tasks.

- **Pass rate did not separate the servers.** Both misses are the same task. Its answer check needs a flight
  number. All four agents reported the same flight, and the Kitsune and mozilla answers left the number out. On
  2026-12-02 all four failed this task the same way.
- **Kitsune and dh1011 cost about the same.**
  - Kitsune used 5% more input in total, and 13% more on the 12 tasks all four passed (1,025k vs 911k).
  - dh1011 was cheaper on 9 tasks and Kitsune on 4.
  - dh1011's own total moved 5% between this run and 2026-12-02, with no change to the server, so the gap is within
    run-to-run variation.
- **Playwright MCP used 2.8× Kitsune's input and mozilla 4.8×.** They took 16 and 33 calls per task against 7–8 for
  the two small-surface servers, and each call returns a snapshot.
- **Kitsune since 2026-12-02 (`71e7cd0`):**
  - Its fixed cost fell from 2,577 to 1,500 tokens per request.
  - Its total input fell only 4% (1,158k → 1,113k), because it made 105 calls instead of 96.
  - The other three servers, unchanged, moved by 1–8%.
- **Kitsune's tool errors:** four scripts stopped, each costing one extra call:
  - a selector that matched two elements;
  - a ref passed to `tab.query`;
  - a stale ref;
  - an element not found.

Limits:

- One attempt per task; one-task pass differences and the Kitsune–dh1011 order are within noise.
- In earlier runs every tool passed 12 of the 13 tasks, and the 13th changed only with the answer's wording. The
  set therefore compares cost, not success. After this run the benchmark replaced it with 33 new tasks
  ([kitsune-benchmark#164](https://github.com/junyeong-nero/kitsune-benchmark/pull/164)).
- One mozilla attempt was rerun: the site answered "Internal Server Error" on every page after the agent submitted
  the correct form. Counting it instead, mozilla is 11/13.
- Grading has no LLM judge, so these scores are not comparable to the WebArena-Pro paper's. Input counts are usage
  counters, not billed cost. The sites ran in a GitHub codespace over forwarded ports.

Source: the [kitsune-benchmark report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-03-webarena-pro-four-arm-claude.md)
and its [per-attempt CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-03-webarena-pro-four-arm-claude.csv). The earlier four-way comparison with
Aside and EgoLite, on 26 tasks under Claude Code and Codex, is under
[Earlier results](#webarena-pro-four-way-26-tasks-2026-11-20).

## Navigate throughput on one tab and on four (2026-12-01)

In `wap-247` each TravelMap `navigate` in a script took about 3 s, and four `threading.Thread`s on
four tabs were no faster than one tab
([#634](https://github.com/junyeong-nero/kitsune/issues/634)). This measures where that time goes.

**Method.** [`scripts/navigate_throughput.py`](https://github.com/junyeong-nero/kitsune/blob/main/scripts/navigate_throughput.py)
starts the real-browser harness (headless Zen 1.25b on a temporary profile, its own bridge and
ports) and times the same navigations as a plain HTTP client (`urllib`), as direct
`/api/navigate` requests and as `browser_run_python` scripts, on one tab and on four, while it
samples `/api/scheduler` and reads the bridge audit log. Two sites:

- A local threaded fixture whose document answers after 0, 300 or 2000 ms and renders its content
  client-side (a `fetch`, then a 50 ms timer), like a small SPA.
- TravelMap from `webarena-pro` (commit as checked out locally), run with uvicorn on the same host,
  12 `/?city=…` pages. Each page is about 300 KB with 63 full-size images from Airbnb's CDN.

The tables are from main `059a16c` on an Apple-silicon Mac that other test runs shared, so
single numbers vary; the fixture rows repeated within a few percent across two runs.

```bash
KITSUNE_E2E_BROWSER=/Applications/Zen.app/Contents/MacOS/zen uv run python scripts/navigate_throughput.py \
    --pages 12 [--url URL ...] [--playwright-module DIR]
```

Fixture, 12 navigations, total seconds:

| Case | 0 ms | 300 ms | 2000 ms |
| --- | ---: | ---: | ---: |
| HTTP client, one at a time | 0.03 | 3.70 | 24.11 |
| HTTP client, 4 at a time | 0.01 | 0.92 | 6.04 |
| `/api/navigate`, 1 tab | 1.10 | 4.69 | 25.14 |
| `/api/navigate`, 4 tabs from 4 threads | 0.30 | 1.20 | 6.30 |
| Script, loop on 1 tab | 0.59 | 4.61 | 25.02 |
| Script, 4 tabs with `threading.Thread` | 0.65 | 4.66 | 25.05 |
| Script, `browser.parallel` on 4 tabs | 0.19 | 1.18 | 6.28 |

An earlier run of 24 navigations had the same shape (2000 ms: 51.1 s with threads, 13.2 s with
`browser.parallel`), and Playwright's Firefox took 51.0 s on one page and 12.3 s on four.

TravelMap, 12 navigations:

| Case | Total s | s per page |
| --- | ---: | ---: |
| HTTP client, one at a time | 6.4 | 0.53 |
| HTTP client, 4 at a time | 10.5 | 0.88 |
| Script, loop on 1 tab | 23.8 | 1.98 |
| Script, 4 tabs with `threading.Thread` | 24.3 | 2.03 |
| Script, `browser.parallel` on 4 tabs | 24.0 | 2.00 |

The HTTP rows were measured after that run, on a less busy host; at the start of the run the HTTP
client had taken 4.3 s per page.

One navigation on one tab, medians in ms. The page's timings are its Navigation Timing from the
navigation's start; "navigate" is the call as the caller sees it:

| Page | First byte | DOMContentLoaded | Load event | Navigate | Without the snapshot |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixture, 0 ms | 1 | 32 | 33 | 43 | 38 |
| Fixture, 300 ms | 312 | 356 | 360 | 389 | 372 |
| Fixture, 2000 ms | 2013 | 2059 | 2062 | 2087 | 2079 |
| TravelMap | 570–590 | 630–640 | not yet, 17 of 20 | 2170–2290 | 1630–1640 |

The bridge audit's time for each navigation was within 3 ms of the caller's.

**Results.**

- **Across tabs, only a script's threads are serialized.** Four direct `/api/navigate` requests on
  four tabs ran together: `/api/scheduler` showed 4 tab scopes active at once and none queued, and
  4 tabs took a quarter of the time of 1. In `browser_run_python` a script's browser calls run one
  at a time (#647): with four threads each navigate call took about four times its bridge time
  (8355 ms in the script, 2084 ms in the bridge at 2000 ms), and the navigations' summed bridge time
  equalled the run's total. `browser.parallel` on four tabs ran as fast as direct requests.
- **On TravelMap, the site is the bottleneck.** Its home page loads all 10,300 listings and filters
  them in Python on every request, so concurrent requests share one interpreter and answer no
  sooner: four at a time took longer than one at a time. `browser.parallel` on four tabs was no
  faster than one tab there, while it was four times as fast on the fixture.
- **Background tabs load at full speed, but their page timers are slowed.** Agent tabs are hidden
  (`visibilityState` `hidden`); there a navigate ended 10–30 ms after the load event, and four of
  them loaded in a quarter of one tab's time. The fixture's 50 ms render
  timer fired 1000 ms after the load event in a hidden tab and 52 ms after it in the active tab
  (Firefox's minimum timer delay in background tabs). A client-rendered page can thus need about a
  second more before `tab.wait_for(text=...)` or `content=True` holds.
- **Kitsune's fixed cost per navigate is 10–30 ms after the load event** on the fixture, of which
  5–17 ms is the post-navigate snapshot. Over the HTTP client's time for the same document a
  navigate adds 40–80 ms, which includes the browser parsing the page and running its script.
- **What a script may not need: on TravelMap a navigate took 1.6 s more than the first byte.** The
  page's load event waits for 63 large images; navigate stops waiting about 500 ms after the page's
  DOM is parsed, with `load_pending` (#601), which with its 200 ms polling ended about 1 s after
  DOMContentLoaded. The post-navigate snapshot of the 300 KB page took another 0.55–0.65 s. A
  script that reads the page with `tab.text()` or `tab.query()` uses neither.

Not reproduced: the Codespace and its SSH port forward, where the original ~3 s per page came
from. The local TravelMap answered in 0.5 s per page and a navigate took about 2 s; a slower host
would add to the server's part of that, not to Kitsune's.

## Fixed cost in tokens (2026-12-03)

`tools/list` and the `initialize` instructions are resent with every request. In the 2026-12-02
local-fixture run Kitsune `71e7cd0` and `dh1011/firefox-mcp` both passed 12/12, and Kitsune used 47%
more input, most of it this fixed cost
([#698](https://github.com/junyeong-nero/kitsune/issues/698)).

**Method.** [`scripts/count_tool_tokens.py`](https://github.com/junyeong-nero/kitsune/blob/main/scripts/count_tool_tokens.py)
imports the server once per surface and counts with Anthropic's `count_tokens` API, model
`claude-opus-5-5`: a one-word request with the definitions minus the same request without them,
the tools as `tools`, the instructions as system text (the method of kitsune-benchmark's
`scripts/mcp_tools_cost.py`). Totals include the 314-token tool-use preamble that one empty tool
adds; per-tool figures are net of it, so they do not add up to the total exactly. The 71e7cd0
column reproduces #698's figures.

```bash
ANTHROPIC_API_KEY=... uv run python scripts/count_tool_tokens.py   # or ANTHROPIC_AUTH_TOKEN (OAuth)
```

| Code-first part | `71e7cd0` | `e23efea` (#704) | `28fc2e6` (#709) | `223b7ba` (#710) |
| --- | ---: | ---: | ---: | ---: |
| `browser_run_python` | 857 | 871 | 871 | 873 |
| `browser_take_screenshot` | 247 | 275 | 275 | — |
| `browser_tabs` | 217 | 225 | 225 | 150 |
| `browser_resume` | 228 | — | — | — |
| `browser_tools_call` | 188 | — | — | — |
| `browser_ask_user` | 185 | — | — | — |
| `browser_recover` | — | 511 | 511, on demand | 511, on demand |
| `initialize` instructions | 201 | 142 | 142 | 135 |
| **Total at session start** | **2,577** | **2,422** | **1,883** | **1,500** |
| Total after a `needs_user` stop | 2,577 | 2,422 | 2,422 | 2,039 |
| Legacy surface (`KITSUNE_SCRIPTING=0`) | 8,187 | 8,211 | 8,211 | 8,211 |

- #704 made `browser_resume`, `browser_tools_call` and `browser_ask_user` (601 tokens) the actions
  of one tool, `browser_recover` (511). `browser_take_screenshot` and `browser_tabs` had grown by
  36 with `tab_id` (#700) and what `browser_tabs new` returns (#701).
- #709 lists `browser_recover` only once a session needs it: −539 at session start.
- #710 moved screenshots and tab management into scripts: `browser_take_screenshot` left the list
  and `browser_tabs` lists only the handoff request.
- At session start the fixed cost is 1,500 tokens, 42% less than at `71e7cd0`; `dh1011/firefox-mcp`
  costs 904. On WebArena-Pro, total input at `571ca21` fell only 4% from `71e7cd0`
  ([above](#webarena-pro-four-firefox-mcp-servers-13-tasks-2026-12-03)), because calls rose from
  96 to 105.

## Earlier results

### WebArena-Pro four-way, 26 tasks (2026-11-20)

Aside, EgoLite, Playwright MCP and Kitsune on 26 tasks (19 test, 7 dev) from
[WebArena-Pro](https://arxiv.org/abs/2611.17955) (NeurIPS 2026 E&D): multi-step work on 8 self-hosted apps, such as
booking the cheapest weekend trip, registering for a course that fits a schedule or replying to every unread email.
Two agents, Claude Code (`claude-opus-5-5`) and Codex (`gpt-6.1-sol`), one attempt per task: 208 attempts with a
600 s budget each. An attempt passes only with a full score from the task's backend-state and answer checks.

Kitsune's Claude Code row is v0.8.3: its 26 attempts were run again alone on 2026-11-25, on the same model, tasks,
sites and grading, with an API key instead of a subscription. The other seven rows are from 2026-11-20, when Kitsune
itself measured 13/26, 283k input and 14.0 tool calls per attempt under Claude Code. Kitsune's Codex row is that
earlier build. The v0.8.3 run used commit `0a8ada9`; the release adds only the `kitsune setup` command on top, with
no change to the server, tools or extension.

![Four-way benchmark, 26 WebArena-Pro tasks, 208 attempts. Passed, Claude Code / Codex: Kitsune 13/26 and 12/26; Playwright MCP 13/26 and 12/26; Aside 12/26 and 12/26; EgoLite 12/26 and 12/26. Mean input tokens per attempt: Kitsune 201k / 414k; Aside 463k / 512k; EgoLite 360k / 622k; Playwright MCP 660k / 809k. Mean tool calls: Kitsune 12.1 / 15.8; Aside 16.1 / 15.6; EgoLite 12.8 / 17.5; Playwright MCP 29.8 / 35.1.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro.svg)

| Arm | Passed (Claude / Codex) | Mean score | Tool calls / attempt | Input / attempt, incl. cache | Median s |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Kitsune** | 13/26 / 12/26 | 0.64 / 0.57 | **12.1** / 15.8 | **201k / 414k** | 45.5† / 70.3 |
| Playwright MCP | 13/26 / 12/26 | 0.64 / 0.57 | 29.8 / 35.1 | 660k / 809k | **59.9** / 64.0 |
| Aside (CLI REPL) | 12/26 / 12/26 | 0.61 / 0.57 | 16.1 / **15.6** | 463k / 512k | 67.7 / **58.6** |
| EgoLite (CLI) | 12/26 / 12/26 | 0.61 / 0.59 | 12.8 / 17.5 | 360k / 622k | 63.9 / 68.5 |

† Measured on another day and with API-key billing, so this time is not compared with the other arms'. On
2026-11-20 Kitsune's median was 59.9 s.

By split: of the 19 test tasks, Kitsune and Playwright MCP passed 7 under Claude Code and Aside and EgoLite 6; every
arm passed 6 under Codex. Every arm passed 6 of the 7 dev tasks under both agents.

Totals on the 12 tasks every arm passed under each agent. They are not the same 12 under both. The percentages are
ratios of those totals to Playwright MCP's, not reductions:

| Arm | Input, incl. cache (Claude / Codex) | vs Playwright MCP | Tool calls (Claude / Codex) |
| --- | ---: | ---: | ---: |
| **Kitsune** | **1.10M / 2.76M** | 40% / 87% | **90** / 135 |
| Aside (CLI REPL) | 2.76M / 3.13M | 99% / 98% | 140 / **128** |
| EgoLite (CLI) | 2.14M / 3.74M | 77% / 117% | 94 / 133 |
| Playwright MCP | 2.78M / 3.19M | 100% / 100% | 201 / 258 |

- **Success was tied.** Under each agent all four arms passed the same 12 tasks. Under Claude Code, Kitsune and
  Playwright MCP passed one more: its answer check needs the flight number, which their answers included and the
  Aside and EgoLite answers left out.
- **Input:** Kitsune used the least under both agents, but by how much depends on the agent and on which attempts
  count. Per attempt it used 31% of Playwright MCP's input under Claude Code and 51% under Codex. On the tasks every
  arm passed, where a short failed attempt cannot look cheap, it used 40% and 87%. From the 2026-11-20 build to
  v0.8.3, Kitsune's input under Claude Code fell on the tasks it failed and stayed the same on the tasks it passed.
- **Tool calls:** about half of Playwright MCP's under both agents. Per attempt Kitsune made the fewest under Claude
  Code and Aside under Codex.
- **Time:** no consistent difference. Under Codex, Kitsune had the highest median.
- **Kitsune's problems on 2026-11-20:** navigation to image-heavy pages timed out 7 times under Claude Code and 3 times under
  Codex, which stopped the script that made it ([#561](https://github.com/junyeong-nero/kitsune/issues/561)). Under
  Codex, 9 scripts ran into the 16 KB output limit. In one Claude Code task the agent asked which posts to save
  instead of saving them.

Limits:

- One attempt per task and agent; a one-task difference is within noise.
- Kitsune's Claude Code row is from a later day and build than the rows it is compared with, and was billed through
  an API key, not a subscription. The model, tasks, sites and grading are the same.
- Grading has no LLM judge or UI evidence, so a rubric the backend check cannot prove fails. It is stricter than the
  paper's grading, and these scores are not comparable to its 62.3%. Of the tasks no arm passed, the failing rubric
  fell through to that judge in 11 of 13 under Claude Code and 12 of 14 under Codex.
- Browser environments differ: Aside and EgoLite drove the operator's profiles; Playwright MCP and Kitsune ran an
  isolated headless Firefox.
- The sites ran in a GitHub codespace over forwarded ports.
- For CLI arms one tool call is one script that can batch actions. Input counts are usage counters, not billed cost.
- Four Claude Code attempts, one task that timed out in every arm, have no usage receipt. Their token use is unknown,
  not zero, so Claude Code's input means and totals cover 25 attempts per arm.

Source: the [kitsune-benchmark report](https://github.com/junyeong-nero/kitsune-benchmark/blob/b9e1fa8/docs/results/2026-11-20-webarena-pro-four-way.md)
and its [per-attempt CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/b9e1fa8/docs/results/2026-11-20-webarena-pro-four-way.csv),
which has every attempt's status, score, time, tool calls, tool errors and token counts. Kitsune's Claude Code row:
the [v0.8.3 check](https://github.com/junyeong-nero/kitsune-benchmark/blob/480b818/docs/results/2026-11-25-kitsune-main-0a8ada9-claude-api.md)
and its [CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/480b818/docs/results/2026-11-25-kitsune-main-0a8ada9-claude-api.csv).

### Four-way, 12 tasks (2026-11-19)

Aside, EgoLite, Playwright MCP and Kitsune on 12 original local web tasks (forms, pagination, a native
`confirm()` dialog, delayed content, shadow DOM, an iframe, a wizard) under two agents: Claude Code
(`claude-opus-5-5`) and Codex (`gpt-6.1-sol`). One attempt per task, 96 attempts. An attempt passes only if
the fixture server received exactly one correct submission.

![Four-way benchmark, 12 local tasks, 96 attempts. Passed, Claude Code / Codex: Kitsune 11/12 and 10/12; Aside 12/12 and 12/12; EgoLite 12/12 and 11/12; Playwright MCP 12/12 and 10/12. Mean input tokens per attempt: Kitsune 31k / 66k; Aside 53k / 79k; EgoLite 71k / 76k; Playwright MCP 65k / 93k. Mean tool calls: Kitsune 3.2 / 2.9; Aside 4.7 / 4.8; EgoLite 4.0 / 3.5; Playwright MCP 7.1 / 5.9.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-four-way.svg)

| Arm | Passed (Claude / Codex) | Tool calls / attempt | Input / attempt, incl. cache | Median s |
| --- | ---: | ---: | ---: | ---: |
| **Kitsune** | 11/12 / 10/12 | **3.2 / 2.9** | **31k / 66k** | **15.6** / 24.1 |
| Aside (CLI REPL) | 12/12 / 12/12 | 4.7 / 4.8 | 53k / 79k | 24.3 / 35.5 |
| EgoLite (CLI) | 12/12 / 11/12 | 4.0 / 3.5 | 71k / 76k | 17.0 / **22.9** |
| Playwright MCP | 12/12 / 10/12 | 7.1 / 5.9 | 65k / 93k | 17.6 / 32.4 |

- **Cost:** Kitsune made the fewest tool calls and used the least input under both agents. Under Claude Code it
  used 47% of Playwright MCP's input at 79% of its cost. The order holds on the tasks every arm solved.
- **Kitsune's miss:** the native `confirm()` task, under both agents. The open dialog blocked the click until it
  timed out, and `browser_handle_dialog` set a policy for later dialogs instead of accepting the open one.
- **Other tools:** EgoLite snapshots do not show checkbox state, so Codex saved the wrong preferences. Aside's
  one-shot REPL calls lose snapshot refs (22 `RefStaleError`s). Playwright MCP had no tool errors; its two Codex
  misses were Codex stalls.

Limits:

- One attempt per task and agent; a one-task difference is within noise.
- Playwright MCP ran an isolated headless Firefox; the other three drove the operator's browser.
- For CLI arms one tool call is one script that can batch actions. Input tokens are not billed cost.
- The tasks are small and deterministic: no long navigation, real logins or visual reasoning.

Source: [kitsune-benchmark report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-11-19-four-way-12-task.md).

### Before 2026-11-19

- **Four-way comparison (2026-11-13):** 23 conditions × 2 repeats under Codex `gpt-6.1-sol`; every arm
  completed 46/46. Six-tool Kitsune used 2.9% less input than 14-tool Kitsune, 3.3% less than Aside and 26.3%
  less than EgoLite, but its adjusted elapsed time was 4.8% and 6.6% higher than 14-tool Kitsune and Aside.
  Aside used less input in 36/46 paired cells.
- **Five-way MiniWoB (2026-11-12):** on 13 shared successful cells, Kitsune's then-default
  14 tools used 34.1% less input than Playwright MCP, but 12.4% more than ego lite and 42.6% more
  than Aside ([report](https://github.com/junyeong-nero/kitsune-benchmark/blob/4de2f72/docs/results/2026-11-12-five-way-main-79eb955.md)).
- **v0.7.2 vs Playwright MCP:** Kitsune kept the user's tab in front in 28/28 tasks (Playwright
  MCP 2/28), cost 0.56–0.97× on tasks both solved, and solved 96/98 tasks (Playwright MCP 98/98)
  ([report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-11-04-opus-subscription-v0.7.2.md)).

All reports: [kitsune-benchmark](https://github.com/junyeong-nero/kitsune-benchmark/tree/main/docs/results).

## How is it different?

| If you want to… | Consider |
| --- | --- |
| Hand tasks to an agent in the Firefox-family browser you use, with background tabs and approvals | **Kitsune** |
| Debug or profile pages in Firefox | [Firefox DevTools MCP](https://github.com/mozilla/firefox-devtools-mcp) |
| Test across Chromium, Firefox and WebKit in browsers it launches | [Playwright MCP](https://github.com/microsoft/playwright-mcp) |
| Drive the Chrome you already use | A Chromium extension MCP such as [Browser MCP](https://github.com/BrowserMCP/mcp) |
