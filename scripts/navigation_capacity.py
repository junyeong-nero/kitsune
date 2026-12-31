"""Compare read-only navigation waves and full batches at widths 1/2/4/6 (#834).

KITSUNE_E2E_BROWSER=/path/to/firefox uv run python scripts/navigation_capacity.py
Use --fail-every 5 to return HTTP 503 for the same page IDs in each condition.
"""
import argparse
from http.server import BaseHTTPRequestHandler
import json
import math
import os
from pathlib import Path
import re
import statistics
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tests'))
import real_browser_harness as harness  # noqa: E402


class Browser(harness.RealBrowserTestCase):
    pass


class FixtureState:
    def __init__(self, delay_ms, host_slots, fail_every=0):
        self.delay_s = delay_ms / 1000
        self.fail_every = fail_every
        self.lock = threading.Lock()
        self.slots = threading.Semaphore(host_slots)
        self.in_flight = 0
        self.reset()

    def reset(self):
        with self.lock:
            self.peak = 0
            self.samples = []


def make_handler(state):
    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            match = re.fullmatch(r'/page/(\d+)', self.path)
            if not match:
                return self.send_error(404)
            index = int(match[1])
            if state.fail_every and (index + 1) % state.fail_every == 0:
                return self.send_error(503)
            arrival = time.perf_counter()
            with state.slots:
                start = time.perf_counter()
                with state.lock:
                    state.in_flight += 1
                    state.peak = max(state.peak, state.in_flight)
                time.sleep(state.delay_s)
                with state.lock:
                    state.in_flight -= 1
                    state.samples.append(((start - arrival) * 1000, (time.perf_counter() - start) * 1000))
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(f'<!doctype html><h1>Ready {index} #{time.monotonic_ns()}!</h1>'.encode())

        def log_message(self, *args):
            pass

    return Site


def percentiles(values):
    if not values:
        return None
    values = sorted(values)
    return [round(statistics.median(values), 1), round(values[math.ceil(len(values) * .95) - 1], 1)]


def chunk_urls(urls, width, waves):
    size = width * waves or len(urls)
    return [urls[i:i + size] for i in range(0, len(urls), size)]


def evaluate_batch(reply, assigned, start_ns):
    raw = reply.get('results') or []
    seqs = raw[0] if raw and isinstance(raw[0], list) else []
    ready = errors = stale = pending = 0
    for i, pairs in enumerate(assigned):
        steps = seqs[i] if i < len(seqs) and isinstance(seqs[i], list) else []
        for j, (index, url) in enumerate(pairs):
            pair = steps[2*j:2*j+2]
            if len(pair) != 2 or not all(isinstance(s, dict) and not s.get('error') and s.get('ok') is not False
                                         for s in pair):
                errors += 1
                continue
            nav, read = pair
            pending += bool(nav.get('load_pending'))
            marker = re.search(r'Ready (\d+) #(\d+)!', read.get('text') or '')
            if nav.get('url') != url or not marker or int(marker[1]) != index or int(marker[2]) < start_ns:
                stale += 1
            else:
                ready += 1
    return ready, errors, stale, pending, int(bool(reply.get('resume_token')))


def attribute_waits(nav_ms, host_samples, baseline_browser_ms):
    # Residual includes bridge/transport overhead, not just page readiness. Labels are heuristic.
    service = statistics.fmean(s for _, s in host_samples) if host_samples else 0
    queue = statistics.fmean(q for q, _ in host_samples) if host_samples else 0
    nav_mean = statistics.fmean(nav_ms) if nav_ms else 0
    residual = max(0, nav_mean - service - queue)
    if not nav_ms or len(nav_ms) != len(host_samples):
        return {}, 'incomplete'
    if queue >= .25 * nav_mean:
        dominant = 'host_saturation'
    elif baseline_browser_ms and residual >= max(1.5 * baseline_browser_ms, service + queue):
        dominant = 'browser_contention'
    else:
        dominant = 'origin_wait' if service >= residual else 'browser_wait'
    return {'host_service': round(service, 1), 'host_queue': round(queue, 1), 'browser_wait': round(residual, 1)}, dominant


