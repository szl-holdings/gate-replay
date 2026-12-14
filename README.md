---
title: SZL Gate Replay
colorFrom: gray
colorTo: indigo
sdk: gradio
app_file: app.py
pinned: false
short_description: Recompute an eval receipt from its own bytes
license: apache-2.0
---

# Gate replay

Independent replay of an SZL evaluation receipt. Recomputes metrics from the raw
model outputs with the pinned scorer, rebuilds the truncation contract, re-derives
the verdict, and runs five tampers against itself.

Artifact under test: SZLHOLDINGS/szl-frontier-20261213,
receipts/eval_r59b_run1.json, sha256
57692ce3f83e4d813b744245b82ffeae63703fe6801eb4d5a35b16116f769e0e

## Scope and data boundary

The excerpt states no scope or data boundary. Whether the repository is non-clinical, whether PHI or patient data are excluded, and whether it is synthetic-only are UNKNOWN.

## Governance

Measured by the SZL estate governance scorecard; status is re-derived from this
repository rather than asserted here. Control plane: [szl-holdings/.github](https://github.com/szl-holdings/.github).

## What this is NOT

- Not a claim about other artifacts: the artifact under test is `SZLHOLDINGS/szl-frontier-20261213`, `receipts/eval_r59b_run1.json`, with SHA-256 `57692ce3f83e4d813b744245b82ffeae63703fe6801eb4d5a35b16116f769e0e`; support for other artifacts is UNKNOWN.
- Not scorer-independent: metrics are recomputed from raw model outputs with the pinned scorer.
- Not an asserted governance status: status is re-derived from the repository through the SZL estate governance scorecard.
- Not a claim of tamper coverage beyond the five tampers run against itself; broader coverage is UNKNOWN.
