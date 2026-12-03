"""Measure navigate throughput on one tab and on four (#634), in an isolated headless browser.

    KITSUNE_E2E_BROWSER=/Applications/Zen.app/Contents/MacOS/zen \\
        uv run python scripts/navigate_throughput.py [--pages 24] [--latency-ms 0 300 2000]
        [--url URL ...] [--playwright-module DIR]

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
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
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


async def _run_script(code, timeout):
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


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pages", type=int, default=24)
    parser.add_argument("--latency-ms", type=int, nargs="+", default=[0, 300, 2000])
    parser.add_argument("--url", nargs="+", help="measure these pages instead of the fixture")
    parser.add_argument("--playwright-module", help="node_modules directory with playwright, for a reference run")
    args = parser.parse_args()
    if not harness.BROWSER:
        parser.error("set KITSUNE_E2E_BROWSER to a Firefox, Zen or LibreWolf binary")
    site = harness.FixtureServer(_Site)
    _Browser.setUpClass()
    try:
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
