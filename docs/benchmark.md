# Benchmark and comparison

## Summary: How Kitsune compares

| If you want to… | Best fit |
| --- | --- |
| Delegate browser tasks in the Firefox-family browser you already use, with background tabs and approvals | **Kitsune** |
| Debug or profile pages in Firefox | [Firefox DevTools MCP](https://github.com/mozilla/firefox-devtools-mcp) |
| Run cross-browser tests (Chromium, Firefox, WebKit) in isolated browsers | [Playwright MCP](https://github.com/microsoft/playwright-mcp) |
| Automate the Chrome window you already use | A Chromium extension MCP such as [Browser MCP](https://github.com/BrowserMCP/mcp) |

---

## Latest: WebArena-Pro, 6 tools, 18 tasks on 16 sites (Pi / Neon high, 2026-12-21)

Six tools—**Kitsune `main (8f8841e)`**, [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp)
`1.16.0` (Chrome `160`), [Playwright MCP](https://github.com/microsoft/playwright-mcp) `0.0.87`,
[`mozilla/firefox-mcp`](https://github.com/mozilla/firefox-mcp) `0.11.2`, **Aside** `2.26.1213`, and **EgoLite**
`0.6.5.39`—ran the 18-task WebArena-Pro matrix on `pi 1.10.0` with `google/antigravity-gemini-4-neon:high` (one attempt
per task, 600 s budget, 108 total attempts across two same-day runs on 2026-12-21).

![WebArena-Pro, 18 tasks on 16 sites, Pi + antigravity-gemini-4-neon:high, 2026-12-21. MCP servers: Kitsune main (8f8841e) 10/18 (0 TO), 415k mean input and 20.4 calls; Chrome DevTools MCP 9/18 (1 TO), 2,582k, 43.2; Playwright MCP 8/18 (2 TO), 2,358k, 54.5; mozilla/firefox-mcp 6/18 (8 TO), 1,965k, 71.8. Agentic browsers: Aside 8/17 (0 TO), 674k, 20.8; EgoLite 9/18 (1 TO), 891k, 20.1.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-pi-neon-high.svg)

| Tool | Passed (Neon `med → high`) | Timeouts | Mean calls | Tool errors | Mean input | Input / call | Input on 17 common tasks |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Kitsune** `main (8f8841e)` | 10/18 → **10/18** | **0** | 20.4 | 33 (9.0%) | **415k** | **20.3k** | **7,351k (1.00×)** |
| EgoLite `0.6.5.39` | 10/18 → 9/18 | 1 | **20.1** | 50 (13.8%) | 891k | 44.3k | 15,464k (2.10×) |
| Chrome DevTools MCP `1.16.0` | 9/18 → 9/18 | 1 | 43.2 | **7 (0.9%)** | 2,582k | 59.7k | 45,436k (6.18×) |
| Aside `2.26.1213` | 8/17 → 8/17 | **0** | 20.8 | 27 (7.6%) | 674k | 32.4k | 11,454k (1.56×) |
| Playwright MCP `0.0.87` | 9/18 → 8/18 | 2 | 54.5 | 22 (2.2%) | 2,358k | 43.3k | 41,957k (5.71×) |
| `mozilla/firefox-mcp` `0.11.2` | 7/18 → 6/18 | 8 | 71.8 | 34 (2.6%) | 1,965k | 27.4k | 34,258k (4.66×) |

### Key findings

- **Kitsune `main (8f8841e)` led on every primary metric under Neon `high`:** **10/18 passed** with **0 timeouts**
  (alone in first), lowest cache-inclusive input (**415k/attempt**, **1,067k** uncached), and fastest median agent time
  (**177.0 s**).
- **Cache-inclusive input split held:** Code-execution arms averaged **20.1–20.8 calls** and **415k–891k**
  cache-inclusive input (`input + cacheWrite + cacheRead`, not billed dollar cost). The other three MCP servers acted
  strictly single-action (Playwright MCP made **0** `browser_run_code_unsafe` calls) and used **4.66×–6.18×** Kitsune's
  input on the 17 common tasks (**4.71×–6.82×** on the 5 tasks every arm passed; `mozilla` is a lower bound due to 8
  timeouts). Tool calls are not equivalent units of work across execution modes.
- **Effect of thinking `medium → high`:** Raising thinking to `high` increased tool calls (1.16×–1.49×), cache-inclusive
  input (1.61×–2.29× on non-heavily-truncated arms), output (1.36×–2.11×, ~1.58× more `reasoningTokens`/turn), and
  pushed total timeouts across the matrix from **5 → 12** under the 600 s budget. Only Kitsune (`10/18`, 0 TO) and
  Aside (`8/17`, 0 TO) avoided timeouts.
- **Policy compliance:** Automated transcript auditing flagged **0/107** graded cells across all six arms.

??? note "Methodology, setup, and limitations"
    - **Same 18-task matrix & exclusions:** `wap-057` (`firefly`) and `wap-171` (`nextcloud`) excluded on arm64 Colima;
      Aside ran 17 tasks (`wap-227` sign-in failed twice on the shared `localhost` cookie).
    - **Accounting:** Input tokens are cache-inclusive provider usage counters, not billed dollar cost. Timed-out cells
      (EgoLite 1, Chrome DevTools 1, Playwright 2, `mozilla` 8) include Pi `partial_stream` tokens up to the 600 s
      cutoff (lower bound); excluding them: EgoLite 831k (17 cells), Chrome DevTools 2,401k (17), Playwright 2,083k
      (16), `mozilla` 800k (10). Grading uses backend state and exact answers (no LLM judge).
    - **Full report & CSV:** [2026-12-21 six-arm report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-21-webarena-pro-six-arm-pi-neon-high.md) · [CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-21-webarena-pro-six-arm-pi-neon-high.csv).

---

## WebArena-Pro, 6 tools, 18 tasks on 16 sites (Pi / Opus, 2026-12-16)

The Neon matrix below was run again with the same six tools, pins, and tasks on
`claude-pro-max-native/claude-opus-5-5`. The run used `pi 1.10.0` with thinking `medium`, one attempt per task, a 600 s
budget, and 108 attempts in one run on 2026-12-15–16. The question was whether the Neon pattern holds on another model.

![WebArena-Pro, 18 tasks on 16 sites, Pi + claude-opus-5-5, 2026-12-16. MCP servers: Kitsune 10/18, 222k input tokens and 14.8 tool calls per attempt; Chrome DevTools MCP 10/18, 975k, 42.7; Playwright MCP 10/18, 952k, 37.1; mozilla/firefox-mcp 9/18, 3,417k, 114.6. Agentic browsers: Aside 8/17, 234k, 12.8; EgoLite 9/18, 325k, 14.2.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-pi-opus.svg)

| Tool | Passed (Neon → Opus) | Timeouts | Mean calls | Tool errors | Mean input | Input / call | Input on 17 common tasks |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Kitsune** `851b0d4` (`0.9.1`) | 10/18 → **10/18** | **0** | 14.8 | 18 (6.8%) | **222k** | **15.1k** | **3,933k (1.00×)** |
| Chrome DevTools MCP `1.16.0` | 9/18 → **10/18** | **0** | 42.7 | 43 (5.6%) | 975k | 22.8k | 17,060k (4.34×) |
| Playwright MCP `0.0.87` | 9/18 → **10/18** | 1 | 37.1 | 37 (5.5%) | 952k | 25.7k | 16,386k (4.17×) |
| EgoLite `0.6.4.33` | 10/18 → 9/18 | 1 | 14.2 | 24 (9.4%) | 325k | 22.9k | 5,717k (1.45×) |
| `mozilla/firefox-mcp` `0.11.2` | 7/18 → 9/18 | 1 | 114.6 | 261 (12.7%) | 3,417k | 29.8k | 60,236k (15.32×) |
| Aside `2.26.1213` | 8/17 → 8/17 | **0** | **12.8** | 22 (10.1%) | 234k | 18.2k | 3,974k (1.01×) |

### Key findings

- **The cost split held across models:**
  - Code-execution arms averaged **12.8–14.8 calls** and **222k–325k** input per attempt.
  - Single-action MCP servers averaged **37.1–114.6 calls** and **952k–3,417k** input.
  - On the 17 common tasks, Kitsune used the least input: Aside **1.01×**, EgoLite **1.45×**, Playwright MCP
    **4.17×**, Chrome DevTools MCP **4.34×**, `mozilla/firefox-mcp` **15.32×**.
  - On the 5 tasks every tool passed on both models, Kitsune used **267k**: Aside 1.61×, EgoLite 2.15×, Chrome
    DevTools MCP 3.54×, Playwright MCP 3.82×, `mozilla` 6.37×.
- **Pass rates converged:** 16 of 18 tasks passed or failed on every tool (13 on Neon). Kitsune passed the same 10 tasks
  on both models, with 0 timeouts.
- **Penpot (`wap-204`) separated the models, not the tools:** five tools passed it on Opus. `mozilla/firefox-mcp` timed
  out at 0.67 after 370 calls; on Neon only Kitsune and Playwright MCP passed. `wap-193` (Notion), EgoLite's only
  exclusive pass on Neon, failed on every tool.
- **`mozilla/firefox-mcp` gained passes at a large cost:** it passed 7/18 → 9/18, but its calls went from 62.1 to
  114.6 per attempt and its tool errors from 47 to 261.

??? note "Methodology, setup, and limitations"
    - **Same conditions as the Neon run below:** tools and pins, the browsers, the local Colima site host, and the
      `wap-057`/`wap-171` exclusions. Aside again ran 17 tasks because sign-in on `wap-227` failed.
    - **Model access:** `claude-pro-max-native/claude-opus-5-5` (Claude subscription) through the `pi-claude` provider
      extension.
    - **Accounting:** Input tokens include cache reads and are provider usage counters, not billed cost.
      - Timed-out cells (EgoLite, Playwright and `mozilla`, one each) include Pi `partial_stream` tokens up to the
        600 s cutoff, as a lower bound.
      - Excluding them: `mozilla` 2,942k, Playwright 955k, EgoLite 314k per attempt.
      - Grading uses no LLM judge.
    - **Full report & CSV:** [2026-12-16 six-arm report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-16-webarena-pro-six-arm-pi-opus.md) · [CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-16-webarena-pro-six-arm-pi-opus.csv).

---

## WebArena-Pro, 6 tools, 18 tasks on 16 sites (Pi / Neon, 2026-12-14–15)

Six tools—**Kitsune `0.9.1`**, [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) `1.16.0`,
[Playwright MCP](https://github.com/microsoft/playwright-mcp) `0.0.87`,
[`mozilla/firefox-mcp`](https://github.com/mozilla/firefox-mcp) `0.11.2`, **Aside** `2.26.1213`, and
**EgoLite** `0.6.4.33`—ran 18 [WebArena-Pro](https://arxiv.org/abs/2611.17955) tasks across 16 sites on the
Pi harness (`pi 1.10.0`, `google/antigravity-gemini-4-neon`, one attempt per task, 600 s budget, 108 total
attempts across 2026-12-14 and 2026-12-15). Passing requires a full score from backend-state and exact-answer checks.

![WebArena-Pro, 18 tasks on 16 sites, Pi + antigravity-gemini-4-neon, 2026-12-14–15. MCP servers: Kitsune 10/18, 215k input tokens and 17.0 tool calls per attempt; Chrome DevTools MCP 9/18, 1,428k, 33.6; Playwright MCP 9/18, 1,460k, 44.1; mozilla/firefox-mcp 7/18, 1,501k, 62.1. Agentic browsers: Aside 8/17, 294k, 13.9; EgoLite 10/18, 547k, 17.4.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-pi-neon.svg)

| Tool | Passed | Timeouts | Mean calls | Tool errors | Mean input | Input / call | Input on 17 common tasks |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Kitsune** `851b0d4` (`0.9.1`) | **10/18** | **0** | 17.0 | 22 (7.2%) | **215k** | **12.6k** | **3,795k (1.00×)** |
| EgoLite `0.6.4.33` | **10/18** | **0** | 17.4 | 38 (12.1%) | 547k | 31.5k | 9,640k (2.54×) |
| Aside `2.26.1213` | 8/17 | **0** | **13.9** | 19 (8.0%) | 294k | 21.1k | 4,996k (1.32×) |
| Chrome DevTools MCP `1.16.0` | 9/18 | **0** | 33.6 | **6 (1.0%)** | 1,428k | 42.5k | 24,771k (6.53×) |
| Playwright MCP `0.0.87` | 9/18 | 1 | 44.1 | 13 (1.6%) | 1,460k | 33.1k | 25,853k (6.81×) |
| `mozilla/firefox-mcp` `0.11.2` | 7/18 | 4 | 62.1 | 47 (4.2%) | 1,501k | 24.2k | 26,000k (6.85×) |

### Key findings

- **Tied for first on pass rate with the lowest token cost:** Kitsune (`10/18`) and EgoLite (`10/18`) led with 0 timeouts. Across the 17 tasks every arm ran (`wap-227` excluded), Kitsune used **3,795k** total input (**12.9k/call**): **1.32×** less than Aside, **2.54×** less than EgoLite, **6.53×** less than Chrome DevTools MCP, **6.81×** less than Playwright MCP, and **6.85×** less than `mozilla/firefox-mcp`. On the 5 tasks every arm passed, Kitsune used **372k** vs. 436k (Aside), 697k (EgoLite), 1,222k (Chrome DevTools), 1,602k (`mozilla`), and 1,899k (Playwright).
- **Code execution vs. single-action MCP:** Code-execution arms averaged **13.9–17.4 calls/task**; single-action MCP servers averaged **33.6–62.1 calls/task**. Chrome DevTools MCP had the lowest tool-error rate (**1.0%**) and 0 timeouts, but large page snapshots pushed its cost per call to **42.5k** (3.4× Kitsune's 12.6k).
- **Penpot canvas (`wap-204`) now passes:** Only **Kitsune** (26 calls, 465k) and **Playwright MCP** (79 calls, 3,434k) passed `wap-204`, with Kitsune using **7.4× less input**—reversing Kitsune `0.9.0`'s 0-score on 2026-12-04. Only **EgoLite** (31 calls, 1,405k) passed `wap-193` (Notion).
- **Cross-model comparison (Kitsune on Pi/Neon vs. Claude Code/Opus):** On the same 18 tasks, Kitsune `0.9.1` on Pi/Neon passed **10/18** (0 timeouts) vs. Kitsune `0.9.0` on Claude Code/Opus at **9/18** (1 timeout on `wap-247`), with 7.3% lower total input on the 17 tasks with receipts on both ([comparison report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-14-kitsune-0.9.1-pi-neon.md)).

??? note "Methodology, setup, and limitations"
    - **Task set & exclusions:** 18 of the 20 stratified WebArena-Pro tasks on 16 sites. `wap-057` (`firefly`) and `wap-171` (`nextcloud`) were excluded for every arm because their `linux/amd64` PHP runtimes crash with `Segmentation fault (11)` under Colima/Rosetta on the Apple Silicon site host.
    - **Browsers:** MCP servers ran isolated headless browsers (fresh profile per attempt: Playwright Firefox for Kitsune, Playwright MCP, and `mozilla/firefox-mcp`; Google Chrome `159` over `--browserUrl` with CDP pre-login for Chrome DevTools MCP). Aside and EgoLite ran in their own Chromium apps on an existing profile; Aside ran 17 tasks because a shared `localhost` cookie blocked sign-in on `wap-227`.
    - **Timeout & token accounting:** Input tokens include cache reads and are provider usage counters, not billed cost. Timed-out cells (Playwright 1, `mozilla` 4) include Pi `partial_stream` tokens up to the 600 s cutoff (lower bound); excluding timed-out cells gives Playwright 1,220k (17 cells) and `mozilla` 1,168k (14 cells). Grading uses no LLM judge.
    - **Full reports & CSVs:** [2026-12-15 six-arm report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-15-webarena-pro-six-arm-pi-neon.md) · [five-arm CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-15-webarena-pro-five-arm-pi-neon.csv) · [Kitsune CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-14-kitsune-0.9.1-pi-neon.csv).

---

## WebArena-Pro, 6 tools, 20 tasks on 18 sites (Claude Code, 2026-12-04)

Six tools—**Kitsune**, [`dh1011/firefox-mcp`](https://github.com/dh1011/firefox-mcp),
[Playwright MCP](https://github.com/microsoft/playwright-mcp),
[`mozilla/firefox-mcp`](https://github.com/mozilla/firefox-mcp), **Aside**, and **EgoLite**—ran 20
[WebArena-Pro](https://arxiv.org/abs/2611.17955) tasks across 18 sites under Claude Code
(`claude-opus-5-5`, one attempt per task, 600 s budget, 120 total attempts). Passing requires a full
score from backend-state and answer checks.

![WebArena-Pro, 20 tasks on 18 sites, Claude Code, 2026-12-04. MCP servers: Kitsune 10/20, 209k input tokens and 13.4 tool calls per attempt; Playwright MCP 10/20, 649k, 37.3; mozilla/firefox-mcp 11/20, 1,421k, 76.4. Agentic browsers, the same run: Aside 9/19, 319k, 14.9; EgoLite 12/20, 532k, 17.8.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-20.svg)

*The chart shows five tools; `dh1011/firefox-mcp` is included in the table below. Input/call chart
averages exclude `wap-247` because four tools timed out on it (producing no usage record). Kitsune was
corrected from 11/20 to 10/20 on 2026-12-10 after fixing a `wap-079` grading defect
([kitsune-benchmark#170](https://github.com/junyeong-nero/kitsune-benchmark/issues/170)).*

| Tool | Passed | Mean calls | Tool errors | Input on the 9 tasks every tool passed |
| --- | ---: | ---: | ---: | ---: |
| EgoLite `0.6.4` | **12/20** | 17.9 | 41 | 4,368k |
| `mozilla/firefox-mcp` `a8e26ab` | 11/20 | 74.4 | 106 | 15,880k |
| **Kitsune** `1104bad` (`0.9.0`) | 10/20 | **13.7** | **23** | **1,427k** |
| `dh1011/firefox-mcp` `64212a5` | 10/20 | 17.5 | 57 | 2,218k |
| Playwright MCP `0.0.83` | 10/20 | 36.5 | 34 | 6,800k |
| Aside `1.26` | 9/19 | 14.6 | 57 | 2,678k |

### Key findings

- **Lowest token cost on shared passes:** Kitsune used **64%** of `dh1011`'s input, **53%** of Aside's, **33%** of EgoLite's, **21%** of Playwright MCP's, and **9%** of `mozilla/firefox-mcp`'s. *(Most of the gap to `dh1011` came from two file-management tasks in a single run, so treat that ordering as provisional.)*
- **Similar pass rates:** 17 of 20 tasks gave the exact same pass/fail outcome across every tool (9 passed by all, 8 failed by all—including two audio-content tasks no agent could hear and one 600 s timeout).
- **One clear capability gap in `0.9.0` (Penpot canvas):** Drawing a board, shapes, and text on Penpot's canvas separated the tools. `mozilla/firefox-mcp` and EgoLite passed (Playwright MCP and Aside scored 0.67); **Kitsune `0.9.0` and `dh1011` scored 0** because Penpot's canvas rejected synthetic pointer events. *(Resolved in `0.9.1` above.)*
- **One non-tool split:** On a Notion task (`wap-193`), all six built both tables and only EgoLite's table style was accepted.

??? note "Methodology, setup, and limitations"
    - **Task sampling:** 1–2 tasks per site across 18 of WebArena-Pro's 20 sites, drawn with a fixed seed from the 85 single-site tasks gradable without an LLM judge (no tool results used in selection).
    - **Browsers:** The four MCP servers ran headless Playwright Firefox on a fresh profile per attempt. Aside and EgoLite ran in their own Chromium apps on a shared existing profile (with a Korean UI on two sites); Aside ran 19 tasks because the harness could not sign it in for one task.
    - **Accounting:** One attempt per task. Input tokens include cache reads and are not billed cost. Grading has no LLM judge, so scores are not comparable to the WebArena-Pro paper.
    - **Full report:** Per-task breakdowns and run notes live in the [kitsune-benchmark report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-04-webarena-pro-six-arm-claude.md).

---

## WebArena-Pro: Four Firefox MCP servers, 13 tasks (2026-12-03)

Four Firefox MCP servers ran 13 multi-step WebArena-Pro tasks (e.g., course registration, email
replies) under Claude Code (`claude-opus-5-5`, 1 attempt per task, 600 s budget, headless Firefox
on pre-signed-in throwaway profiles).

![WebArena-Pro, 13 tasks, Claude Code. MCP servers, 2026-12-03: Kitsune 12/13, 86k input tokens and 8.1 tool calls per attempt; Playwright MCP 13/13, 239k, 16.4; mozilla/firefox-mcp 12/13, 411k, 32.8. Agentic browsers, the same 13 tasks from the 2026-11-20 run: Aside 12/13, 227k, 11.6; EgoLite 12/13, 176k, 7.8.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro-grouped.svg)

*The chart compares three MCP servers from 2026-12-03 against Aside and EgoLite on the same 13
tasks from the [2026-11-20 run](#webarena-pro-four-way-26-tasks-2026-11-20) (where Kitsune passed
13/13 with 100k input and 8.2 calls/attempt).*

| Server | Fixed tokens | Passed | Tool calls | Tool errors | Total input (incl. cache) | Median s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `dh1011/firefox-mcp` `64212a5` | **904** | 13/13 | **90** | 8 | **1,061k** | **29.3** |
| **Kitsune** `571ca21` (`0.9.0`) | 1,500 | 12/13 | 105 | **4** | 1,113k | 32.6 |
| Playwright MCP `0.0.83` | 6,796 | 13/13 | 213 | 7 | 3,112k | 30.9 |
| `mozilla/firefox-mcp` `a8e26ab` | 7,978 | 12/13 | 426 | 22 | 5,338k | 45.5 |

- **Pass rate was effectively tied:** Both misses (Kitsune and `mozilla`) were the same flight-number wording check where all four agents identified the right flight.
- **Small-surface servers cut tokens sharply:** Playwright MCP used **2.8×** Kitsune's input and `mozilla/firefox-mcp` used **4.8×** (16 and 33 calls/task vs. 7–8, each returning a snapshot).
- **Kitsune vs. `dh1011`:** Within run-to-run variance (~5% total difference; `dh1011` itself drifted 5% day-over-day with no code change). Kitsune had the fewest tool errors (4: ambiguous selector, ref passed to `tab.query`, stale ref, missing element).
- **Fixed cost drop:** Cutting Kitsune's fixed tool-definition cost from 2,577 to 1,500 tokens reduced total input by 4% on this run because call count rose from 96 to 105.

??? note "Limitations and source data"
    - One attempt per task; one-task pass differences and the Kitsune/`dh1011` ordering are within noise. Because every tool reliably solved 12/13 tasks, the benchmark later replaced this set with 33 new tasks ([kitsune-benchmark#164](https://github.com/junyeong-nero/kitsune-benchmark/pull/164)).
    - One `mozilla` attempt was rerun after a transient site HTTP 500 error (counting the original makes `mozilla` 11/13).
    - Sites ran in a GitHub Codespace over forwarded ports; grading uses no LLM judge; input counts are usage counters, not billed cost.
    - Source: [report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-03-webarena-pro-four-arm-claude.md) · [per-attempt CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-12-03-webarena-pro-four-arm-claude.csv).

---

## Deep dives

### Fixed cost in tokens (2026-12-03)

`tools/list` schemas and `initialize` instructions are re-sent on every model turn. Slimming
Kitsune's code-first surface reduced fixed overhead at session start by **42%** (from **2,577** to
**1,500** tokens vs. **8,211** on the legacy surface and **904** on `dh1011/firefox-mcp`):

| Surface component | `71e7cd0` | Consolidated `browser_recover` | On-demand `browser_recover` | Scripts handle tabs/screenshots (`223b7ba`) |
| --- | ---: | ---: | ---: | ---: |
| `browser_run_python` | 857 | 871 | 871 | 873 |
| `browser_take_screenshot` | 247 | 275 | 275 | — |
| `browser_tabs` | 217 | 225 | 225 | 150 |
| `browser_resume` / `tools_call` / `ask_user` | 601 | — | — | — |
| `browser_recover` | — | 511 | 511 *(on demand)* | 511 *(on demand)* |
| `initialize` instructions | 201 | 142 | 142 | 135 |
| **Total at session start** | **2,577** | **2,422** | **1,883** | **1,500** |
| Total after a `needs_user` stop | 2,577 | 2,422 | 2,422 | 2,039 |
| Legacy surface (`KITSUNE_SCRIPTING=0`) | 8,187 | 8,211 | 8,211 | 8,211 |

??? note "Measurement method"
    Counted via [`scripts/count_tool_tokens.py`](https://github.com/junyeong-nero/kitsune/blob/main/scripts/count_tool_tokens.py)
    using Anthropic's `count_tokens` API (`claude-opus-5-5`): a one-word request with tool definitions
    and instructions minus the same request without them. Totals include Anthropic's 314-token
    tool-use preamble (per-tool rows are net of that preamble, so they don't sum directly to the
    total).

    ```bash
    ANTHROPIC_API_KEY=... uv run python scripts/count_tool_tokens.py
    ```

### Screenshot preview costs (#802)

Measured on an isolated headless Zen `1.26b` instance via
[`scripts/screenshot_preview_cost.py`](https://github.com/junyeong-nero/kitsune/blob/main/scripts/screenshot_preview_cost.py)
through real `browser_run_python` MCP sessions across an 8-step canvas fixture (initial state, DOM-only
`aria-label` change, no-op read, 1-CSS-pixel dot change, visible shape draw, no-op read, undo back to
the initial state, and a forced fresh capture with `omit_unchanged=False`):

```bash
KITSUNE_E2E_BROWSER=/Applications/Zen.app/Contents/MacOS/zen \
  uv run python scripts/screenshot_preview_cost.py
```

| Arm | Dimensions | Sent / Omit | MCP wire chars | Wire saved | Est. tokens\* | Est. saved |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Full viewport (default) | 1128 × 752 | 8 / 0 | 690,952 | 0.0% | 9,324 | 0.0% |
| Full viewport (`omit_unchanged=True`) | 1128 × 752 | 5 / 3 | 431,675 | 37.5% | 6,219 | 33.3% |
| `target="#canvas"` (default) | 640 × 420 | 8 / 0 | 289,608 | 58.1% | 3,156 | 66.2% |
| `target="#canvas"` (`omit_unchanged=True`) | 640 × 420 | 5 / 3 | 180,934 | 73.8% | 2,382 | 74.5% |
| `target="#tile"` (default) | 96 × 64 | 8 / 0 | 3,760 | 99.5% | 351 | 96.2% |
| `target="#tile"` (`omit_unchanged=True`) | 96 × 64 | 4 / 4 | 4,024 | 99.4% | 715 | 92.3% |

\*Formula estimate (`ceil(w × h / 750)` with longest edge capped at 1568 px plus `ceil(json_chars / 4)`),
**not** billed API token usage. Pass `--count-tokens` with `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN`
for Anthropic `count_tokens` counts.

**Takeaways (and why defaults remain unchanged):**

- **Target crops dominate:** Cropping to `target="#canvas"` alone cut wire payload by **58.1%** and
  estimated tokens by **66.2%** across all 8 captures without omitting any image.
- **Consecutive repeats vs. returns to an earlier state:** Projecting the `wap-204` pattern (21 previews:
  17 unique + 4 repeats) with these captures yields **0.0%** savings if all 4 repeats are returns to an
  earlier state, **9.5% wire / 8.5% est. tokens** if 2 of 4 are consecutive, and **18.9% wire / 17.0%
  est. tokens** (~4,040 est. tokens out of 825,004 total input in that attempt) if all 4 are consecutive.
- **Tiny crops can cost more when omitted:** For `#tile` (96 × 64, ~9 est. image tokens), the ~440-char
  `preview_unchanged` JSON + hint costs more wire bytes and estimated tokens than sending the PNG itself.
- **Defaults stay off (`KITSUNE_OMIT_UNCHANGED_PREVIEWS=0`):** Opt-in suppression passed all scope and
  correctness checks (bytes contract, fresh `tab.snapshot()` after DOM-only changes, 1-CSS-pixel
  changes, return-to-previous, forced fresh capture, cross-client, cross-tab, same-URL reload, changed
  crop, and changed scale with identical PNG bytes), and should be benchmarked on live agent runs for
  actual token savings and task correctness before considering any default change.

### Navigation waits and independent reads (#797, #800)

One small loopback run on `83ac0e4`, headless Zen, temporary profile and bridge. Four calls per
row after warm-up; p95 is the maximum here. This is **not** a TravelMap measurement.

```bash
KITSUNE_E2E_BROWSER=/Applications/Zen.app/Contents/MacOS/zen \
  uv run --locked --python 3.13 python scripts/navigate_throughput.py --profile-waits --pages 4
uv run --locked --python 3.13 python -m unittest discover -s tests -p 'test_navigate*.py'
```

| Default `/api/navigate` | Wall p50/p95 ms | First byte / DOMContentLoaded / load p50 ms | Correct | Correct/s |
| --- | ---: | ---: | ---: | ---: |
| HTML only | 139/257 | 34/80/83 | 4/4 | 6.73 |
| + 350 ms image | 658/1,764 | 12/78/575 | 4/4 | 1.12 |
| + 1,200 ms image | 1,397/2,009 | 35/109/1,464 | 4/4 | 0.69 |
| Delayed `location.replace` | 3,237/5,912 | 773/1,256/2,175 | 3/4 | 0.20 |
| Same URL while image pending | 106/179 | 2/89/— | 1/4 | 2.38 |

No API errors, but **one missed redirect** (300 ms trigger, 750 ms final response) and **three
reload snapshots that didn't match the new document**. We check the final URL and a fresh server
marker in both snapshot and DOM. Page times are Navigation Timing for correct final documents;
eventual load checks are outside wall time and skipped before reloading. Correct/s uses summed call time.

The temporary extension timed the 1,200 ms case's first parsed poll at 413 ms and another 600 ms
until wait completion (medians; 500 ms grace, 200 ms poll interval). Audit minus extension time
was **about 5 ms** including transport, not a direct measure of bridge CPU. These clocks overlap.
Only after observing a full grace, a shadow text read at the first parsed poll for a new document
at the known final URL took 396 ms from wait start vs 1,010 ms for the wait in that run (medians).
It matched 4/4 slow and 4/4 replacement documents; no qualifying poll on reload (0/4 matching
snapshots in that repeat). This fixture-specific check **never ends the wait**.

In `browser_run_python`, serial vs `browser.parallel` pairs on new agent tabs read **6.87 vs 7.59**
correct pages/s (HTML) and **1.44 vs 2.03** (1,200 ms image), excluding tab setup/close. All four
per arm had the expected text, zero errors; 3 vs 4 slow loads were pending. Pairs added ~33 tokens
per four-page script (code + tool reply characters / 4, not model usage). Host load varied; these
samples don't establish a general speedup or justify parallelizing dependent steps.

### Navigate throughput: 1 tab vs. 4 tabs (2026-12-01)

**Key takeaway:** Inside `browser_run_python`, Python `threading.Thread` calls serialize through
one bridge queue—so 4 threads run no faster than 1 tab. Use **`browser.parallel`** to load multiple
tabs concurrently (achieving a full **4× speedup** whenever the target site itself isn't
single-threaded).

**12 navigations on a local SPA fixture (total seconds):**

| Method | 0 ms server | 300 ms server | 2,000 ms server |
| --- | ---: | ---: | ---: |
| Plain HTTP (`urllib`), sequential | 0.03 | 3.70 | 24.11 |
| Plain HTTP (`urllib`), 4 concurrent | 0.01 | 0.92 | 6.04 |
| Direct `/api/navigate`, 1 tab | 1.10 | 4.69 | 25.14 |
| Direct `/api/navigate`, 4 tabs (4 threads) | 0.30 | 1.20 | 6.30 |
| Script loop, 1 tab | 0.59 | 4.61 | 25.02 |
| Script with 4 `threading.Thread`s | 0.65 | 4.66 | 25.05 |
| Script with `browser.parallel` (4 tabs) | **0.19** | **1.18** | **6.28** |

**What else we measured:**

- **Low bridge overhead:** Kitsune adds only **10–30 ms** after a page's `load` event on the fixture (5–17 ms of which is the post-navigate snapshot).
- **Background-tab timer throttling:** Hidden agent tabs download and parse at full speed, but Firefox throttles background JS timers to ~1,000 ms (the fixture's 50 ms post-load render timer fired at 1,000 ms in a hidden tab vs. 52 ms in the active tab), so client-rendered SPAs may need ~1 s before `wait_for(content=True)` resolves.
- **Single-threaded target sites (TravelMap):** On WebArena-Pro's TravelMap (which filters 10,300 listings in Python per request and loads 63 full-size CDN images), concurrent HTTP requests slowed down (0.53 s/page sequential vs. 0.88 s/page at 4×), so `browser.parallel` matched 1-tab speed (~2.0 s/page). Waiting for `load` + taking a snapshot on the 300 KB page added ~1.6 s past first byte (~0.55–0.65 s for the snapshot alone).

??? note "Full TravelMap & single-navigation timing tables and reproduction script"
    Measured on main `059a16c` using headless Zen `1.25b` on Apple Silicon via
    [`scripts/navigate_throughput.py`](https://github.com/junyeong-nero/kitsune/blob/main/scripts/navigate_throughput.py):

    ```bash
    KITSUNE_E2E_BROWSER=/Applications/Zen.app/Contents/MacOS/zen \
      uv run python scripts/navigate_throughput.py --pages 12 [--url URL ...]
    ```

    **TravelMap, 12 navigations:**

    | Method | Total s | s / page |
    | --- | ---: | ---: |
    | HTTP client, sequential | 6.4 | 0.53 |
    | HTTP client, 4 concurrent | 10.5 | 0.88 |
    | Script loop, 1 tab | 23.8 | 1.98 |
    | Script, 4 `threading.Thread`s | 24.3 | 2.03 |
    | Script, `browser.parallel` (4 tabs) | 24.0 | 2.00 |

    **Single navigation medians (ms):**

    | Page | First byte | DOMContentLoaded | Load event | Navigate | Without snapshot |
    | --- | ---: | ---: | ---: | ---: | ---: |
    | Fixture, 0 ms | 1 | 32 | 33 | 43 | 38 |
    | Fixture, 300 ms | 312 | 356 | 360 | 389 | 372 |
    | Fixture, 2,000 ms | 2,013 | 2,059 | 2,062 | 2,087 | 2,079 |
    | TravelMap | 570–590 | 630–640 | pending (17/20) | 2,170–2,290 | 1,630–1,640 |

---

## Earlier results

### WebArena-Pro four-way, 26 tasks (2026-11-20)

Aside, EgoLite, Playwright MCP, and Kitsune ran 26 WebArena-Pro tasks (19 test, 7 dev) across 8
self-hosted apps under both Claude Code (`claude-opus-5-5`) and Codex (`gpt-6.1-sol`), 208 attempts
total.

![Four-way benchmark, 26 WebArena-Pro tasks, 208 attempts. Passed, Claude Code / Codex: Kitsune 13/26 and 12/26; Playwright MCP 13/26 and 12/26; Aside 12/26 and 12/26; EgoLite 12/26 and 12/26. Mean input tokens per attempt: Kitsune 201k / 414k; Aside 463k / 512k; EgoLite 360k / 622k; Playwright MCP 660k / 809k. Mean tool calls: Kitsune 12.1 / 15.8; Aside 16.1 / 15.6; EgoLite 12.8 / 17.5; Playwright MCP 29.8 / 35.1.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-webarena-pro.svg)

| Arm | Passed (Claude / Codex) | Mean score | Calls / attempt | Input / attempt (incl. cache) | Median s |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Kitsune** | 13/26 / 12/26 | 0.64 / 0.57 | **12.1** / 15.8 | **201k / 414k** | 45.5† / 70.3 |
| Playwright MCP | 13/26 / 12/26 | 0.64 / 0.57 | 29.8 / 35.1 | 660k / 809k | **59.9** / 64.0 |
| Aside (CLI REPL) | 12/26 / 12/26 | 0.61 / 0.57 | 16.1 / **15.6** | 463k / 512k | 67.7 / **58.6** |
| EgoLite (CLI) | 12/26 / 12/26 | 0.61 / 0.59 | 12.8 / 17.5 | 360k / 622k | 63.9 / 68.5 |

*† Kitsune's Claude Code row is v0.8.3 (`0a8ada9`, run 2026-11-25 via API key; on 2026-11-20 Kitsune
scored 13/26 with 283k input, 14.0 calls, and 59.9 s median).*

**Shared-pass totals (12 tasks solved by all four arms per agent):**

| Arm | Total input (Claude / Codex) | Ratio vs. Playwright MCP | Tool calls (Claude / Codex) |
| --- | ---: | ---: | ---: |
| **Kitsune** | **1.10M / 2.76M** | 40% / 87% | **90** / 135 |
| Aside (CLI REPL) | 2.76M / 3.13M | 99% / 98% | 140 / **128** |
| EgoLite (CLI) | 2.14M / 3.74M | 77% / 117% | 94 / 133 |
| Playwright MCP | 2.78M / 3.19M | 100% / 100% | 201 / 258 |

??? note "Takeaways, issues fixed since, and limitations"
    - **Success was tied** (every arm solved the same 12 tasks per agent; under Claude Code, Kitsune and Playwright MCP also passed one flight-number wording check).
    - **Cost & calls:** Kitsune used 31% of Playwright MCP's input per attempt under Claude Code (51% under Codex) and ~half the tool calls. Median wall time showed no consistent winner.
    - **Issues identified on 2026-11-20:** Image-heavy page navigations timed out 7 times under Claude Code and 3 times under Codex ([#561](https://github.com/junyeong-nero/kitsune/issues/561)); 9 Codex scripts hit the 16 KB output cap.
    - **Limitations:** 1 attempt per task/agent; no LLM judge (11/13 Claude and 12/14 Codex failures needed the paper's LLM judge); Playwright/Kitsune ran headless Firefox while Aside/EgoLite used operator profiles; 1 timed-out Claude Code task had no usage receipt (means cover 25 tasks).
    - **Sources:** [2026-11-20 report](https://github.com/junyeong-nero/kitsune-benchmark/blob/b9e1fa8/docs/results/2026-11-20-webarena-pro-four-way.md) · [CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/b9e1fa8/docs/results/2026-11-20-webarena-pro-four-way.csv) · [v0.8.3 check](https://github.com/junyeong-nero/kitsune-benchmark/blob/480b818/docs/results/2026-11-25-kitsune-main-0a8ada9-claude-api.md) · [CSV](https://github.com/junyeong-nero/kitsune-benchmark/blob/480b818/docs/results/2026-11-25-kitsune-main-0a8ada9-claude-api.csv).

### Four-way, 12 local tasks (2026-11-19)

12 original local web tasks (forms, pagination, native `confirm()`, delayed content, shadow DOM,
iframe, wizard) under Claude Code (`claude-opus-5-5`) and Codex (`gpt-6.1-sol`), 96 attempts total.

![Four-way benchmark, 12 local tasks, 96 attempts. Passed, Claude Code / Codex: Kitsune 11/12 and 10/12; Aside 12/12 and 12/12; EgoLite 12/12 and 11/12; Playwright MCP 12/12 and 10/12. Mean input tokens per attempt: Kitsune 31k / 66k; Aside 53k / 79k; EgoLite 71k / 76k; Playwright MCP 65k / 93k. Mean tool calls: Kitsune 3.2 / 2.9; Aside 4.7 / 4.8; EgoLite 4.0 / 3.5; Playwright MCP 7.1 / 5.9.](https://raw.githubusercontent.com/junyeong-nero/kitsune/main/assets/benchmark-four-way.svg)

| Arm | Passed (Claude / Codex) | Calls / attempt | Input / attempt (incl. cache) | Median s |
| --- | ---: | ---: | ---: | ---: |
| **Kitsune** | 11/12 / 10/12 | **3.2 / 2.9** | **31k / 66k** | **15.6** / 24.1 |
| Aside (CLI REPL) | 12/12 / 12/12 | 4.7 / 4.8 | 53k / 79k | 24.3 / 35.5 |
| EgoLite (CLI) | 12/12 / 11/12 | 4.0 / 3.5 | 71k / 76k | 17.0 / **22.9** |
| Playwright MCP | 12/12 / 10/12 | 7.1 / 5.9 | 65k / 93k | 17.6 / 32.4 |

- Kitsune made the fewest calls and used the least input under both agents (**47%** of Playwright MCP's input at **79%** of its cost under Claude Code).
- Kitsune's miss on both agents was the open `confirm()` dialog task (blocking clicks until timeout). Aside hit 22 `RefStaleError`s across REPL calls; EgoLite's snapshots omitted checkbox state; Playwright MCP had zero tool errors (two Codex misses were Codex stalls).
- Source: [kitsune-benchmark report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-11-19-four-way-12-task.md).

### Before 2026-11-19

- **Four-way comparison (2026-11-13):** 23 conditions × 2 repeats under Codex `gpt-6.1-sol`; all arms passed 46/46. Six-tool Kitsune used 2.9% less input than 14-tool Kitsune, 3.3% less than Aside, and 26.3% less than EgoLite (with 4.8–6.6% higher elapsed time; Aside used less input in 36/46 paired cells).
- **Five-way MiniWoB (2026-11-12):** On 13 shared passes, 14-tool Kitsune used 34.1% less input than Playwright MCP, 12.4% more than EgoLite, and 42.6% more than Aside ([report](https://github.com/junyeong-nero/kitsune-benchmark/blob/4de2f72/docs/results/2026-11-12-five-way-main-79eb955.md)).
- **v0.7.2 vs. Playwright MCP:** Kitsune kept the user's active tab undisturbed in **28/28** tasks (Playwright MCP: 2/28), used 0.56–0.97× the cost on shared passes, and solved 96/98 vs. 98/98 ([report](https://github.com/junyeong-nero/kitsune-benchmark/blob/main/docs/results/2026-11-04-opus-subscription-v0.7.2.md)).

Browse all reports in [kitsune-benchmark](https://github.com/junyeong-nero/kitsune-benchmark/tree/main/docs/results).