def summarize(rows):
    # Do not call a temporary plateau a ceiling if a wider run subsequently improves.
    primary = [r for r in rows if r['checkpoint'] == '1w']
    stop = next((a['width'] for i, a in enumerate(primary[:-1])
                 if a['ready_per_s'] and all(b['ready_per_s'] < 1.1 * a['ready_per_s'] or b['failures'] > a['failures']
                                           for b in primary[i+1:])), None)
    return {'primary_checkpoint': '1w', 'stops_helping_after': stop,
            'checkpoints': [{key: row[key] for key in ('width', 'checkpoint', 'ready_per_s', 'max_call_s',
                                                       'retained_progress', 'failures')} for row in rows]}


def run_case(indexed_urls, tabs, waves, state, baseline_browser_ms):
    state.reset()
    width = len(tabs)
    since_ms = int(time.time() * 1000)
    start = time.perf_counter()
    ready = errors = stale = pending = resumes = 0
    call_ms = []
    for chunk in chunk_urls(indexed_urls, width, waves):
        assigned = [chunk[i::width] for i in range(min(width, len(chunk)))]
        sequences = []
        for tab, pairs in zip(tabs, assigned):
            steps = []
            for _, url in pairs:
                steps.extend([{'action': 'navigate', 'url': url, 'tabId': tab},
                              {'action': 'pageText', 'tabId': tab, 'full': True}])
            sequences.append(steps)
        before = time.monotonic_ns()
        try:
            reply = Browser.call('/api/batch', {'commands': [{'action': 'parallel', 'sequences': sequences}]})
        except (OSError, RuntimeError) as error:
            print(f'Checkpoint failed: {error}', file=sys.stderr)
            reply = {}
        call_ms.append((time.monotonic_ns() - before) / 1e6)
        r, e, s, p, ck = evaluate_batch(reply, assigned, before)
        ready += r
        errors += e
        stale += s
        pending += p
        resumes += ck
    wall = time.perf_counter() - start
    audit = Browser.call('/api/audit', {'since': since_ms, 'limit': 1000})
    nav_ms = [entry['ms'] for entry in audit['entries'] if entry['action'] == 'navigate']
    waits, dominant = attribute_waits(nav_ms, state.samples, baseline_browser_ms)
    return dict(width=width, checkpoint='1w' if waves else 'all', pages=len(indexed_urls),
                ready=ready, failures=errors + stale, errors=errors, stale_or_wrong=stale, load_pending=pending,
                retained_progress=ready, checkpoint_calls=len(call_ms), resume_checkpoints=resumes,
                wall_s=round(wall, 3), ready_per_s=round(ready / wall, 2), max_call_s=round(max(call_ms) / 1000, 3),
                call_ms_p50_p95=percentiles(call_ms), nav_ms_p50_p95=percentiles(nav_ms), peak_host=state.peak,
                host_load_1m=round(os.getloadavg()[0], 2) if hasattr(os, 'getloadavg') else None,
                waits_ms=waits, dominant=dominant)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host-slots', type=int, default=4, choices=range(1, 7))
    parser.add_argument('--fail-every', type=int, default=0)
    args = parser.parse_args()
    if not harness.BROWSER or args.fail_every < 0:
        parser.error('set KITSUNE_E2E_BROWSER and use a nonnegative failure interval')
    state = FixtureState(150, args.host_slots, args.fail_every)
    site = harness.FixtureServer(make_handler(state))
    try:
        Browser.setUpClass()
        tabs = [Browser.call('/api/new-tab', {'url': 'about:blank', 'wait': True})['tabId'] for _ in range(6)]
        urls = [(i, f'{site.origin}/page/{i}') for i in range(12)]
        rows = []
        for waves in (1, 0):
            baseline = None
            for width in (1, 2, 4, 6):
                row = run_case(urls, tabs[:width], waves, state, baseline)
                if width == 1:
                    baseline = row['waits_ms'].get('browser_wait')
                rows.append(row)
                print(json.dumps(row), flush=True)
        print(json.dumps({'summary': summarize(rows)}))
        if not args.fail_every and any(r['failures'] for r in rows):
            raise SystemExit('Not all pages passed readiness checks')
    finally:
        Browser.doClassCleanups()
        site.stop()


if __name__ == '__main__':
    main()
