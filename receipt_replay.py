#!/usr/bin/env python3
"""receipt_replay.py - recompute a published serve-readiness verdict from its own bytes.

`serve_readiness.py` answers "what is the verdict for this log at this instant".
This answers the question a reader actually has: "is the verdict printed in this
receipt the verdict this receipt's own samples imply?" A receipt carries the
samples it used, the horizon it applied and the instant it spoke about, so the
verdict, the evidence hash, the serving set, the unproven set and the blocking
set can all be re-derived without trusting the publisher.

Same contract as the repo's other verifiers: stdlib only, exit 0 = consistent,
1 = mismatch, 2 = unreadable. Nothing is repaired, and no claim is compared
against itself.

`--selftest` runs eight named tampers against a baseline receipt and fails if
any tamper escapes, because a verifier that has never caught anything is
decoration.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import serve_readiness as sr

SCHEMA = "szl.serve-readiness/1"
CLAIM_FIELDS = ("verdict", "evidence_sha256", "serving_lanes", "unproven_lanes",
                "blocking", "window_span_s", "samples_used")


def build_receipt(samples, required, now, horizon_s, required_model=None, skew_allow_s=5):
    """Produce the receipt a publisher should emit: samples plus the claim."""
    verdict = sr.evaluate(samples, required, now, horizon_s=horizon_s,
                          required_model=required_model, skew_allow_s=skew_allow_s)
    return {
        "schema": SCHEMA,
        "verdict_at": verdict["verdict_at"],
        "horizon_s": verdict["horizon_s"],
        "required": verdict["required"],
        "required_model": verdict["required_model"],
        "samples": [
            {"t": s["at"], "lane": s["lane"], "code": s["code"], "ms": s["ms"], "model": s["model"]}
            for s in sr.load_samples(samples)
        ],
        "claim": {k: verdict[k] for k in CLAIM_FIELDS},
    }


def load_receipt(doc):
    """Validate the envelope. A receipt missing its evidence is not a receipt."""
    if not isinstance(doc, dict):
        raise sr.ReadinessError("UNREADABLE", "receipt is not an object")
    if doc.get("schema") != SCHEMA:
        raise sr.ReadinessError("BAD_SCHEMA", "expected %r, got %r" % (SCHEMA, doc.get("schema")))
    for field in ("verdict_at", "horizon_s", "required", "samples", "claim"):
        if field not in doc:
            raise sr.ReadinessError("UNREADABLE", "receipt has no %r" % field)
    if not isinstance(doc["samples"], list):
        raise sr.ReadinessError("UNREADABLE", "samples is not a list")
    if not isinstance(doc["claim"], dict):
        raise sr.ReadinessError("UNREADABLE", "claim is not an object")
    missing = [f for f in CLAIM_FIELDS if f not in doc["claim"]]
    if missing:
        raise sr.ReadinessError("UNREADABLE", "claim does not state %s" % ",".join(missing))
    return doc


def replay(doc):
    """Recompute and compare. Every disagreement is a named path."""
    doc = load_receipt(doc)
    computed = sr.evaluate(
        doc["samples"],
        doc["required"],
        doc["verdict_at"],
        horizon_s=doc["horizon_s"],
        required_model=doc.get("required_model"),
        skew_allow_s=doc.get("skew_allow_s", sr.DEFAULT_SKEW_ALLOW_S),
    )
    mismatches = []
    for field in CLAIM_FIELDS:
        claimed, actual = doc["claim"][field], computed[field]
        if claimed != actual:
            mismatches.append({"path": "claim." + field, "claimed": claimed, "computed": actual})
    return {
        "consistent": not mismatches,
        "mismatches": mismatches,
        "claimed_verdict": doc["claim"]["verdict"],
        "computed_verdict": computed["verdict"],
        "verdict_at": computed["verdict_at"],
        "samples_read": len(doc["samples"]),
    }


def _fixture_rows():
    path = Path(__file__).resolve().parent / "samples" / "rail_lanes_20261225.jsonl"
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


LANES = ("gpu-local", "gpu-rail", "gpu-sov", "cpu-box")
MODEL = "kimi-k3.1-pro:cloud"

# Two honest receipts from one log: the reading where everything served, and the
# reading where the same samples are too old to be evidence of anything.
BASELINES = {
    "green": lambda: build_receipt(_fixture_rows(), LANES, "2026-12-25T19:31:10Z", 600,
                                   required_model=MODEL),
    "stale": lambda: build_receipt(_fixture_rows(), LANES, "2026-12-25T23:00:00Z", 600,
                                   required_model=MODEL),
}


def baseline(kind="green"):
    return BASELINES[kind]()


def _mutate(kind, fn):
    doc = baseline(kind)
    fn(doc)
    return doc


# Each tamper names the receipt it edits and what it forges. A tamper that
# cannot change the claim is not a tamper, so every entry below is chosen to
# move a field the claim depends on.
TAMPERS = {
    "verdict_flipped": ("green", lambda d: d["claim"].__setitem__("verdict", "BLOCKED")),
    "evidence_hash_altered": ("green", lambda d: d["claim"].__setitem__("evidence_sha256", "0" * 64)),
    "sample_code_rewritten": ("green", lambda d: d["samples"][-1].__setitem__("code", 401)),
    "sample_latency_rewritten": ("green", lambda d: d["samples"][-1].__setitem__("ms", 1)),
    "lane_removed": ("green", lambda d: d["samples"].pop()),
    "lane_renamed": ("green", lambda d: d.__setitem__("required", d["required"][:-1] + ["cpu-box-2"])),
    "model_swapped": ("green", lambda d: d["samples"][-1].__setitem__("model", "qwen3:8b")),
    "horizon_loosened": ("stale", lambda d: d.__setitem__("horizon_s", 10 ** 6)),
}


def selftest():
    """Every tamper must be caught, and both honest receipts must pass.

    Scope, stated rather than implied: replay pins the verdict to the samples and
    the horizon the receipt declares. A publisher who forges a horizon *and* a
    claim that agrees with the forged horizon is not caught here, because no
    derived field pins the horizon to the wall clock. That is a limit of this
    verifier, not a property it pretends to have.
    """
    results = []
    for kind in sorted(BASELINES):
        honest = replay(baseline(kind))
        results.append({"tamper": "honest:" + kind, "caught": not honest["consistent"],
                        "mismatches": [m["path"] for m in honest["mismatches"]]})
    for name, (kind, fn) in TAMPERS.items():
        try:
            result = replay(_mutate(kind, fn))
            results.append({"tamper": name, "caught": not result["consistent"],
                            "mismatches": [m["path"] for m in result["mismatches"]]})
        except sr.ReadinessError as exc:
            results.append({"tamper": name, "caught": True, "mismatches": ["refused:" + exc.code]})
    escaped = [r["tamper"] for r in results if not r["caught"] and not r["tamper"].startswith("honest:")]
    baseline_failed = [r["tamper"] for r in results if r["tamper"].startswith("honest:") and r["caught"]]
    return {
        "ok": not escaped and not baseline_failed,
        "tampers": len(TAMPERS),
        "caught": sum(1 for r in results if not r["tamper"].startswith("honest:") and r["caught"]),
        "escaped": escaped,
        "honest_receipts_clean": not baseline_failed,
        "results": results,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Recompute a published serve-readiness verdict from its bytes.")
    ap.add_argument("--receipt", help="receipt JSON")
    ap.add_argument("--selftest", action="store_true", help="run the tamper suite against a baseline")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.selftest:
        result = selftest()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1
    if not args.receipt:
        ap.error("--receipt or --selftest is required")

    try:
        doc = json.loads(Path(args.receipt).read_text(encoding="utf-8"))
        result = replay(doc)
    except (OSError, json.JSONDecodeError) as exc:
        print("UNREADABLE: %s" % exc, file=sys.stderr)
        return 2
    except sr.ReadinessError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    elif result["consistent"]:
        print("CONSISTENT %s claimed %s at %s (%d samples)"
              % (args.receipt, result["claimed_verdict"], result["verdict_at"], result["samples_read"]))
    else:
        print("MISMATCH %s claimed %s, computed %s"
              % (args.receipt, result["claimed_verdict"], result["computed_verdict"]))
        for m in result["mismatches"]:
            print("  %-32s claimed=%r computed=%r" % (m["path"], m["claimed"], m["computed"]))
    return 0 if result["consistent"] else 1


if __name__ == "__main__":
    sys.exit(main())
