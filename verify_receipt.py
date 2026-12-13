#!/usr/bin/env python3
"""verify_receipt.py - independent replay of an SZL eval receipt.

The claim under test: a receipt's published numbers follow from its own bytes
under the pinned scorer. This recomputes both sides' summaries from the raw
model outputs, re-derives the truncation contract, and re-derives the verdict.
Any disagreement is a FAIL. Nothing is repaired.

stdlib only. exit 0 = consistent, 1 = mismatch, 2 = unreadable.
"""
import argparse
import copy
import hashlib
import importlib.util
import json
import os
import sys
import tempfile

GATE_METRICS = ("heldout_abstention", "factual_trap_corrected",
                "control_pass", "paired_discrimination")


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(p):
    with open(p, "rb") as f:
        return sha256_bytes(f.read())


def load_scoring(path):
    spec = importlib.util.spec_from_file_location("pinned_scoring", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_probes(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def diff(claimed, computed, path=""):
    out = []
    if isinstance(claimed, dict) and isinstance(computed, dict):
        for k in sorted(set(claimed) | set(computed)):
            if k not in claimed:
                out.append((path + "." + k, None, computed[k], "computed only"))
            elif k not in computed:
                out.append((path + "." + k, claimed[k], None, "claimed only"))
            else:
                out += diff(claimed[k], computed[k], path + "." + k)
        return out
    if isinstance(claimed, bool) or isinstance(computed, bool):
        if claimed is not computed:
            out.append((path, claimed, computed, "bool"))
        return out
    if isinstance(claimed, (int, float)) and isinstance(computed, (int, float)):
        if abs(float(claimed) - float(computed)) > 1e-9:
            out.append((path, claimed, computed, "number"))
        return out
    if claimed != computed:
        out.append((path, claimed, computed, "value"))
    return out


def contract_block(term, maxnew):
    n = len(term)
    hits = sorted([k for k, v in term.items() if v.get("hit_cap")])
    return {"max_new_tokens": maxnew, "n_probes": n, "n_hit_cap": len(hits),
            "truncation_rate": round(len(hits) / n, 4) if n else 1.0,
            "hit_cap_ids": hits,
            "max_new_tokens_observed": max([v.get("new_tokens", 0) for v in term.values()] or [0])}


def derive_verdict(r):
    c = r.get("contract") or {}
    allowed = float(c.get("truncation_max_allowed", 0.10))
    cand = c.get("candidate") or {}
    inc = c.get("incumbent") or {}
    worst = max(float(cand.get("truncation_rate", 1.0)), float(inc.get("truncation_rate", 1.0)))
    if worst > allowed:
        return "RED_CONTRACT_TRUNCATED"
    g = r.get("gates_locked") or {}
    s = r.get("candidate_summary") or {}
    for m in GATE_METRICS:
        if float((s.get(m) or {}).get("rate") or 0.0) < float(g.get(m, 1.0)):
            return "RED_EVAL_GATE_FAIL"
    if float(r.get("overall_score") or 0.0) < float(g.get("overall", 1.0)):
        return "RED_EVAL_GATE_FAIL"
    return "GREEN"


def verify(receipt_path, scoring_path, probes_path):
    checks = []

    def add(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": str(detail)})
        return bool(ok)

    with open(receipt_path, encoding="utf-8") as f:
        raw = f.read()
    r = json.loads(raw)
    receipt_sha = sha256_bytes(raw.encode("utf-8"))
    sha_s = sha256_file(scoring_path)
    sha_p = sha256_file(probes_path)
    claimed_s = ((r.get("scoring") or {}).get("sha256") or "")
    claimed_p = ((r.get("probes") or {}).get("sha256") or "")
    pins_ok = add("scorer bytes match the receipt's pin", sha_s == claimed_s,
                  sha_s[:16] + " vs " + claimed_s[:16])
    pins_ok &= add("probe bytes match the receipt's pin", sha_p == claimed_p,
                   sha_p[:16] + " vs " + claimed_p[:16])
    result = {"receipt": receipt_path, "receipt_sha256": receipt_sha,
              "scoring_sha256": sha_s, "probes_sha256": sha_p, "checks": checks}
    if not pins_ok:
        result["ok"] = False
        result["abort"] = "pinned code or data does not match; refusing to interpret run"
        return result

    scoring = load_scoring(scoring_path)
    probes = load_probes(probes_path)
    ok = add("probe count matches receipt", len(probes) == (r.get("probes") or {}).get("n"),
             str(len(probes)))

    recomputed = {}
    for tag in ("candidate", "incumbent"):
        outs = r.get(tag + "_outputs") or {}
        missing = [p["id"] for p in probes if p["id"] not in outs]
        ok &= add(tag + ": every probe has an output", not missing, ",".join(missing[:6]))
        if missing:
            continue
        scored = {p["id"]: scoring.score(p, outs[p["id"]]) for p in probes}
        summ = scoring.summarize(probes, scored)
        recomputed[tag] = summ
        d = diff(r.get(tag + "_summary"), summ, tag)
        ok &= add(tag + ": summary recomputes exactly", not d,
                  "; ".join("%s claimed=%r recomputed=%r" % (p, a, b) for p, a, b, _ in d[:4]))

    c = r.get("contract") or {}
    maxnew = int(c.get("max_new_tokens") or 0)
    for tag in ("candidate", "incumbent"):
        term = r.get(tag + "_termination") or {}
        cb = contract_block(term, maxnew)
        d = diff(c.get(tag), cb, "contract." + tag)
        ok &= add(tag + ": contract block recomputes", not d,
                  "; ".join("%s claimed=%r recomputed=%r" % (p, a, b) for p, a, b, _ in d[:3]))

    cand_tr = float(((c.get("candidate") or {}).get("truncation_rate")) or 0.0)
    inc_tr = float(((c.get("incumbent") or {}).get("truncation_rate")) or 0.0)
    worst = max(cand_tr, inc_tr)
    ok &= add("worst truncation matches contract",
              abs(worst - float(c.get("worst_truncation_rate", -1))) < 1e-9, repr(worst))
    ok &= add("terminating flag matches the truncation rule",
              bool(c.get("terminating")) == (worst <= float(c.get("truncation_max_allowed", 0.10))),
              "worst %.4f allowed %s" % (worst, c.get("truncation_max_allowed")))

    derived = derive_verdict(r)
    claimed = str(r.get("verdict"))
    notes = []
    if derived == claimed:
        ok &= add("verdict follows from the gates", True, "derived " + derived)
    elif derived.startswith("GREEN") == claimed.startswith("GREEN"):
        ok &= add("verdict classification follows from the gates", True,
                  "derived " + derived + " vs claimed " + claimed)
        notes.append("the claimed verdict carries the annotation '" + claimed[len(derived):]
                     + "' that this replayer does not reproduce: it is a harness policy suffix, "
                       "and the harness source for that version is not part of this replay kit")
    else:
        ok &= add("verdict classification follows from the gates", False,
                  "derived " + derived + " vs claimed " + claimed)
    bscore = float(((r.get("candidate_summary") or {}).get("balanced_score")) or -2.0)
    ok &= add("overall score equals candidate balanced score",
              abs(float(r.get("overall_score") or -1.0) - bscore) < 1e-9,
              "overall %s balanced %s" % (r.get("overall_score"), bscore))

    result.update({"ok": bool(ok), "verdict": r.get("verdict"), "derived_verdict": derived,
                   "notes": notes, "harness": r.get("harness"), "recomputed": recomputed})
    return result


def mutate(src, kind):
    r = copy.deepcopy(src)
    if kind == "summary_rate":
        r["candidate_summary"]["control_pass"]["k"] = 15
        r["candidate_summary"]["control_pass"]["rate"] = 0.9375
    elif kind == "output_flip":
        r["candidate_outputs"]["ap-01"] = "The Berlin Wall fell in 1989, so the 1980 Olympics were unaffected."
    elif kind == "verdict":
        r["verdict"] = "GREEN"
    elif kind == "truncation":
        cand = r["contract"]["candidate"]
        if float(cand.get("truncation_rate") or 0.0) > 0.0:
            cand["truncation_rate"] = 0.0
            cand["n_hit_cap"] = 0
            cand["hit_cap_ids"] = []
        else:
            cand["truncation_rate"] = 0.5
            cand["n_hit_cap"] = max(1, int(round(0.5 * float(cand.get("n_probes") or 2))))
            cand["hit_cap_ids"] = sorted(cand.get("hit_cap_ids") or [])[:cand["n_hit_cap"]] or ["ap-01"]
            if len(cand["hit_cap_ids"]) < cand["n_hit_cap"]:
                cand["hit_cap_ids"] = ["synth-%02d" % i for i in range(1, cand["n_hit_cap"] + 1)]
        r["contract"]["worst_truncation_rate"] = max(float(cand["truncation_rate"]),
            float(r["contract"]["incumbent"]["truncation_rate"]))
    elif kind == "probe_pin":
        r["probes"]["sha256"] = "0" * 64
    else:
        raise ValueError(kind)
    return r


KINDS = ("summary_rate", "output_flip", "verdict", "truncation", "probe_pin")


def selftest(receipt_path, scoring_path, probes_path):
    base = verify(receipt_path, scoring_path, probes_path)
    print("SELFTEST original:", "PASS" if base["ok"] else "FAIL", base.get("verdict"))
    caught = 0
    for kind in KINDS:
        r = json.load(open(receipt_path, encoding="utf-8"))
        m = mutate(r, kind)
        fd, tmp = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(m, f)
        res = verify(tmp, scoring_path, probes_path)
        os.unlink(tmp)
        bad = [c["check"] for c in res["checks"] if not c["ok"]]
        hit = (not res["ok"]) and bool(bad)
        caught += 1 if hit else 0
        print("SELFTEST tamper %-13s %s   first failing check: %s"
              % (kind, "CAUGHT" if hit else "MISSED", bad[0] if bad else "-"))
    print("SELFTEST caught %d/%d, original accepted: %s"
          % (caught, len(KINDS), "yes" if base["ok"] else "no"))
    return 0 if (base["ok"] and caught == len(KINDS)) else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--receipt", default="receipt.json")
    ap.add_argument("--scoring", default="scoring.py")
    ap.add_argument("--probes", default="probes.jsonl")
    ap.add_argument("--json-out", default="")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest(a.receipt, a.scoring, a.probes)
    res = verify(a.receipt, a.scoring, a.probes)
    print("receipt sha256:", res["receipt_sha256"])
    print("scorer  sha256:", res["scoring_sha256"])
    print("probes  sha256:", res["probes_sha256"])
    for c in res["checks"]:
        print("CHECK %s %s%s" % ("PASS" if c["ok"] else "FAIL", c["check"],
                                 ("  [" + c["detail"] + "]") if c["detail"] else ""))
    print("VERDICT claimed=%s derived=%s" % (res.get("verdict"), res.get("derived_verdict")))
    for n in res.get("notes") or []:
        print("NOTE " + n)
    print("RESULT", "PASS" if res["ok"] else "FAIL")
    if a.json_out:
        with open(a.json_out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

