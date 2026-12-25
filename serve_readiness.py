#!/usr/bin/env python3
"""serve_readiness.py - recompute a lane readiness verdict from the raw probe log.

The claim under test: "the estate is GREEN" is a statement about a *window*,
not about the estate. On 2026-12-25 the SZL rail gate published GREEN at 19:31Z
(`required_serving_model 2, thin false`, four lanes answering a token in
290/327/406/373 ms) while three of those same lanes had answered 401 at 19:0xZ
with no credential or config change in between. Both readings were produced by
the same gate, and neither could be replayed afterwards: the verdict was an
aggregate over samples of mixed age, and the samples themselves were never
published.

This module makes a verdict a pure function of `(log, now, horizon)`:

  - a lane whose newest evidence is a 401/403 can never contribute to a GREEN;
  - a lane whose newest evidence is older than the horizon is not evidence,
    so the verdict is UNPROVEN, never GREEN;
  - a lane that was never probed is named, so round-robin starvation cannot
    hide as "thin";
  - the exact rows behind a verdict are listed and hashed, so the verdict can
    be recomputed from the published log by someone who does not trust us.

A verdict is reproduced by re-running with the original `--now`. That is the
whole point: AMBER->GREEN and GREEN->AMBER both replay.

stdlib only. exit 0 = GREEN, 1 = not GREEN, 2 = unreadable or self-contradictory.
Nothing is repaired.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone

OK_CODES = (200,)
AUTH_CODES = (401, 403)
THROTTLE_CODES = (429,)
DEFAULT_HORIZON_S = 600
DEFAULT_SKEW_ALLOW_S = 5

class ReadinessError(Exception):
    """Refusal to compute a verdict. Never swallowed into a verdict."""

    def __init__(self, code, detail):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail


def parse_ts(value, field="t"):
    """Parse an ISO-8601 timestamp. A naive timestamp is refused.

    A wall-clock reading with no offset is a claim about a clock nobody named,
    so it cannot anchor a freshness horizon.
    """
    if not isinstance(value, str) or not value.strip():
        raise ReadinessError("UNREADABLE", "%s is not a timestamp: %r" % (field, value))
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        ts = datetime.fromisoformat(raw)
    except ValueError:
        raise ReadinessError("UNREADABLE", "%s is not ISO-8601: %r" % (field, value))
    if ts.tzinfo is None:
        raise ReadinessError("CLOCK_UNQUALIFIED", "%s has no UTC offset: %r" % (field, value))
    return ts.astimezone(timezone.utc)


def normalise(row, index):
    """Validate one log row into (lane, model, code, ms, t, door)."""
    if not isinstance(row, dict):
        raise ReadinessError("UNREADABLE", "row %d is not an object" % index)
    lane = row.get("lane")
    if not isinstance(lane, str) or not lane.strip():
        raise ReadinessError("UNREADABLE", "row %d has no lane" % index)
    code = row.get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        raise ReadinessError("UNREADABLE", "row %d code is not an integer: %r" % (index, code))
    if code < 0 or code > 599:
        raise ReadinessError("UNREADABLE", "row %d code out of range: %r" % (index, code))
    ms = row.get("ms")
    if ms is not None and (isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms < 0):
        raise ReadinessError("UNREADABLE", "row %d ms is not a non-negative number: %r" % (index, ms))
    ts = parse_ts(row.get("t"), "row %d t" % index)
    model = row.get("model")
    if model is not None and not isinstance(model, str):
        raise ReadinessError("UNREADABLE", "row %d model is not a string" % index)
    return {
        "lane": lane.strip(),
        "model": model,
        "code": code,
        "ms": ms,
        "t": ts,
        "at": ts.isoformat().replace("+00:00", "Z"),
        "door": row.get("door"),
    }


def load_samples(rows):
    """Normalise rows and refuse a log that contradicts itself.

    Two rows claiming the same lane at the same instant with different outcomes
    are not evidence of either outcome, so the whole log is refused rather than
    resolved in whichever order the file happened to be written.
    """
    samples = [normalise(row, i) for i, row in enumerate(rows)]
    seen = {}
    for s in samples:
        key = (s["lane"], s["t"])
        prior = seen.get(key)
        if prior is None:
            seen[key] = s
            continue
        if (prior["code"], prior["ms"]) != (s["code"], s["ms"]):
            raise ReadinessError(
                "CONTRADICTION",
                "%s at %s logged as both code %s/ms %s and code %s/ms %s"
                % (s["lane"], s["at"], prior["code"], prior["ms"], s["code"], s["ms"]),
            )
    return samples


def model_matches(seen, required):
    """Compare a serving model name with the required one, tag-aware.

    Ollama echoes the model without a routing tag it consumed (`:cloud`), so a
    strict compare reports a mismatch on a lane that is serving exactly what was
    asked for. Only the literal :cloud suffix may be omitted by the router,
    and the lane record carries `model_tag_stripped` so the relaxation stays
    visible in the evidence instead of hiding inside a comparison.
    """
    if seen is None or required is None:
        return seen == required
    if seen == required:
        return True
    if not isinstance(required, str) or not isinstance(seen, str):
        return False
    stem, separator, tag = required.rpartition(":")
    return bool(separator and stem and tag == "cloud" and seen == stem)


def classify(sample, required_model=None):
    """Map one sample to a lane reason. Auth outranks transport, by design."""
    code = sample["code"]
    if required_model and not model_matches(sample["model"], required_model):
        return "model_mismatch"
    if code in OK_CODES:
        return "serving"
    if code in AUTH_CODES:
        return "auth"
    if code in THROTTLE_CODES:
        return "throttled"
    if code == 0 or code >= 500:
        return "transport"
    return "http_error"


def evidence_sha256(used):
    """Hash the evidence a verdict rests on, canonically and order-independently.

    No evidence has no hash: an empty digest would look like a hash of something.
    """
    if not used:
        return None
    canon = sorted(
        (
            {"lane": s["lane"], "t": s["at"], "code": s["code"], "ms": s["ms"], "model": s["model"]}
            for s in used
        ),
        key=lambda r: (r["lane"], r["t"], r["code"]),
    )
    blob = "\n".join(json.dumps(r, sort_keys=True, separators=(",", ":")) for r in canon)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def evaluate(rows, required, now, horizon_s=DEFAULT_HORIZON_S,
             required_model=None, skew_allow_s=DEFAULT_SKEW_ALLOW_S, strict_future=False):
    """Compute the verdict. Pure: no clock reads, no I/O, no repair.

    Rows timestamped after `now + skew_allow_s` are not evidence about `now`;
    they are dropped from the verdict and counted under `ignored_future`, so a
    historical verdict can be replayed from the full log while nothing is
    silently discarded. Live callers pass strict_future=True, where a row from
    the future is a broken writer and the log is refused instead.
    """
    lanes = sorted({l.strip() for l in required if isinstance(l, str) and l.strip()})
    if not lanes:
        raise ReadinessError("NO_REQUIRED_LANES", "a verdict over zero lanes is not a verdict")
    if isinstance(horizon_s, bool) or not isinstance(horizon_s, (int, float)) or horizon_s <= 0:
        raise ReadinessError("BAD_HORIZON", "horizon_s must be a positive number: %r" % (horizon_s,))
    if isinstance(skew_allow_s, bool) or not isinstance(skew_allow_s, (int, float)) or skew_allow_s < 0:
        raise ReadinessError("BAD_SKEW", "skew_allow_s must be non-negative: %r" % (skew_allow_s,))
    now_ts = parse_ts(now, "now")

    samples = load_samples(rows)
    by_lane = {lane: [] for lane in lanes}
    ignored_future = []
    for s in samples:
        ahead = (s["t"] - now_ts).total_seconds()
        if ahead > skew_allow_s:
            if strict_future:
                raise ReadinessError(
                    "CLOCK_SKEW",
                    "%s sample at %s is %.1fs after the verdict instant (allow %ss)"
                    % (s["lane"], s["at"], ahead, skew_allow_s),
                )
            ignored_future.append({"lane": s["lane"], "at": s["at"], "code": s["code"],
                                   "ahead_s": round(ahead, 3)})
            continue
        by_lane.setdefault(s["lane"], []).append(s)
    for lane, group in by_lane.items():
        group.sort(key=lambda s: s["t"])

    per_lane = {}
    used = []
    blocking = {"auth": [], "transport": [], "throttled": [], "http_error": [], "model_mismatch": []}
    unproven = {}

    for lane in lanes:
        group = by_lane.get(lane, [])
        if not group:
            per_lane[lane] = {"reason": "never_probed", "code": None, "ms": None,
                              "age_s": None, "at": None, "model": None, "samples": 0}
            unproven[lane] = "never_probed"
            continue
        newest = group[-1]
        age = (now_ts - newest["t"]).total_seconds()
        if age < -skew_allow_s:
            raise ReadinessError(
                "CLOCK_SKEW",
                "%s newest sample is %.1fs in the future (allow %ss)"
                % (lane, -age, skew_allow_s),
            )
        if age > horizon_s:
            per_lane[lane] = {"reason": "stale", "code": newest["code"], "ms": newest["ms"],
                              "age_s": round(age, 3), "at": newest["at"],
                              "model": newest["model"], "samples": len(group)}
            unproven[lane] = "stale"
            continue
        reason = classify(newest, required_model)
        per_lane[lane] = {"reason": reason, "code": newest["code"], "ms": newest["ms"],
                          "age_s": round(max(age, 0.0), 3), "at": newest["at"],
                          "model": newest["model"], "samples": len(group)}
        used.append(newest)
        if reason == "serving" and required_model and newest["model"] != required_model:
            per_lane[lane]["model_tag_stripped"] = True
        if reason != "serving":
            blocking[reason].append(lane)
        earlier_codes = {s["code"] for s in group if s["t"] >= now_ts - timedelta(seconds=horizon_s)}
        if reason == "serving" and len(earlier_codes - set(OK_CODES)) > 0:
            per_lane[lane]["recovered"] = True

    if unproven:
        verdict = "UNPROVEN"
        reason = "no fresh evidence for %d of %d required lanes" % (len(unproven), len(lanes))
    elif blocking["auth"]:
        verdict = "BLOCKED"
        reason = "auth refused by %s" % ",".join(sorted(blocking["auth"]))
    elif blocking["model_mismatch"]:
        verdict = "MODEL_MISMATCH"
        reason = "%s not serving %r" % (",".join(sorted(blocking["model_mismatch"])), required_model)
    elif blocking["transport"]:
        verdict = "RED"
        reason = "transport/5xx on %s" % ",".join(sorted(blocking["transport"]))
    elif blocking["http_error"]:
        verdict = "RED"
        reason = "unexpected status on %s" % ",".join(sorted(blocking["http_error"]))
    elif blocking["throttled"]:
        verdict = "THROTTLED"
        reason = "throttled (429) on %s" % ",".join(sorted(blocking["throttled"]))
    else:
        verdict = "GREEN"
        reason = "%d of %d required lanes served within the horizon" % (len(lanes), len(lanes))

    span = None
    if used:
        span = round((now_ts - min(s["t"] for s in used)).total_seconds(), 3)

    return {
        "verdict": verdict,
        "reason": reason,
        "verdict_at": now_ts.isoformat().replace("+00:00", "Z"),
        "horizon_s": horizon_s,
        "required": lanes,
        "required_model": required_model,
        "probes_read": len(samples),
        "ignored_future": sorted(ignored_future, key=lambda r: (r["at"], r["lane"])),
        "lanes_used": sorted(used and {s["lane"] for s in used} or set()),
        "samples_used": len(used),
        "window_span_s": span,
        "evidence_sha256": evidence_sha256(used),
        "lanes": per_lane,
        "unproven_lanes": unproven,
        "blocking": {k: sorted(v) for k, v in blocking.items() if v},
        "serving_lanes": sorted(l for l in lanes if per_lane.get(l, {}).get("reason") == "serving"),
    }


def plan_soundness(lanes, cycle_s, horizon_s=DEFAULT_HORIZON_S):
    """Is a one-lane-per-cycle rotation able to keep every lane inside the horizon?

    The gate probes one lane per cycle. With N lanes the worst-case age of a
    lane's newest sample is N * cycle_s, so a rotation is only sound while
    N * cycle_s <= horizon_s. Beyond that a GREEN can be assembled from evidence
    that is already too old to be evidence, which is exactly how a window reads
    as an estate. The fix is structural: probe every lane per cycle.
    """
    lanes = sorted({l for l in lanes if isinstance(l, str) and l.strip()})
    if not lanes:
        raise ReadinessError("NO_REQUIRED_LANES", "no lanes to plan")
    if cycle_s <= 0 or horizon_s <= 0:
        raise ReadinessError("BAD_PLAN", "cycle_s and horizon_s must be positive")
    worst_age = cycle_s * len(lanes)
    sound = worst_age <= horizon_s
    return {
        "sound": sound,
        "lanes": lanes,
        "n_lanes": len(lanes),
        "cycle_s": cycle_s,
        "horizon_s": horizon_s,
        "worst_case_age_s": worst_age,
        "recommendation": "one lane per cycle" if sound else "every lane every cycle",
        "margin_s": horizon_s - worst_age,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Recompute a lane readiness verdict from a probe log.")
    ap.add_argument("--samples", required=True, help="JSONL probe log")
    ap.add_argument("--require", required=True, help="comma-separated required lanes")
    ap.add_argument("--now", required=True, help="verdict instant, ISO-8601 with offset")
    ap.add_argument("--horizon", type=float, default=DEFAULT_HORIZON_S)
    ap.add_argument("--model", default=None, help="required serving model")
    ap.add_argument("--skew-allow", type=float, default=DEFAULT_SKEW_ALLOW_S)
    ap.add_argument("--strict-future", action="store_true",
                    help="refuse the log if any sample is after --now (use live)")
    ap.add_argument("--json", action="store_true", help="emit the full verdict object")
    args = ap.parse_args(argv)

    try:
        with open(args.samples, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
    except (OSError, json.JSONDecodeError) as exc:
        print("UNREADABLE: %s" % exc, file=sys.stderr)
        return 2

    try:
        verdict = evaluate(
            rows,
            args.require.split(","),
            args.now,
            horizon_s=args.horizon,
            required_model=args.model,
            skew_allow_s=args.skew_allow,
            strict_future=args.strict_future,
        )
    except ReadinessError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(verdict, indent=2, sort_keys=True))
    else:
        print("%s %s (%s)" % (verdict["verdict"], verdict["verdict_at"], verdict["reason"]))
        for lane in verdict["required"]:
            row = verdict["lanes"][lane]
            print("  %-12s %-14s code=%s ms=%s age=%ss" % (
                lane, row["reason"], row["code"], row["ms"], row["age_s"]))
        print("  evidence_sha256=%s window_span_s=%s ignored_future=%d" % (
            verdict["evidence_sha256"], verdict["window_span_s"], len(verdict["ignored_future"])))
    return 0 if verdict["verdict"] == "GREEN" else 1


if __name__ == "__main__":
    sys.exit(main())
