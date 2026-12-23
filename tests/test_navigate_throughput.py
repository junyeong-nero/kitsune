"""Scoring of the loopback-only navigation profile, without starting a browser."""
import json
import unittest
from unittest.mock import patch

from scripts import navigate_throughput as bench


class NavigateThroughputTests(unittest.TestCase):
    def test_median_and_nearest_rank_p95_do_not_extrapolate(self):
        self.assertIsNone(bench._percentiles([]))
        self.assertEqual(bench._percentiles([8, 1, 2, 3]), [2.5, 8])
        self.assertEqual(bench._percentiles(range(1, 21)), [10.5, 19])

    def test_same_url_needs_a_new_generation_in_both_snapshot_and_page(self):
        old, fresh = "Ready 0 #99!", "Ready 0 #101!"
        page = {"url": "/reload", "heading": fresh}
        self.assertIsNone(bench._wrong_document(page, "/reload", 0, 100, fresh))
        self.assertEqual(bench._wrong_document(page, "/reload", 0, 100, old), "snapshot_mismatch")
        page["heading"] = old
        self.assertEqual(bench._wrong_document(page, "/reload", 0, 100, old), "stale_document")

    def test_interim_read_is_a_missed_redirect_not_a_fast_success(self):
        in_flight = {"ok": True, "snapshot": "Interim",
                     "trace": {"wait": 800, "extension": 810, "replacement_at": 350}}
        after_wait = {"ok": True, "snapshot": "Interim",
                      "trace": {"wait": 800, "extension": 810, "replacement_at": 805}}
        page = {"url": "http://127.0.0.1/probe/replace/0", "heading": "Interim"}
        replies = [in_flight, {"result": json.dumps(page)},
                   after_wait, {"result": json.dumps(page)}, {"ok": False}]
        with patch.object(bench._Browser, "call", side_effect=replies), \
             patch.object(bench, "_audited_navigations", return_value=[812]), patch("builtins.print") as log:
            bench.profile_waits("http://127.0.0.1", 1, "replace", 3)
        row = json.loads(log.call_args.args[0])
        self.assertEqual((row["correct"], row["wrong"], row["missed_redirects"], row["errors"]), (0, 2, 2, 1))
        self.assertEqual((row["missed_in_flight"], row["missed_after_wait"]), (1, 1))
        self.assertEqual(row["nav_per_s"], 0)
        self.assertEqual(row["ms_p50_p95"]["bridge_residual"], [2, 2])
        self.assertIsNone(row["ms_p50_p95"]["load"])

    def test_throughput_counts_only_ready_pages_not_failed_or_stale_reads(self):
        rows = [["Ready 0 #101!", True], [None, False], ["Ready 2 #99!", False]]
        with patch.object(bench, "_run_script", return_value=((2, rows), [300, 100])), \
             patch.object(bench.time, "monotonic_ns", return_value=100), \
             patch.object(bench, "_audited_navigations", return_value=[800, 815]), patch("builtins.print") as log:
            bench.profile_reads("http://127.0.0.1", "slow", 3)
        for call, mode in zip(log.call_args_list, ["serial", "parallel2"], strict=True):
            row = json.loads(call.args[0])
            self.assertEqual(row["mode"], mode)
            self.assertEqual((row["ready"], row["wrong"], row["errors"], row["pending"]), (1, 1, 1, 1))
            self.assertEqual(row["ready_per_s"], 0.5)
            self.assertEqual(row["estimated_tokens"], 100)
