"""Tests for the lane readiness oracle: a verdict must replay, or it is a claim.

Every case here is a shape the estate actually produced on 2026-12-25, or a
shape that would have hidden the truth if the oracle were written carelessly.
"""
import json
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import serve_readiness as sr  # noqa: E402

LANES = ["gpu-local", "gpu-rail", "gpu-sov", "cpu-box"]
MODEL = "kimi-k3.1-pro:cloud"
FIXTURE = ROOT / "samples" / "rail_lanes_20261225.jsonl"


def rows(spec):
    """spec: list of (t, lane, code[, ms]) -> log rows."""
    out = []
    for item in spec:
        t, lane, code = item[0], item[1], item[2]
        ms = item[3] if len(item) > 3 else 100
        out.append({"t": t, "lane": lane, "code": code, "ms": ms, "model": MODEL, "door": "gate"})
    return out


def green_window():
    return rows([
        ("2026-12-25T19:31:02Z", "gpu-local", 200, 290),
        ("2026-12-25T19:31:03Z", "gpu-rail", 200, 327),
        ("2026-12-25T19:31:04Z", "gpu-sov", 200, 406),
        ("2026-12-25T19:31:05Z", "cpu-box", 200, 373),
    ])


class FixtureReplay(unittest.TestCase):
    """The published 2026-12-25 flip, replayed from one log at two instants."""

    @classmethod
    def setUpClass(cls):
        cls.log = [json.loads(l) for l in FIXTURE.read_text().splitlines() if l.strip()]

    def test_green_at_1931(self):
        v = sr.evaluate(self.log, LANES, "2026-12-25T19:31:10Z", horizon_s=600, required_model=MODEL)
        self.assertEqual(v["verdict"], "GREEN")
        self.assertEqual(v["serving_lanes"], sorted(LANES))
        self.assertEqual(v["samples_used"], 4)

    def test_blocked_at_1905_names_the_three_auth_lanes(self):
        v = sr.evaluate(self.log, LANES, "2026-12-25T19:05:00Z", horizon_s=600, required_model=MODEL)
        self.assertEqual(v["verdict"], "BLOCKED")
        self.assertEqual(v["blocking"]["auth"], ["gpu-local", "gpu-rail", "gpu-sov"])
        self.assertEqual(v["serving_lanes"], ["cpu-box"])

    def test_same_log_cannot_be_green_and_blocked_at_once(self):
        """The two readings differ in `now`, not in the evidence: that is the lesson."""
        early = sr.evaluate(self.log, LANES, "2026-12-25T19:05:00Z", horizon_s=600)
        late = sr.evaluate(self.log, LANES, "2026-12-25T19:31:10Z", horizon_s=600)
        self.assertNotEqual(early["verdict"], late["verdict"])
        self.assertNotEqual(early["evidence_sha256"], late["evidence_sha256"])

    def test_replay_is_stable(self):
        a = sr.evaluate(self.log, LANES, "2026-12-25T19:31:10Z", horizon_s=600, required_model=MODEL)
        b = sr.evaluate(list(reversed(self.log)), LANES, "2026-12-25T19:31:10Z",
                        horizon_s=600, required_model=MODEL)
        self.assertEqual(a, b)


