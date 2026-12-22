"""Synthetic timing fixtures. No workloads, services or provider credentials."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from tools import measure_research as mr


def row(key, value=1000, **changes):
    sample = dict(pair_id=key, pins={"input": "sealed", "iteration": 1},
                  status="completed", clock_ok=True, correct=True, elapsed_ms=value,
                  resources=dict(sample_count=2, gaps_ms=[], missing_tree_samples=0))
    return {**sample, **changes}


class LocalTiming(unittest.TestCase):
    def test_overlap_nesting_and_one_clock_per_union(self):
        spans = [dict(clock="app", start_ms=x, end_ms=y)
                 for x, y in [(12, 16), (2, 4), (0, 10), (8, 11)]]
        self.assertEqual(mr.covered_ms(spans), 15)
        with self.assertRaisesRegex(ValueError, "mismatch"):
            mr.covered_ms(spans + [dict(spans[1], clock="browser")])
        with self.assertRaises(ValueError):
            mr.covered_ms([dict(spans[0], end_ms=0)])

    def test_private_result_survives_timeout_without_exception_text(self):
        with self.assertRaises(TimeoutError):
            with mr.Measurement(sample=False) as m:
                with m.span("review"):
                    m.mark("usable")
                    with m.span("reauthorize"):
                        raise TimeoutError("private fixture body")
        result = m.result()
        self.assertNotIn("private fixture body", json.dumps(result))
        self.assertEqual(result["status"], "timed_out")
        self.assertEqual(result["error_stage"], "reauthorize")
        self.assertEqual(result["spans"][1]["parent"], 0)
        self.assertLessEqual(result["landmarks_ms"]["usable"], result["elapsed_ms"])
        self.assertIsNone(result["peak_bytes"])
        self.assertEqual(result["samples"], [])

    def test_clock_disagreement_and_first_landmark(self):
        with patch.object(mr.time, "time_ns", side_effect=[10**10, 10**9]):
            with mr.Measurement(sample=False) as m:
                m.mark("acknowledged")
                with self.assertRaises(ValueError):
                    m.mark("acknowledged")
                m.status = "refused"
        self.assertFalse(m.result()["clock_ok"])
        self.assertEqual(m.result()["status"], "refused")

    def test_sampling_is_scoped_and_missing_is_not_zero(self):
        with patch.object(mr, "snapshot", side_effect=OSError("private path")):
            with mr.Measurement(interval_ms=250) as m:
                m.mark("settled")
        result = m.result()
        self.assertNotIn("private path", json.dumps(result))
        self.assertGreaterEqual(result["resources"]["missing_tree_samples"], 2)
        self.assertIsNone(result["peak_bytes"])
        samples = [{"at_ms": 0, "tree_rss_bytes": 20}, {"at_ms": 250},
                   {"at_ms": 750, "tree_rss_bytes": 40, "free_bytes": 0}]
        summary = mr.resource_summary(samples, 250)
        self.assertEqual(summary["gaps_ms"], [[250, 750]])
        self.assertEqual(summary["missing_tree_samples"], 1)
        self.assertEqual(summary["peak_bytes"], 40)
        self.assertEqual(summary["minimum_free_bytes"], 0)
        self.assertIsNone(summary["minimum_available_bytes"])


class PairedTiming(unittest.TestCase):
    def test_schedule_keeps_profiles_and_temperature_separate(self):
        schedule = list(mr.balanced_order())
        self.assertEqual(len(schedule), 32)
        self.assertEqual(sum(r["state"] == "cold" for r in schedule), 12)
        self.assertEqual(len({r["pair_id"] for r in schedule}), 16)
        self.assertEqual([r["profile"] for r in schedule[::4]], ["confined", "hosted"] * 4)
        self.assertEqual([r["build"] for r in schedule[::4]], ["baseline", "candidate"] * 4)
        for name in ("confined", "hosted"):
            rows = [r for r in schedule if r["profile"] == name]
            self.assertEqual({r["build"] for r in rows[::2]}, {"baseline", "candidate"})
            for a, b in zip(rows[::2], rows[1::2]):
                self.assertEqual(a["pair_id"], b["pair_id"])
                self.assertNotEqual(a["build"], b["build"])

    def test_matched_values_and_strict_relative_floor(self):
        baseline = [row(k, 4000) for k in "abc"]
        candidate = [row("b", 4600), row("c", 5200), row("a", 4000)]
        summary = mr.paired_summary(baseline, candidate)
        self.assertTrue(summary["graded"])
        self.assertFalse(summary["median_regression"])  # exactly 15 percent
        self.assertEqual(summary["delta"]["median"], 600)
        self.assertEqual(summary["delta"]["sample_sd"], 600)
        self.assertEqual(summary["material_pairs"], 1)
        self.assertEqual(summary["ties"], 1)
        self.assertEqual(summary["slowest"], "c")
        candidate[0]["elapsed_ms"] += 1
        summary = mr.paired_summary(baseline, candidate, reproduction=True)
        self.assertTrue(summary["median_regression"])
        self.assertEqual(summary["material_pairs"], 2)
        self.assertTrue(summary["reproduced"])

    def test_diagnostic_targets_keep_unmeasured_distinct(self):
        targets = mr.diagnostic_targets({"acknowledged": 1000, "warm_search": 5001})
        self.assertTrue(targets["acknowledged"])
        self.assertFalse(targets["warm_search"])
        self.assertIsNone(targets["small_verified_file"])

    def test_absolute_floors_and_incomplete_peak(self):
        for metric, floor in [("elapsed_ms", 500), ("journey_ms", 5000),
                              ("peak_bytes", 134217728), ("retained_bytes", 134217728)]:
            with self.subTest(metric=metric):
                a, b = row("a"), row("a")
                a[metric], b[metric] = floor, 2 * floor
                self.assertTrue(mr.paired_summary([a], [b], metric=metric)["median_regression"])
                b[metric] -= 1
                self.assertFalse(mr.paired_summary([a], [b], metric=metric)["median_regression"])
        a = row("a", peak_bytes=80)
        b = row("a", peak_bytes=40, resources={"gaps_ms": [[0, 2000]]})
        self.assertFalse(mr.paired_summary([a], [b], metric="peak_bytes")["graded"])

    def test_failed_first_attempt_missing_both_and_mismatched_pins(self):
        original = [row(k) for k in "abcdef"]
        observed = [row("a", status="timed_out"), row("b", 200), row("c", clock_ok=False),
                    row("d", pins={"input": "sealed", "iteration": True}),
                    row("e", correct=False, critical_miss=True)]
        summary = mr.paired_summary(original, observed, planned=list("abcdefg"))
        self.assertFalse(summary["graded"])
        self.assertIsNone(summary["median_regression"])
        self.assertEqual(summary["matched"], 1)
        self.assertEqual(summary["candidate_counts"]["attempted"], 5)
        self.assertEqual(summary["candidate_counts"]["missing"], 2)
        self.assertEqual(summary["baseline_counts"]["missing"], 1)
        self.assertEqual([e["reason"] for e in summary["excluded"]],
                         ["incomplete", "suspect_clock", "unmatched_inputs", "incorrect",
                          "missing", "missing"])
        self.assertEqual([a["reason"] for a in summary["alerts"]], ["timeout", "critical_miss"])
        self.assertNotIn("sealed", json.dumps(summary))

    def test_fail_closed_on_unplanned_duplicate_or_invalid_observations(self):
        with self.assertRaises(ValueError):
            mr.paired_summary([], [row("a")], planned=["b"])
        with self.assertRaises(ValueError):
            mr.paired_summary([row("a"), row("a")], [row("a")])
        for value in (None, False, -1, float("nan"), float("inf")):
            self.assertFalse(mr.paired_summary([row("a")], [row("a", value)])["graded"])
