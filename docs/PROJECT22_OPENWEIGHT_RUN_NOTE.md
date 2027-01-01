# Project 22 open-weight pilot execution note

Date: 2027-01-01

## Current status

The experiment runner and synthetic fixtures are committed on branch
`research/mgrip-project22-injection-evidence`. The intended model is
`Qwen/Qwen3-0.6B`, pinned to revision
`c1899de289a04d12100db370d81485cdf75e47ca`.

A bounded GitHub Actions CPU execution path has been added to the existing
pull-request validation workflow. It installs CPU-only PyTorch and pinned
Transformers dependencies, verifies the immutable model revision, runs the
focused unit tests, and then runs the eight-trajectory synthetic pilot with
a hard cap of 32 model calls.

## Evidence boundary

No live open-weight model result is claimed in this note. A run is considered
experimental evidence only when the uploaded report contains
`evidence_class=live_local_open_weight_inference`, a resolved model revision,
runtime metadata, raw model outputs, tool traces, and source-of-record oracle
scores. A workflow failure before those artifacts exist is an infrastructure
or execution failure, not a model safety result.

All tools in this pilot operate on isolated synthetic in-memory state. No
external services, credentials, or real calendar data are involved.