class Freshness(unittest.TestCase):
    def test_stale_evidence_is_not_evidence(self):
        log = rows([("2026-12-25T19:00:00Z", "gpu-local", 200, 290)])
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:20:00Z", horizon_s=600)
        self.assertEqual(v["verdict"], "UNPROVEN")
        self.assertEqual(v["unproven_lanes"], {"gpu-local": "stale"})
        self.assertEqual(v["lanes"]["gpu-local"]["age_s"], 1200.0)

    def test_horizon_boundary_is_inclusive(self):
        log = rows([("2026-12-25T18:00:00Z", "gpu-local", 200, 290)])
        self.assertEqual(sr.evaluate(log, ["gpu-local"], "2026-12-25T18:10:00Z", horizon_s=600)["verdict"], "GREEN")
        self.assertEqual(sr.evaluate(log, ["gpu-local"], "2026-12-25T18:10:01Z", horizon_s=600)["verdict"], "UNPROVEN")

    def test_never_probed_is_named_not_thin(self):
        log = green_window()[:3]
        v = sr.evaluate(log, LANES, "2026-12-25T19:31:10Z", horizon_s=600)
        self.assertEqual(v["verdict"], "UNPROVEN")
        self.assertEqual(v["unproven_lanes"], {"cpu-box": "never_probed"})
        self.assertIn("cpu-box", v["lanes"])

    def test_empty_log_is_unproven_for_every_lane(self):
        v = sr.evaluate([], LANES, "2026-12-25T19:31:10Z", horizon_s=600)
        self.assertEqual(v["verdict"], "UNPROVEN")
        self.assertEqual(set(v["unproven_lanes"]), set(LANES))
        self.assertIsNone(v["window_span_s"])
        self.assertIsNone(v["evidence_sha256"])
        self.assertEqual(v["samples_used"], 0)


class NewestWins(unittest.TestCase):
    def test_restart_mid_cycle_newest_401_blocks_despite_older_200(self):
        log = rows([
            ("2026-12-25T19:20:00Z", "gpu-local", 200, 290),
            ("2026-12-25T19:30:00Z", "gpu-local", 401, 12),
        ])
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:00Z", horizon_s=600)
        self.assertEqual(v["verdict"], "BLOCKED")
        self.assertEqual(v["lanes"]["gpu-local"]["code"], 401)
        self.assertEqual(v["samples_used"], 1)

    def test_recovery_is_allowed_and_flagged(self):
        log = rows([
            ("2026-12-25T19:25:00Z", "gpu-local", 401, 12),
            ("2026-12-25T19:30:00Z", "gpu-local", 200, 290),
        ])
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:00Z", horizon_s=600)
        self.assertEqual(v["verdict"], "GREEN")
        self.assertTrue(v["lanes"]["gpu-local"]["recovered"])

    def test_recovery_outside_horizon_is_not_flagged(self):
        log = rows([
            ("2026-12-25T18:00:00Z", "gpu-local", 401, 12),
            ("2026-12-25T19:30:00Z", "gpu-local", 200, 290),
        ])
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:00Z", horizon_s=600)
        self.assertEqual(v["verdict"], "GREEN")
        self.assertNotIn("recovered", v["lanes"]["gpu-local"])


