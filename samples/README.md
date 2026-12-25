# Recorded lane sample logs

`serve_readiness.py` is only as honest as the log it reads, so every fixture here
states where its numbers came from.

## `samples_rail_lanes_20261225.jsonl`

Provenance: **reconstructed, not captured.** The timings and status codes are the
ones published in the 2026-12-25 rail receipts (lap288/lap289): three lanes
answering 401 at 19:0xZ, then four lanes answering a token in 290 / 327 / 406 /
373 ms at 19:31Z. The per-lane timestamps inside each window are a spread of a
few seconds for readability; the estate did not write a per-sample log that day,
which is the defect this module exists to prevent.

It is filed here as a fixture, so it is labelled as one. A future receipt should
publish the real JSONL and the `evidence_sha256` that goes with it, and then the
verdict needs no reconstruction at all.
