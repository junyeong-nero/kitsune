"""Measure navigate throughput on one tab and on four (#634), in an isolated headless browser.

    KITSUNE_E2E_BROWSER=/Applications/Zen.app/Contents/MacOS/zen \\
        uv run python scripts/navigate_throughput.py [--pages 24] [--latency-ms 0 300 2000]
        [--url URL ...] [--playwright-module DIR]

With --profile-waits --pages 6 instead, emit JSON lines for the local wait breakdown and
independent reads (serial vs browser.parallel pairs). See docs/benchmark.md for the clocks.

The browser, bridge and fixture site are tests/real_browser_harness.py's: a temporary profile
and spare ports, never the user's browser or bridge. Without --url, each latency setting is a
local threaded fixture whose document answers after that many ms and renders its content
client-side (fetch, then a 50 ms timer), like a small SPA. --url measures those pages instead,
cycled to --pages (e.g. a local TravelMap's /?city=... pages).

For each site it prints the total time of the same navigations as:
- a plain HTTP client (urllib), sequential and 4 at a time;
- direct /api/navigate requests, from one thread on one tab and from four threads on four tabs,
  with the most tab scopes /api/scheduler showed active at once;
- browser_run_python scripts: a loop on one tab, four threading.Thread on four tabs, and
  browser.parallel on four tabs, with the summed bridge audit time of their navigations;
- with --playwright-module (a directory holding Node's playwright package), Playwright Firefox
  on one page and on four;
and a per-navigation breakdown on one tab: the page's own timings (Navigation Timing), the
bridge's audit time and the time without the post-navigate snapshot, plus the client-side
render delay and visibilityState in a background tab and in the active tab.
"""
import argparse
import asyncio
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
import json
import math
from pathlib import Path
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
import real_browser_harness as harness  # noqa: E402

TABS = 4
SCRIPT_TIMEOUT = 120  # browser_run_python's most
SHELL = """<!doctype html><title>City {n}</title><h1>Cities</h1>
<main id=app aria-busy=true>Loading...</main><script src="/app.js"></script>"""
APP = """fetch('/api/city' + location.search).then(r => r.json()).then(city => setTimeout(() => {
  const app = document.getElementById('app');
  app.innerHTML = '<h2>' + city.name + '</h2><ul>' + city.places.map(p => '<li>' + p + '</li>').join('') + '</ul>';
  app.removeAttribute('aria-busy');
  document.documentElement.dataset.rendered = performance.now();
}, 50));"""
TIMING = """JSON.stringify((() => {
  const t = performance.getEntriesByType('navigation')[0];
  return {response: t.responseStart, dcl: t.domContentLoadedEventEnd, load: t.loadEventEnd,
          rendered: Number(document.documentElement.dataset.rendered) || null, visibility: document.visibilityState};
})())"""


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        path, _, query = self.path.partition("?")
        params = urllib.parse.parse_qs(query)
        n = params.get("n", ["0"])[0]
        if path == "/page":
            time.sleep(int(params.get("ms", ["0"])[0]) / 1000)
            body, kind = SHELL.format(n=n), "text/html; charset=utf-8"
        elif path == "/app.js":
            body, kind = APP, "text/javascript"
        elif path == "/api/city":
            body = json.dumps({"name": f"City {n}", "places": [f"Place {n}.{i}" for i in range(30)]})
            kind = "application/json"
        else:
            self.send_error(404)
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class _Browser(harness.RealBrowserTestCase):
    """The harness's owned bridge and headless browser, used outside a test run."""

    profile_waits = False

    @classmethod
    def extension_scripts(cls):
        return {"navigation-trace.js": WAIT_TRACE} if cls.profile_waits else {}


def _median(values):
    return round(statistics.median(values)) if values else None


def _timed_threads(work, shares):
    start = time.perf_counter()
    threads = [threading.Thread(target=work, args=share) for share in shares]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return time.perf_counter() - start


def http_case(urls, workers):
    def fetch(url):
        with urllib.request.urlopen(url, timeout=120) as reply:
            reply.read()
    start = time.perf_counter()
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(fetch, urls))
    return time.perf_counter() - start