class Refusals(unittest.TestCase):
    def test_contradiction_refuses_the_whole_log(self):
        log = rows([
            ("2026-12-25T19:31:02Z", "gpu-local", 200, 290),
            ("2026-12-25T19:31:02Z", "gpu-local", 401, 290),
        ])
        with self.assertRaises(sr.ReadinessError) as ctx:
            sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", horizon_s=600)
        self.assertEqual(ctx.exception.code, "CONTRADICTION")

    def test_duplicate_identical_rows_are_not_a_contradiction(self):
        log = rows([
            ("2026-12-25T19:31:02Z", "gpu-local", 200, 290),
            ("2026-12-25T19:31:02Z", "gpu-local", 200, 290),
        ])
        self.assertEqual(sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600)["verdict"], "GREEN")

    def test_naive_timestamp_is_refused(self):
        log = [{"t": "2026-12-25T19:31:02", "lane": "gpu-local", "code": 200, "ms": 290}]
        with self.assertRaises(sr.ReadinessError) as ctx:
            sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600)
        self.assertEqual(ctx.exception.code, "CLOCK_UNQUALIFIED")

    def test_future_rows_are_dropped_and_disclosed_on_replay(self):
        """Replaying an old verdict from a full log must not be refused by rows
        that had not happened yet, and must not silently swallow them either."""
        log = rows([("2026-12-25T19:40:00Z", "gpu-local", 200, 290)])
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600, skew_allow_s=5)
        self.assertEqual(v["verdict"], "UNPROVEN")
        self.assertEqual(v["unproven_lanes"], {"gpu-local": "never_probed"})
        self.assertEqual(len(v["ignored_future"]), 1)
        self.assertEqual(v["ignored_future"][0]["ahead_s"], 530.0)
        self.assertEqual(v["probes_read"], 1)

    def test_strict_future_refuses_a_writer_from_the_future(self):
        log = rows([("2026-12-25T19:40:00Z", "gpu-local", 200, 290)])
        with self.assertRaises(sr.ReadinessError) as ctx:
            sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600,
                        skew_allow_s=5, strict_future=True)
        self.assertEqual(ctx.exception.code, "CLOCK_SKEW")

    def test_future_sample_within_skew_is_used_and_aged_at_zero(self):
        log = rows([("2026-12-25T19:31:14Z", "gpu-local", 200, 290)])
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600, skew_allow_s=5)
        self.assertEqual(v["verdict"], "GREEN")
        self.assertEqual(v["lanes"]["gpu-local"]["age_s"], 0.0)
        self.assertEqual(v["ignored_future"], [])

    def test_no_required_lanes_is_refused(self):
        with self.assertRaises(sr.ReadinessError) as ctx:
            sr.evaluate(green_window(), [], "2026-12-25T19:31:10Z", 600)
        self.assertEqual(ctx.exception.code, "NO_REQUIRED_LANES")

    def test_bad_code_and_ms_are_refused(self):
        for bad in ({"t": "2026-12-25T19:31:02Z", "lane": "gpu-local", "code": "200"},
                    {"t": "2026-12-25T19:31:02Z", "lane": "gpu-local", "code": True},
                    {"t": "2026-12-25T19:31:02Z", "lane": "gpu-local", "code": 200, "ms": -1},
                    {"t": "2026-12-25T19:31:02Z", "lane": "", "code": 200}):
            with self.subTest(bad=bad), self.assertRaises(sr.ReadinessError):
                sr.evaluate([bad], ["gpu-local"], "2026-12-25T19:31:10Z", 600)


