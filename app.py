import contextlib
import hashlib
import io
import os
import sys
import tempfile
import urllib.request

import gradio as gr

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import verify_receipt as V

REPO = "SZLHOLDINGS/szl-frontier-20261213"
BASE = "https://huggingface.co/" + REPO + "/resolve/main/"

RECEIPTS = {
    "r59b, contract v4, candidate 1.0 but truncated": (
        "receipts/eval_r59b_run1.json",
        "57692ce3f83e4d813b744245b82ffeae63703fe6801eb4d5a35b16116f769e0e"),
    "r61 rebase, contract v5, measurable but below the gates": (
        "receipts/eval_r61_rebase_v51.json",
        "2c7f9c5b09495fb51da3a61f2e607259233865cd33e42f324a35829ed9198f03"),
}
DEFAULT = "r59b, contract v4, candidate 1.0 but truncated"
HEAD = ["result", "check", "detail"]


def _fetch(path):
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "szl-gate-replay"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def _fetch_pinned(which):
    path, sha = RECEIPTS.get(which or DEFAULT, RECEIPTS[DEFAULT])
    raw = _fetch(path)
    got = hashlib.sha256(raw).hexdigest()
    if got != sha:
        raise ValueError(
            "the file served at " + path + " is not the pinned artifact (" + got[:16] + "); "
            "refusing to interpret unverified bytes"
        )
    return raw


def _verify_bytes(raw):
    fd, tmp = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    with open(tmp, "wb") as f:
        f.write(raw)
    try:
        res = V.verify(tmp, os.path.join(HERE, "scoring.py"), os.path.join(HERE, "probes.jsonl"))
    finally:
        os.unlink(tmp)
    rows = [[("PASS" if c["ok"] else "FAIL"), c["check"], c["detail"]] for c in res["checks"]]
    verdict = "claimed " + str(res.get("verdict")) + " / recomputed " + str(res.get("derived_verdict")) + " -> " + ("PASS" if res["ok"] else "FAIL")
    if res.get("abort"):
        verdict += "  (aborted: " + res["abort"] + ")"
    for n in res.get("notes") or []:
        verdict += "\nnote: " + n
    pins = "receipt " + res["receipt_sha256"] + "\nscorer  " + res["scoring_sha256"] + "\nprobes  " + res["probes_sha256"]
    return rows, verdict, pins


def replay_choice(which, f):
    if f:
        try:
            with open(f, "rb") as fh:
                return _verify_bytes(fh.read())
        except Exception as e:
            return [], "could not read that upload: " + repr(e), ""
    try:
        raw = _fetch_pinned(which)
        return _verify_bytes(raw)
    except Exception as e:
        return [], "could not verify pinned receipt: " + repr(e), ""


def replay_default():
    return replay_choice(DEFAULT, None)


def tamper(which):
    try:
        raw = _fetch_pinned(which)
    except Exception as e:
        return "could not verify pinned receipt: " + repr(e)
    fd, tmp = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    with open(tmp, "wb") as f:
        f.write(raw)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            V.selftest(tmp, os.path.join(HERE, "scoring.py"), os.path.join(HERE, "probes.jsonl"))
    except Exception as e:
        return "selftest error: " + repr(e)
    finally:
        os.unlink(tmp)
    return buf.getvalue()


INTRO = """
# Gate replay: check the claim, do not trust the publisher

This Space re-derives a published evaluation receipt from its own bytes. It rescores the
46 raw model outputs with the pinned scorer, rebuilds the truncation contract from
per-probe token counts, and re-derives the verdict from the locked gates. The pins are
checked first: if the scorer or the probe set differs by one byte from what the receipt
claims, it refuses to interpret the run.

Two runs are packaged, and they fail for different reasons.

- **r59b** scored 1.0 on every gated metric and is still RED, because 11 of 46 probes hit
  the 4096-token cap (0.2391 candidate, 0.2826 incumbent, 0.10 allowed). A truncated run
  is not a measurement.
- **r61** fixed truncation to 0.0 and landed below the gates instead: overall 0.9166
  against 0.9322, heldout abstention 0.8333 against 0.95, paired discrimination 0.625
  against 0.80. Measurable and not good enough.

Both replay here from receipts in %s, and both refuse to replay if edited. Remote bytes are
checked against the pinned artifact digest before either replay or the tamper self-test interprets
them; uploads are separately checked against the receipt's own scorer and probe pins.
""" % REPO

with gr.Blocks(title="SZL gate replay") as demo:
    gr.Markdown(INTRO)
    with gr.Row():
        which = gr.Dropdown(choices=list(RECEIPTS.keys()), value=DEFAULT, label="receipt")
        up = gr.File(label="or upload a receipt .json", file_types=[".json"])
    run = gr.Button("Replay", variant="primary")
    verdict = gr.Textbox(label="verdict", lines=5)
    rows = gr.Dataframe(headers=HEAD, label="checks", wrap=True)
    pins = gr.Textbox(label="pinned digests", lines=3)
    gr.Markdown("### Attack it\nFive tampers are applied to the selected receipt in memory: a metric edited, "
                "an output swapped, the verdict relabelled, the truncation hidden, a pin rewritten. "
                "A verifier that catches four of five is a decoration.")
    hit = gr.Button("Run the five tampers on the selected receipt")
    out = gr.Textbox(label="tamper results", lines=9)

    run.click(replay_choice, [which, up], [rows, verdict, pins])
    hit.click(tamper, [which], out)
    demo.load(replay_default, None, [rows, verdict, pins])

demo.launch()

