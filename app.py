import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import urllib.request

import gradio as gr

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import verify_receipt as V

REPO = "SZLHOLDINGS/szl-frontier-20261213"
RECEIPT_PATH = "receipts/eval_r59b_run1.json"
RECEIPT_URL = "https://huggingface.co/" + REPO + "/resolve/main/" + RECEIPT_PATH
RECEIPT_SHA = "57692ce3f83e4d813b744245b82ffeae63703fe6801eb4d5a35b16116f769e0e"

HEAD = ["result", "check", "detail"]


def _fetch():
    req = urllib.request.Request(RECEIPT_URL, headers={"User-Agent": "szl-gate-replay"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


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
    pins = "receipt " + res["receipt_sha256"] + "\nscorer  " + res["scoring_sha256"] + "\nprobes  " + res["probes_sha256"]
    return rows, verdict, pins


def replay_published():
    try:
        raw = _fetch()
    except Exception as e:
        return [], "could not fetch the published receipt: " + repr(e), ""
    got = hashlib.sha256(raw).hexdigest()
    rows, verdict, pins = _verify_bytes(raw)
    if got != RECEIPT_SHA:
        verdict = "the file served at " + RECEIPT_PATH + " is not the pinned artifact (" + got[:16] + ") -> FAIL. " + verdict
    return rows, verdict, pins


def replay_upload(f):
    if not f:
        return replay_published()
    try:
        with open(f, "rb") as fh:
            return _verify_bytes(fh.read())
    except Exception as e:
        return [], "could not read that upload: " + repr(e), ""


def tamper():
    try:
        raw = _fetch()
    except Exception as e:
        return "could not fetch the published receipt: " + repr(e)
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

This Space re-derives an evaluation receipt from its own bytes. It recomputes both
sides' metrics from the 46 raw model outputs with the pinned scorer, rebuilds the
truncation contract from per-probe token counts, and re-derives the verdict from the
locked gates. The pins are checked first: if the scorer or the probe set on disk
differs by one byte from what the receipt claims, it refuses to interpret the run.

Artifact under test: **%s/%s**, sha256 57692ce3f83e4d81...

The point is narrow and deliberately uncomfortable. A negative result that cannot be
replayed is a press release. This one replays, and it also fails the moment anyone
edits it.
""" % (REPO, RECEIPT_PATH)

with gr.Blocks(title="SZL gate replay") as demo:
    gr.Markdown(INTRO)
    with gr.Row():
        up = gr.File(label="a receipt .json to replay (leave empty for the published one)",
                     file_types=[".json"])
        run = gr.Button("Replay", variant="primary")
    verdict = gr.Textbox(label="verdict", lines=2)
    rows = gr.Dataframe(headers=HEAD, label="checks", wrap=True)
    pins = gr.Textbox(label="pinned digests", lines=3)
    gr.Markdown("### Attack it\nFive tampers are applied to the published receipt in memory: a metric edited, "
                "an output swapped, the verdict relabelled, the truncation hidden, a pin rewritten. "
                "A verifier that catches four of five is a decoration.")
    hit = gr.Button("Run the five tampers")
    out = gr.Textbox(label="tamper results", lines=9)

    run.click(replay_upload, [up], [rows, verdict, pins])
    hit.click(tamper, None, out)
    demo.load(replay_published, None, [rows, verdict, pins])

demo.launch()

