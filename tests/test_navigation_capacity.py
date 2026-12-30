"""Unit checks for scripts/navigation_capacity.py without launching a browser (#834)."""
import unittest
from unittest.mock import patch

from scripts import navigation_capacity as cap


class NavigationCapacityTests(unittest.TestCase):
    def test_percentiles_and_chunking(self):
        self.assertIsNone(cap.percentiles([]))
        self.assertEqual(cap.percentiles([10, 20, 30, 40]), [25.0, 40])
        urls = [(i, f"http://127.0.0.1/page/{i}") for i in range(6)]
        self.assertEqual([len(c) for c in cap.chunk_urls(urls, width=2, waves=1)], [2, 2, 2])
        self.assertEqual([len(c) for c in cap.chunk_urls(urls, width=4, waves=0)], [6])

    def test_evaluate_batch_checks_fresh_readiness_and_retains_partial_progress(self):
        assigned = [[(0, "http://h/page/0"), (2, "http://h/page/2")], [(1, "http://h/page/1")]]
        reply = {
            "status": "failed",
            "resume_token": "tok-1",
            "results": [[[
                {"ok": True, "url": "http://h/page/0", "load_pending": True}, {"text": "Ready 0 #200!"},
                {"ok": True, "url": "http://h/page/2"}, {"text": "Ready 2 #50!"},  # stale
            ], [
                {"error": "503"}, {"error": "skipped"},
            ]]],
        }
        self.assertEqual(cap.evaluate_batch(reply, assigned, start_ns=100), (1, 1, 1, 1, 1))

    def test_attribute_waits_and_diminishing_returns_summary(self):
        waits, dom = cap.attribute_waits([400, 420], [(180, 150), (200, 150)], baseline_browser_ms=60)
        self.assertEqual(dom, "host_saturation")
        self.assertEqual(waits["host_queue"], 190.0)
        _, dom_origin = cap.attribute_waits([200, 210], [(0, 150), (0, 150)], baseline_browser_ms=55)
        self.assertEqual(dom_origin, "origin_wait")
        _, dom_browser = cap.attribute_waits([400, 400], [(0, 150), (0, 150)], baseline_browser_ms=60)
        self.assertEqual(dom_browser, "browser_contention")
        rows = [
            {"width": 1, "checkpoint": "1w", "ready_per_s": 4.0, "readiness_rate": 1.0, "failures": 0, "max_call_s": 0.3, "retained_progress": 12, "dominant": "origin_wait"},
            {"width": 2, "checkpoint": "1w", "ready_per_s": 7.6, "readiness_rate": 1.0, "failures": 0, "max_call_s": 0.3, "retained_progress": 12, "dominant": "origin_wait"},
            {"width": 4, "checkpoint": "1w", "ready_per_s": 13.0, "readiness_rate": 1.0, "failures": 0, "max_call_s": 0.35, "retained_progress": 12, "dominant": "origin_wait"},
            {"width": 6, "checkpoint": "1w", "ready_per_s": 13.2, "readiness_rate": 1.0, "failures": 0, "max_call_s": 0.5, "retained_progress": 12, "dominant": "host_saturation"},
            {"width": 4, "checkpoint": "all", "ready_per_s": 13.5, "readiness_rate": 1.0, "failures": 0, "max_call_s": 0.9, "retained_progress": 12, "dominant": "origin_wait"},
        ]
        summary = cap.summarize(rows)
        self.assertEqual(summary["stops_helping_after"], 4)
        self.assertEqual(summary["primary_checkpoint"], "1w")
        self.assertEqual(len(summary["checkpoints"]), 5)
        rows[2]['ready_per_s'] = 7.7
        self.assertIsNone(cap.summarize(rows)['stops_helping_after'])

    def test_run_case_retains_completed_checkpoint_when_later_checkpoint_errors(self):
        state = cap.FixtureState(delay_ms=0, host_slots=2)
        gen = cap.time.monotonic_ns() + 10**12
        ok_reply = {"status": "ok", "results": [[
            [{"ok": True, "url": "http://h/page/0"}, {"text": f"Ready 0 #{gen}!"}],
            [{"ok": True, "url": "http://h/page/1"}, {"text": f"Ready 1 #{gen}!"}],
        ]]}
        def fake_call(path, body=None):
            if path == "/api/audit":
                return {"entries": [{"action": "navigate", "ms": 30}, {"action": "navigate", "ms": 40}]}
            if not fake_call.done:
                fake_call.done = True
                return ok_reply
            raise RuntimeError("timeout")
        fake_call.done = False
        urls = [(i, f"http://h/page/{i}") for i in range(4)]
        with patch.object(cap.Browser, "call", side_effect=fake_call):
            row = cap.run_case(urls, [1, 2], waves=1, state=state, baseline_browser_ms=None)
        self.assertEqual((row["ready"], row["failures"], row["retained_progress"], row["checkpoint_calls"]), (2, 2, 2, 2))


if __name__ == "__main__":
    unittest.main()
