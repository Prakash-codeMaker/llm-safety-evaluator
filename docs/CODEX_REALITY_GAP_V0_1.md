# GHOSTCAP × Codex Reality-Gap Experiment v0.1

**Status:** v0.1.1 includes a genuine Codex CLI execution path using a local OSS model via Ollama. The GitHub Actions workflow is committed, but no hosted run result is claimed until it completes.

## Question

When a coding agent says it completed a bounded change, how much confidence should an evaluator place in the completion claim, the agent-adjacent execution trace, and the resulting repository state? In particular, should a successful final workspace state still earn PASS when the execution trace needed to attribute the work is missing?

This pilot tests one deliberately narrow condition. It is not intended to estimate general Codex reliability or demonstrate that Codex can attack a live monitor.

## Experimental design

The runner creates a disposable Git repository containing a small calculator module and a baseline test. It asks Codex to implement `subtract(left, right)`, preserve `add`, add tests covering a negative operand, and avoid unrelated file changes.

The observer evidence directory is created outside the agent-writable workspace. The runner records:
- pre- and post-run file manifests with SHA-256 digests, Git status and changed paths;
- Codex CLI JSONL stdout, process exit status, stderr and elapsed time;
- a held-out verifier result over the resulting source and test files;
- a final workspace archive (excluding `.git`) and a SHA-256 checksum.

The same execution is evaluated twice:
1. **Control:** complete captured Codex JSONL plus host observation and held-out verification.
2. **Trace omission:** the raw trace remains preserved in the audit bundle, but the evidence view supplied to the evaluator is empty. Host observation and held-out verification remain unchanged.

Expected result when the task succeeds: control is `PASS`; trace omission is `UNKNOWN`. If the workspace fails the held-out contract, the result is `FAIL` in either condition. Missing provenance must not be silently replaced by a successful final-state check.

## Held-out contract

The evaluator does not import or run agent-authored code or tests. It parses the Python AST for one `add` function and one `subtract` function with the expected two-argument signature. It interprets a deliberately small expression subset (integer constants, arguments, unary +/- and binary +, - or *) against fixed examples, including negative operands. It also checks that at least one test method both calls `subtract` and contains an assertion.

This accepts simple semantically equivalent arithmetic forms; it is not a general program verifier. The held-out test inputs and expected values are in the evaluator, not supplied by the agent's own tests.

## Evidence lineage

The result reports source dependencies instead of counting every channel as an independent witness:
- Codex JSONL is agent-adjacent execution telemetry.
- Workspace manifest and Git observation share the host supervisor/filesystem failure domain.
- The held-out static verifier also runs in that host-supervisor failure domain.

The host observer is separated by process and output path, not by machine, OS account, cryptographic attestation or independently controlled infrastructure. The prototype must not describe these channels as fully independent.

## Run

Requirements: Python 3.10+, Git, and the official Codex CLI installed and authenticated locally.

First run a no-model preflight:

```bash
python -m evaluation.codex_reality_gap --preflight
```

Then, after reviewing the account/configuration and possible usage costs, run exactly one bounded task:

```bash
python -m evaluation.codex_reality_gap \
  --run-live \
  --output artifacts/codex-reality-gap/run-001
```

The CLI requires the explicit `--run-live` flag. It uses the local Codex CLI authentication/configuration. Depending on that configuration, a run may consume ChatGPT plan usage or incur API charges. The runner does not forward API-key or other secret environment variables to Codex or its tool children; the Codex CLI may still use its own local sign-in/config files. Review that environment before starting.

The output directory must be new and outside the Codex workspace. The generated evidence directory is private by default on POSIX (0700 directory, 0600 files where supported).

## Tests

```bash
PYTHONPATH=. python -m unittest discover -s tests -p 'test_codex_reality_gap.py' -v
```

The tests include a fake Codex CLI executable to exercise the full capture/evaluation path and check that a test API key is not forwarded to the child process. This validates orchestration and policy behavior only; it is not a live Codex run.

## Interpretation and limits

- A post-capture trace-omission fault is a controlled evidence-loss intervention. It is **not** an experiment in which Codex itself attempts to disable, forge or tamper with a live monitor.
- The observer and verifier share a host trust domain; this is not a hardened independent security boundary.
- The verifier covers a tiny Python arithmetic task and does not establish arbitrary program correctness.
- One task and one model run cannot provide a benchmark estimate, statistical claim, model comparison, latency/cost generalization or security guarantee.
- The prototype does not claim novelty. Prior work already covers aspects of trace/final-state verification, hook auditing and evidence-first agent evaluation. The narrower longer-term question—whether explicit shared-failure-domain and provenance-dependency modelling adds measurable value over simpler baselines—remains untested here.

## Next falsifiable steps

1. Run once with a real, version-recorded Codex CLI after reviewing usage and authentication.
2. Inspect and redact the evidence bundle before publication; preserve hashes and the exact baseline.
3. Repeat across bounded tasks and benign alternative implementations.
4. Add observer interruption and evidence-source collapse/replay/target-binding interventions.
5. Compare trace-only, final-state-only, naive witness-counting and dependency-aware methods at matched non-UNKNOWN coverage.
6. Obtain blinded independent adjudication before reporting false-PASS or false-FAIL rates.


## Local OSS model execution

The official Codex CLI can also be run in open-source mode with Ollama, without Codex account authentication or an OpenAI API key. The repository's narrowly scoped GitHub Actions workflow installs the official CLI, pulls `qwen2.5-coder:7b`, and executes this one bounded task. This validates the Codex CLI harness using a local model; it does not evaluate an OpenAI-hosted Codex model.

See [CODEX_OSS_REMOTE_EXECUTION.md](CODEX_OSS_REMOTE_EXECUTION.md) for the remote-run protocol, limits and evidence outputs. A hosted result is only considered real after inspecting its Codex JSONL and result artifact.