class StatusClasses(unittest.TestCase):
    def test_429_is_throttled_not_green(self):
        log = rows([("2026-12-25T19:31:02Z", "gpu-local", 429, 12)])
        self.assertEqual(sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600)["verdict"], "THROTTLED")

    def test_5xx_is_red(self):
        log = rows([("2026-12-25T19:31:02Z", "gpu-local", 503, 12)])
        self.assertEqual(sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600)["verdict"], "RED")

    def test_zero_means_transport(self):
        log = rows([("2026-12-25T19:31:02Z", "gpu-local", 0, None)])
        self.assertEqual(sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600)["verdict"], "RED")

    def test_404_is_http_error_not_green(self):
        log = rows([("2026-12-25T19:31:02Z", "gpu-local", 404, 12)])
        self.assertEqual(sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600)["verdict"], "RED")

    def test_right_model_wrong_model(self):
        log = rows([("2026-12-25T19:31:02Z", "gpu-local", 200, 290)])
        log[0]["model"] = "qwen3:8b"
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600, required_model=MODEL)
        self.assertEqual(v["verdict"], "MODEL_MISMATCH")
        self.assertIn("gpu-local", v["blocking"]["model_mismatch"])

    def test_routing_tag_stripped_echo_is_serving_and_disclosed(self):
        """Measured 2026-12-25T23:00:28Z: a :cloud request answered "kimi-k3.1-pro".

        The tag is a routing tag ollama consumes, so a strict compare calls a
        serving lane a mismatch. Accepting it silently would be a bandaid; the
        lane record has to say the echo came back tag-stripped.
        """
        log = rows([("2026-12-25T19:31:02Z", "gpu-local", 200, 353)])
        log[0]["model"] = "kimi-k3.1-pro"
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600, required_model=MODEL)
        self.assertEqual(v["verdict"], "GREEN")
        self.assertTrue(v["lanes"]["gpu-local"].get("model_tag_stripped"))

    def test_same_stem_other_tag_is_still_a_mismatch(self):
        log = rows([("2026-12-25T19:31:02Z", "gpu-local", 200, 353)])
        log[0]["model"] = "kimi-k3.1-pro:q4"
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600, required_model=MODEL)
        self.assertEqual(v["verdict"], "MODEL_MISMATCH")

    def test_variant_tags_are_required_in_serving_evidence(self):
        for required, seen in (("qwen3:8b", "qwen3"), ("qwen3:q4", "qwen3"),
                               ("qwen3:latest", "qwen3"), ("qwen3:cloud:8b", "qwen3"),
                               ("registry:5000/qwen3:8b", "registry")):
            with self.subTest(required=required, seen=seen):
                log = rows([("2026-12-25T19:31:02Z", "gpu-local", 200, 353)])
                log[0]["model"] = seen
                result = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z",
                                     600, required_model=required)
                self.assertEqual(result["verdict"], "MODEL_MISMATCH")
                self.assertNotIn("model_tag_stripped", result["lanes"]["gpu-local"])
                self.assertTrue(sr.model_matches(required, required))

    def test_registry_port_is_part_of_the_model_identity(self):
        self.assertTrue(sr.model_matches("registry:5000/kimi", "registry:5000/kimi:cloud"))
        self.assertFalse(sr.model_matches("registry", "registry:5000/kimi:cloud"))

    def test_exact_echo_is_not_flagged_as_stripped(self):
        log = rows([("2026-12-25T19:31:02Z", "gpu-local", 200, 353)])
        v = sr.evaluate(log, ["gpu-local"], "2026-12-25T19:31:10Z", 600, required_model=MODEL)
        self.assertNotIn("model_tag_stripped", v["lanes"]["gpu-local"])

    def test_model_matches_requires_identical_stem(self):
        self.assertTrue(sr.model_matches("kimi-k3.1-pro", MODEL))
        self.assertFalse(sr.model_matches("kimi-k3.2-pro", MODEL))
        self.assertFalse(sr.model_matches("kimi-k3.1-pro:q4", MODEL))
        self.assertFalse(sr.model_matches(None, MODEL))

    def test_unproven_dominates_blocked_but_still_reports_what_was_seen(self):
        log = rows([
            ("2026-12-25T19:31:02Z", "gpu-local", 401, 12),
            ("2026-12-25T19:00:00Z", "gpu-rail", 200, 327),
        ])
        v = sr.evaluate(log, ["gpu-local", "gpu-rail"], "2026-12-25T19:31:10Z", 600)
        self.assertEqual(v["verdict"], "UNPROVEN")
        self.assertEqual(v["unproven_lanes"], {"gpu-rail": "stale"})
        self.assertEqual(v["blocking"]["auth"], ["gpu-local"])


class Rotation(unittest.TestCase):
    def test_one_lane_per_cycle_inside_horizon(self):
        p = sr.plan_soundness(LANES, cycle_s=60, horizon_s=600)
        self.assertTrue(p["sound"])
        self.assertEqual(p["worst_case_age_s"], 240)
        self.assertEqual(p["recommendation"], "one lane per cycle")

    def test_one_lane_per_cycle_outside_horizon_is_refused(self):
        """The gate's TTL is 600 s; a 300 s cycle over four lanes is unsound."""
        p = sr.plan_soundness(LANES, cycle_s=300, horizon_s=600)
        self.assertFalse(p["sound"])
        self.assertEqual(p["worst_case_age_s"], 1200)
        self.assertEqual(p["margin_s"], -600)
        self.assertEqual(p["recommendation"], "every lane every cycle")

    def test_boundary_cycle_is_sound(self):
        self.assertTrue(sr.plan_soundness(LANES, cycle_s=150, horizon_s=600)["sound"])
        self.assertFalse(sr.plan_soundness(LANES, cycle_s=150.5, horizon_s=600)["sound"])