class _SchedulerSampler:
    """The most tab scopes /api/scheduler showed active at once, and the most commands queued."""

    def __init__(self):
        self.active = self.queued = 0
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run)

    def _run(self):
        while not self.stopped.wait(0.05):
            state = _Browser.call("/api/scheduler")
            tabs = [scope for scope in state["active_scopes"] if scope.startswith("tab:")]
            self.active = max(self.active, len(tabs))
            self.queued = max(self.queued, state["queued_commands"])

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stopped.set()
        self.thread.join()


def _now_ms():
    """The audit clock, one ms on: entries of a run that just ended may carry the current ms."""
    return int(time.time() * 1000) + 1


def _audited_navigations(since_ms):
    entries = _Browser.call("/api/audit", {"since": since_ms, "limit": 1000})["entries"]
    return [entry["ms"] for entry in entries if entry["action"] == "navigate"]


def _navigate(tab, url, **extra):
    reply = _Browser.call("/api/navigate", {"tabId": tab, "url": url, **extra})
    if reply.get("error") or reply.get("ok") is False:
        raise RuntimeError(f"navigate {url} failed: {reply}")
    return reply


def direct_case(urls, tabs):
    """Each tab navigates its share of urls in turn from its own thread; returns (total, sampler)."""
    def work(tab, share):
        for url in share:
            _navigate(tab, url)
    with _SchedulerSampler() as sampler:
        total = _timed_threads(work, [(tab, urls[i::len(tabs)]) for i, tab in enumerate(tabs)])
    return total, sampler


# Each script sets result to [seconds for all navigations, ms of each navigate call].
SCRIPT_ONE_TAB = """
t = browser.new_tab()
calls = []
start = time.perf_counter()
for u in urls:
    s = time.perf_counter()
    t.navigate(u)
    calls.append((time.perf_counter() - s) * 1000)
total = time.perf_counter() - start
t.close()
result = [total, calls]
"""
SCRIPT_THREADS = """
import threading
tabs = [browser.new_tab() for _ in range(4)]
calls = []
def work(t, share):
    for u in share:
        s = time.perf_counter()
        t.navigate(u)
        calls.append((time.perf_counter() - s) * 1000)
threads = [threading.Thread(target=work, args=(t, urls[i::4])) for i, t in enumerate(tabs)]
start = time.perf_counter()
for th in threads: th.start()
for th in threads: th.join()
total = time.perf_counter() - start
for t in tabs: t.close()
result = [total, calls]
"""
SCRIPT_PARALLEL = """
tabs = [browser.new_tab() for _ in range(4)]
start = time.perf_counter()
for i in range(0, len(urls), 4):
    r = browser.parallel([[{'action': 'navigate', 'url': u, 'tabId': t.id}] for t, u in zip(tabs, urls[i:i + 4])])
    failed = [step for seq in r['results'] for step in seq if step.get('error') or step.get('ok') is False]
    assert not failed, failed
total = time.perf_counter() - start
for t in tabs: t.close()
result = [total, []]
"""


