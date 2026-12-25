"""Tests for the receipt verifier: a published verdict must survive its own bytes."""
import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import receipt_replay as rr  # noqa: E402
import serve_readiness as sr  # noqa: E402


class HonestReceipt(unittest.TestCase):
    def test_baseline_receipt_is_consistent(self):
        result = rr.replay(rr.baseline())
        self.assertTrue(result["consistent"], result["mismatches"])
        self.assertEqual(result["claimed_verdict"], "GREEN")
        self.assertEqual(result["computed_verdict"], "GREEN")

    def test_receipt_carries_the_samples_it_used(self):
        doc = rr.baseline()
        self.assertEqual(len(doc["samples"]), 8)
        self.assertEqual(doc["claim"]["samples_used"], 4)
        self.assertEqual(doc["claim"]["serving_lanes"], ["cpu-box", "gpu-local", "gpu-rail", "gpu-sov"])

    def test_sample_order_does_not_change_the_verdict(self):
        doc = rr.baseline()
        shuffled = copy.deepcopy(doc)
        shuffled["samples"] = list(reversed(shuffled["samples"]))
        self.assertTrue(rr.replay(shuffled)["consistent"])

    def test_blocked_receipt_from_the_same_log_is_consistent(self):
        """The 19:05Z reading is as verifiable as the 19:31Z one."""
        path = ROOT / "samples" / "rail_lanes_20261225.jsonl"
        samples = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        doc = rr.build_receipt(samples, ["gpu-local", "gpu-rail", "gpu-sov", "cpu-box"],
                               "2026-12-25T19:05:00Z", 600, required_model="kimi-k3.1-pro:cloud")
        self.assertEqual(doc["claim"]["verdict"], "BLOCKED")
        self.assertTrue(rr.replay(doc)["consistent"])
        self.assertEqual(doc["claim"]["blocking"]["auth"], ["gpu-local", "gpu-rail", "gpu-sov"])


class Refusals(unittest.TestCase):
    def test_wrong_schema_is_refused(self):
        doc = rr.baseline()
        doc["schema"] = "szl.serve-readiness/0"
        with self.assertRaises(sr.ReadinessError) as ctx:
            rr.replay(doc)
        self.assertEqual(ctx.exception.code, "BAD_SCHEMA")

    def test_receipt_without_samples_is_refused(self):
        doc = rr.baseline()
        del doc["samples"]
        with self.assertRaises(sr.ReadinessError):
            rr.replay(doc)

    def test_claim_without_a_field_is_refused(self):
        doc = rr.baseline()
        del doc["claim"]["evidence_sha256"]
        with self.assertRaises(sr.ReadinessError):
            rr.replay(doc)

    def test_contradictory_samples_refuse_the_receipt(self):
        doc = rr.baseline()
        twin = dict(doc["samples"][-1])
        twin["code"] = 500
        doc["samples"].append(twin)
        with self.assertRaises(sr.ReadinessError) as ctx:
            rr.replay(doc)
        self.assertEqual(ctx.exception.code, "CONTRADICTION")


class TamperSuite(unittest.TestCase):
    def test_every_tamper_is_caught(self):
        result = rr.selftest()
        self.assertTrue(result["ok"], result["escaped"])
        self.assertEqual(result["tampers"], len(rr.TAMPERS))
        self.assertEqual(result["caught"], len(rr.TAMPERS))
        self.assertTrue(result["honest_receipts_clean"])

    def test_specific_tampers_land_on_the_right_field(self):
        expectations = {
            "verdict_flipped": "claim.verdict",
            "evidence_hash_altered": "claim.evidence_sha256",
            "lane_renamed": "claim.verdict",
            "sample_code_rewritten": "claim.verdict",
            "lane_removed": "claim.verdict",
            "model_swapped": "claim.verdict",
        }
        for name, path in expectations.items():
            with self.subTest(tamper=name):
                result = rr.replay(rr._mutate(*rr.TAMPERS[name]))
                paths = [m["path"] for m in result["mismatches"]]
                self.assertIn(path, paths)

    def test_stale_receipt_is_unproven_and_replays(self):
        doc = rr.baseline("stale")
        self.assertEqual(doc["claim"]["verdict"], "UNPROVEN")
        self.assertTrue(rr.replay(doc)["consistent"])
        self.assertIsNone(doc["claim"]["evidence_sha256"])

    def test_horizon_loosening_is_caught_on_a_stale_receipt(self):
        result = rr.replay(rr._mutate(*rr.TAMPERS["horizon_loosened"]))
        self.assertFalse(result["consistent"])
        self.assertEqual(result["computed_verdict"], "GREEN")

    def test_latency_tamper_is_caught_by_the_evidence_hash(self):
        result = rr.replay(rr._mutate(*rr.TAMPERS["sample_latency_rewritten"]))
        paths = [m["path"] for m in result["mismatches"]]
        self.assertEqual(paths, ["claim.evidence_sha256"])

    def test_uncaught_tamper_makes_selftest_fail(self):
        """The selftest must be able to fail: a no-op tamper escapes."""
        original = dict(rr.TAMPERS)
        try:
            rr.TAMPERS["noop"] = ("green", lambda d: None)
            result = rr.selftest()
            self.assertFalse(result["ok"], "a no-op tamper must break the selftest")
            self.assertEqual(result["escaped"], ["noop"])
        finally:
            rr.TAMPERS.clear()
            rr.TAMPERS.update(original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