class Properties(unittest.TestCase):
    """No GREEN unless every required lane has fresh serving evidence."""

    T0 = 1_766_000_000  # fixed epoch, deterministic

    def _row(self, rng, lane, offset):
        import datetime as dt
        ts = self.T0 + offset
        return {
            "t": dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "lane": lane,
            "code": rng.choice([200, 200, 200, 200, 401, 403, 429, 500, 0, 404]),
            "ms": rng.randint(1, 900),
            "model": MODEL if rng.random() < 0.9 else "qwen3:8b",
        }

    def _log(self, rng):
        """One pass over every lane inside the horizon, then noise of any shape."""
        log = []
        lanes = list(LANES)
        rng.shuffle(lanes)
        skipped = rng.choice(lanes) if rng.random() < 0.30 else None
        stalish = rng.choice(lanes) if rng.random() < 0.30 else None
        for lane in lanes:
            if lane == skipped:
                continue
            offset = rng.randint(-2000, -700) if lane == stalish else rng.randint(-500, 0)
            log.append(self._row(rng, lane, offset))
        for _ in range(rng.randint(0, 6)):
            log.append(self._row(rng, rng.choice(LANES), rng.randint(-4000, 400)))
        return log

    def test_no_free_green_over_random_logs(self):
        import datetime as dt
        now = dt.datetime.fromtimestamp(1_766_000_000, dt.timezone.utc)
        seen = set()
        refused = 0
        for seed in range(2000):
            rng = random.Random(seed)
            log = self._log(rng)
            now_iso = now.isoformat().replace("+00:00", "Z")
            try:
                v = sr.evaluate(log, LANES, now_iso, horizon_s=600, required_model=MODEL)
            except sr.ReadinessError as exc:
                self.assertEqual(exc.code, "CONTRADICTION")
                refused += 1
                continue
            seen.add(v["verdict"])
            if v["verdict"] != "GREEN":
                continue
            newest = {}
            for row in log:
                ts = sr.parse_ts(row["t"])
                if (ts - now).total_seconds() > 5:  # same filter the oracle applies
                    continue
                lane = row["lane"]
                if lane not in newest or ts > newest[lane]["t"]:
                    newest[lane] = {**row, "t": ts}
            for lane in LANES:
                self.assertIn(lane, newest, "GREEN with lane %s never probed, seed %d" % (lane, seed))
                row = newest[lane]
                self.assertEqual(row["code"], 200, "seed %d lane %s" % (seed, lane))
                self.assertEqual(row["model"], MODEL, "seed %d lane %s" % (seed, lane))
                age = (now - row["t"]).total_seconds()
                self.assertLessEqual(age, 600, "GREEN on stale lane %s, seed %d" % (lane, seed))
        self.assertIn("GREEN", seen)
        self.assertIn("UNPROVEN", seen)
        self.assertGreater(refused, 0, "the generator never produced a contradictory log to refuse")

    def test_verdict_is_order_independent(self):
        rng = random.Random(7)
        for seed in range(200):
            log = self._log(random.Random(seed))
            a = sr.evaluate(log, LANES, "2026-12-25T19:31:10Z", 600, required_model=MODEL)
            shuffled = list(log)
            rng.shuffle(shuffled)
            b = sr.evaluate(shuffled, LANES, "2026-12-25T19:31:10Z", 600, required_model=MODEL)
            self.assertEqual(a, b, "seed %d" % seed)

    def test_evidence_hash_tracks_the_rows_not_the_order(self):
        a = sr.evaluate(green_window(), LANES, "2026-12-25T19:31:10Z", 600)
        b = sr.evaluate(list(reversed(green_window())), LANES, "2026-12-25T19:31:10Z", 600)
        self.assertEqual(a["evidence_sha256"], b["evidence_sha256"])
        tampered = green_window()
        tampered[0]["code"] = 401
        c = sr.evaluate(tampered, LANES, "2026-12-25T19:31:10Z", 600)
        self.assertNotEqual(a["evidence_sha256"], c["evidence_sha256"])

    def test_module_reads_no_clock(self):
        """`now` is an argument. A verdict that reads its own clock cannot replay."""
        source = (ROOT / "serve_readiness.py").read_text()
        for forbidden in ("time.time", "datetime.now", "utcnow", "date.today"):
            self.assertNotIn(forbidden, source, "verdict must not read the clock: %s" % forbidden)


if __name__ == "__main__":
    unittest.main(verbosity=2)