async def _run_script(code, timeout, *, sizes=False):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {**_Browser.bridge.env, "KITSUNE_SCRIPTING": "1", "KITSUNE_OWNER_ID": "navigate-throughput"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"], env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        reply = await session.call_tool("browser_run_python", {"code": code, "timeout": timeout})
    payload = json.loads(reply.content[0].text)
    if reply.isError or "result" not in payload:
        raise RuntimeError(f"script failed: {payload}")
    if sizes:
        return payload["result"], [len(code), len(reply.content[0].text)]
    return payload["result"]


def script_case(urls, body, timeout):
    """(seconds the script measured, its navigate calls' ms, its navigations' bridge audit ms)."""
    since = _now_ms()
    total, calls = asyncio.run(_run_script(f"import time\nurls = {json.dumps(urls)}\n{body}", timeout))
    return total, calls, _audited_navigations(since)


def breakdown(urls, tab):
    """Medians per navigation on one background tab: the page's timings and Kitsune's times.

    Every other navigation is sent without the post-navigate snapshot (includeSnapshot false);
    each goes to a new URL, since a navigation to the tab's own URL is a reload. A page whose
    load event has not fired when it is read (loadEventEnd 0) is counted in unloaded.
    """
    rows = []
    for i, url in enumerate(urls):
        since = _now_ms()
        start = time.perf_counter()
        _navigate(tab, url, **({} if i % 2 == 0 else {"includeSnapshot": False}))
        wall = (time.perf_counter() - start) * 1000
        [audit] = _audited_navigations(since)
        timing = json.loads(_Browser.call("/api/js", {"tabId": tab, "code": TIMING})["result"])
        rows.append({"snapshot": i % 2 == 0, "wall": wall, "audit": audit, **timing})
    loaded = [row["load"] for row in rows if row["load"]]
    return {"wall": _median([row["wall"] for row in rows if row["snapshot"]]),
            "audit": _median([row["audit"] for row in rows if row["snapshot"]]),
            "bare": _median([row["wall"] for row in rows if not row["snapshot"]]),
            "response": _median([row["response"] for row in rows]),
            "dcl": _median([row["dcl"] for row in rows]),
            "load": _median(loaded), "unloaded": len(rows) - len(loaded)}


def render_delay(urls, tab):
    """Median ms from the load event to the client-side render, and the tab's visibilityState."""
    delays, states = [], set()
    for url in urls:
        _navigate(tab, url)
        _Browser.call("/api/wait-for-text", {"tabId": tab, "text": "Place", "timeout": 10000})
        timing = json.loads(_Browser.call("/api/js", {"tabId": tab, "code": TIMING})["result"])
        states.add(timing["visibility"])
        if timing["rendered"] is not None:
            delays.append(timing["rendered"] - timing["load"])
    return _median(delays), "/".join(sorted(states))


PLAYWRIGHT = """
const { firefox } = require(process.argv[1]);
const urls = JSON.parse(process.argv[2]);
const run = async (page, share) => { for (const u of share) await page.goto(u, { waitUntil: 'load', timeout: 60000 }); };
(async () => {
  const browser = await firefox.launch({ headless: true });
  const context = await browser.newContext();
  let start = Date.now();
  await run(await context.newPage(), urls);
  const one = (Date.now() - start) / 1000;
  const pages = await Promise.all([0, 1, 2, 3].map(() => context.newPage()));
  start = Date.now();
  await Promise.all(pages.map((page, i) => run(page, urls.filter((_, j) => j % 4 === i))));
  console.log(JSON.stringify({ one, four: (Date.now() - start) / 1000 }));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


def playwright_case(module, urls):
    out = subprocess.run(["node", "-e", PLAYWRIGHT, str(Path(module) / "playwright"), json.dumps(urls)],
                         capture_output=True, text=True, timeout=600, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


def measure(name, urls, args, *, rendered):
    print(f"\n### {name}: {len(urls)} navigations\n")
    print("| Case | Total s | s per page | Notes |\n| --- | ---: | ---: | --- |")

    def row(label, total, note=""):
        print(f"| {label} | {total:.2f} | {total / len(urls):.2f} | {note} |", flush=True)
    row("HTTP client, sequential", http_case(urls, 1))
    row(f"HTTP client, {TABS} at a time", http_case(urls, TABS))
    tabs = [_Browser.call("/api/new-tab", {"url": "about:blank", "wait": True})["tabId"] for _ in range(TABS)]
    try:
        total, sampler = direct_case(urls, tabs[:1])
        row("/api/navigate, 1 tab", total, f"tab scopes active at once: {sampler.active}")
        total, sampler = direct_case(urls, tabs)
        row(f"/api/navigate, {TABS} tabs × {TABS} threads", total,
            f"tab scopes active at once: {sampler.active}, queued: {sampler.queued}")
        for label, body in (("browser_run_python, 1 tab loop", SCRIPT_ONE_TAB),
                            (f"browser_run_python, {TABS} tabs × threading.Thread", SCRIPT_THREADS),
                            (f"browser_run_python, browser.parallel {TABS} tabs", SCRIPT_PARALLEL)):
            total, calls, audited = script_case(urls, body, SCRIPT_TIMEOUT)
            note = f"navigations' summed bridge time {sum(audited) / 1000:.1f} s"
            if calls:
                note += f"; median navigate call {_median(calls)} ms in the script, {_median(audited)} ms in the bridge"
            row(label, total, note)
        if args.playwright_module:
            try:
                pw = playwright_case(args.playwright_module, urls)
                row("Playwright Firefox, 1 page", pw["one"])
                row(f"Playwright Firefox, {TABS} pages", pw["four"])
            except (subprocess.SubprocessError, ValueError) as error:
                detail = (getattr(error, "stderr", None) or str(error)).strip().splitlines()[:1]
                print(f"| Playwright Firefox | | | failed: {detail} |")
        sample = urls[:10]
        parts = breakdown(sample, tabs[0])
        print(f"\nOne tab, medians of {len(sample)} navigations (ms): first response byte {parts['response']}, "
              f"DOMContentLoaded {parts['dcl']}, load {parts['load']} (page clock, from navigation start; "
              f"load event not fired when read: {parts['unloaded']}); navigate as the caller sees it "
              f"{parts['wall']}, in the bridge audit {parts['audit']}, without the post-navigate snapshot "
              f"{parts['bare']}.")
        if rendered:
            background = render_delay(sample, tabs[0])
            _Browser.call("/api/switch-tab", {"tabId": tabs[0]})
            active = render_delay(sample, tabs[0])
            print(f"Client-side render after the load event (median ms): background tab {background[0]} "
                  f"({background[1]}), active tab {active[0]} ({active[1]}).")
    finally:
        for tab in tabs:
            _Browser.call("/api/close-tab", {"tabId": tab})


# Only the harness's temporary extension copy gets these observers. Do not replace the
# wait, its deadline, or its polling interval. The shadow read never resolves the wait.
WAIT_TRACE = """(() => {
  const traces = new Map(), handle = handleCommand, wait = waitForTabLoad, state = pageState;
  browser.webRequest?.onBeforeRequest.addListener(({tabId, url}) => {
    const trace = traces.get(tabId);
    if (trace && trace.replacing && trace.start != null && trace.replacement_at == null && url === trace.target) {
      trace.replacement_at = performance.now() - trace.start;
    }
  }, MAIN_FRAME);
  handleCommand = async command => {
    if (command.action !== 'navigate' || !command.url.includes('/probe/')) return handle(command);
    const start = performance.now(), id = command.tabId;
    const trace = {
      target: command.url.replace('/replace/', '/final/'),
      replacing: command.url.includes('/replace/'),
      before: tabDocuments.get(id),
    };
    traces.set(id, trace);
    try {
      const result = await handle(command);
      trace.extension = performance.now() - start;
      return {...result, trace};
    } finally { traces.delete(id); }
  };
  waitForTabLoad = async (id, ...args) => {
    const trace = traces.get(id);
    if (!trace) return wait(id, ...args);
    trace.start = performance.now();
    const result = await wait(id, ...args);
    trace.wait = performance.now() - trace.start;
    trace.docs_at_wait = tabDocuments.get(id);
    return result;
  };
  pageState = async id => {
    const page = await state(id), trace = traces.get(id);
    if (trace && trace.wait == null && trace.parsed == null && tabDocuments.get(id) !== trace.before
        && domParsed(page) && page.url === trace.target) {
      trace.parsed = performance.now() - trace.start;
      if (page.url.endsWith('?shadow')) {
        browser.tabs.sendMessage(id, {action: 'getPageText'}, TOP_FRAME).then(read => {
          trace.early = read.text;
          trace.read = performance.now() - trace.start;
        }).catch(() => { trace.readError = true; });
      }
    }
    return page;
  };
})();"""


class _ProfileSite(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/delay":
            time.sleep(0.3)  # fetch, not a background tab's throttled setTimeout
            body, kind = "ok", "text/plain"
        elif path in ("/350.svg", "/1200.svg"):
            time.sleep(int(path[1:-4]) / 1000)
            body, kind = '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>', "image/svg+xml"
        elif path.startswith(("/probe/", "/read/")):
            _, _, case, n = path.split("/")
            if case == "final":
                time.sleep(0.75)  # replacement still unanswered when the first grace would end
            generation = time.monotonic_ns()  # same clock as the caller, even for a same-URL reload
            heading = "Interim" if case == "replace" else f"Ready {int(n)} #{generation}!"
            body = f"<!doctype html><h1>{heading}</h1>"
            if case != "fast":
                body += f'<img alt="" src="/{350 if case == "medium" else 1200}.svg?{generation}">'
            if case == "replace":
                body += """<script>addEventListener('DOMContentLoaded', () => fetch('/delay').then(() =>
                  location.replace(location.href.replace('/replace/', '/final/'))))</script>"""
            kind = "text/html"
        else:
            self.send_error(404)
            return
        data = body.encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # moving on while the image is still pending

    def log_message(self, *args):
        pass


PROBE = """JSON.stringify((() => {
  const t = performance.getEntriesByType('navigation')[0];
  return {url: location.href, heading: document.querySelector('h1')?.innerText,
          response: t.responseStart, dcl: t.domContentLoadedEventEnd, load: t.loadEventEnd};
})())"""


def _percentiles(values):
    values = sorted(values)
    if values:
        return [round(statistics.median(values), 1), round(values[math.ceil(len(values) * .95) - 1], 1)]


def _fresh_heading(heading, n, start_ns):
    match = re.fullmatch(rf"Ready {n} #(\d+)!", heading or "")
    return match is not None and int(match[1]) >= start_ns


def _wrong_document(page, target, n, start_ns, snapshot):
    if page["url"] != target:
        return "unexpected_url"
    if not _fresh_heading(page.get("heading"), n, start_ns):
        return "stale_document"
    if page["heading"] not in snapshot:
        return "snapshot_mismatch"


def profile_waits(origin, tab, case, pages, *, shadow=False):
    def inspect():
        reply = _Browser.call("/api/js", {"tabId": tab, "code": PROBE})
        return json.loads(reply["result"]) if reply.get("result") else {}

    metrics = defaultdict(list)
    wrong = Counter()
    correct = missed = missed_in_flight = missed_after_wait = errors = pending = early = early_wrong = early_errors = 0
    for i in range(-1 if case == "reload" else 0, pages):
        n = 0 if case == "reload" else i
        url = f"{origin}/probe/{case}/{n}" + ("?shadow" if shadow else "")
        target = url.replace("/replace/", "/final/")
        if i < 0:  # seed the tab; even the first measured navigation must replace a document
            _navigate(tab, url)
            continue
        since = _now_ms()
        start = time.monotonic_ns()
        nav = _Browser.call("/api/navigate", {"tabId": tab, "url": url})
        wall = (time.monotonic_ns() - start) / 1e6
        metrics["wall"].append(wall)
        if not nav.get("ok") or not nav.get("snapshot") or not (page := inspect()):
            errors += 1
            continue
        pending += bool(nav.get("load_pending"))
        trace = nav["trace"]
        [audit] = _audited_navigations(since)
        for key, value in {"audit": audit, "outside_audit": wall - audit,
                           "bridge_residual": audit - trace["extension"],
                           "extension_other": trace["extension"] - trace["wait"], "wait": trace["wait"]}.items():
            metrics[key].append(value)
        if "parsed" in trace:
            metrics["parsed_poll"].append(trace["parsed"])
            metrics["after_poll"].append(trace["wait"] - trace["parsed"])
        heading = page.get("heading")
        if trace.get("readError"):
            early_errors += 1
        if trace.get("read", math.inf) < trace["wait"]:
            if page["url"] == target and _fresh_heading(trace.get("early"), n, start) and trace["early"] == heading:
                early += 1
                metrics["shadow_read"].append(trace["read"])
            else:
                early_wrong += 1
        if reason := _wrong_document(page, target, n, start, nav["snapshot"]):
            wrong[reason] += 1
            if case == "replace" and (page["url"] != target or "Interim" in nav["snapshot"]):
                missed += 1
                if trace.get("replacement_at") is not None and trace["replacement_at"] <= trace["wait"]:
                    missed_in_flight += 1
                else:
                    missed_after_wait += 1
            continue
        correct += 1
        metrics["response"].append(page["response"])
        if page["dcl"]:
            metrics["dcl"].append(page["dcl"])
        # Observe eventual load outside wall/audit, except when deliberately reloading a pending URL.
        deadline = time.monotonic() + 3
        while case != "reload" and page and not page["load"] and time.monotonic() < deadline:
            time.sleep(0.1)
            page = inspect()
        if page.get("heading") == heading and page["load"]:
            metrics["load"].append(page["load"])
            metrics["dcl_to_load"].append(page["load"] - page["dcl"])
    print(json.dumps(dict(case=case, correct=correct, wrong=wrong.total(), reasons=wrong,
                          missed_redirects=missed, missed_in_flight=missed_in_flight,
                          missed_after_wait=missed_after_wait, errors=errors, pending=pending,
                          loaded=len(metrics["load"]),
                          nav_per_s=round(correct * 1000 / sum(metrics["wall"]), 2),
                          shadow=shadow, early=early, early_wrong=early_wrong, early_errors=early_errors,
                          parsed_polls=len(metrics["parsed_poll"]),
                          ms_p50_p95={k: _percentiles(v) for k, v in metrics.items()})), flush=True)
    return pending and _median(metrics["after_poll"])


READ_SERIAL = """t = browser.new_tab()
start = time.perf_counter()
for u in urls:
    nav = t.navigate(u)
    rows.append([t.text(), bool(nav.get('load_pending'))])
total = time.perf_counter() - start
t.close()
"""
READ_PAIRS = """tabs = [browser.new_tab() for _ in range(2)]
start = time.perf_counter()
for i in range(0, len(urls), 2):
    batch = browser.parallel([[{'action': 'navigate', 'url': u, 'tabId': t.id},
                               {'action': 'text', 'tabId': t.id, 'full': True}] for t, u in zip(tabs, urls[i:i+2])])
    for nav, read in batch['results']:
        failed = nav.get('error') or nav.get('ok') is False or read.get('error')
        rows.append([None if failed else read.get('text'), bool(nav.get('load_pending'))])
total = time.perf_counter() - start
for t in tabs: t.close()
"""


def profile_reads(origin, case, pages):
    urls = [f"{origin}/read/{case}/{n}" for n in range(pages)]
    for mode, body in (("serial", READ_SERIAL), ("parallel2", READ_PAIRS)):
        code = f"import time\nurls = {json.dumps(urls)}\nrows = []\n{body}result = [total, rows]"
        since = _now_ms()
        start = time.monotonic_ns()
        (total, rows), chars = asyncio.run(_run_script(code, SCRIPT_TIMEOUT, sizes=True))
        audited = _audited_navigations(since)
        ready = sum(_fresh_heading(text, n, start) for n, (text, _) in enumerate(rows))
        errors = pages - sum(text is not None for text, _ in rows)
        print(json.dumps(dict(case=case, mode=mode, ready=ready, errors=errors, wrong=pages - errors - ready,
                              pending=sum(p for _, p in rows), ready_per_s=round(ready / total, 2),
                              audit_count=len(audited), audit_ms_p50_p95=_percentiles(audited),
                              code_reply_chars=chars, estimated_tokens=round(sum(chars) / 4))), flush=True)


def profile(origin, pages):
    tab = _Browser.call("/api/new-tab", {"url": "about:blank", "wait": True})["tabId"]
    try:
        _navigate(tab, f"{origin}/probe/fast/999")  # don't charge browser startup to the fast fixture
        profile_waits(origin, tab, "fast", pages)
        profile_waits(origin, tab, "medium", pages)
        delay = profile_waits(origin, tab, "slow", pages)
        for case in ("replace", "reload"):
            profile_waits(origin, tab, case, pages)
        if delay and delay >= 500:  # only compare if the parsed, pending fixture cost a full grace
            for case in ("slow", "replace", "reload"):
                profile_waits(origin, tab, case, pages, shadow=True)
    finally:
        _Browser.call("/api/close-tab", {"tabId": tab})
    for case in ("fast", "slow"):
        profile_reads(origin, case, pages)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pages", type=int, default=24)
    parser.add_argument("--latency-ms", type=int, nargs="+", default=[0, 300, 2000])
    parser.add_argument("--url", nargs="+", help="measure these pages instead of the fixture")
    parser.add_argument("--playwright-module", help="node_modules directory with playwright, for a reference run")
    parser.add_argument("--profile-waits", action="store_true", help="profile local navigation waits and two-tab reads")
    args = parser.parse_args()
    if args.profile_waits and (args.url or args.playwright_module or not 1 <= args.pages <= 24):
        parser.error("--profile-waits needs the local fixture and 1–24 pages")
    if not harness.BROWSER:
        parser.error("set KITSUNE_E2E_BROWSER to a Firefox, Zen or LibreWolf binary")
    site = harness.FixtureServer(_ProfileSite if args.profile_waits else _Site)
    _Browser.profile_waits = args.profile_waits
    try:
        _Browser.setUpClass()
        if args.profile_waits:
            return profile(site.origin, args.pages)
        print(f"Browser: {harness.BROWSER} (headless), {TABS} tabs")
        if args.url:
            measure("Given pages", [args.url[i % len(args.url)] for i in range(args.pages)], args, rendered=False)
        else:
            for latency in args.latency_ms:
                urls = [f"{site.origin}/page?n={n}&ms={latency}" for n in range(args.pages)]
                measure(f"Fixture, document answers in {latency} ms", urls, args, rendered=True)
    finally:
        _Browser.doClassCleanups()
        site.stop()


if __name__ == "__main__":
    main()
