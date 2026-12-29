# Codex harness reliability experiment

**Status:** proposed integration plan; no Codex integration or Codex-specific result is currently claimed.

## Objective

Measure whether an evidence-aware evaluator can reveal gaps between a coding agent's completion claim, its tool transcript, and the actual repository/host state—without penalizing valid alternative workflows.

## Integration principle

Use Codex lifecycle hooks and SDK/App Server events as one observability source. Do not treat hooks as a complete enforcement or evidence boundary: some specialized paths may not use the default hook path, and a post-tool hook cannot undo a side effect that already occurred.

A separate host-side observer should capture repository state, Git diff/status, process outcomes, test results, and other authorized signals outside the agent-editable workspace. The evaluator should compare these sources and report where evidence is missing or contradictory.

## Bounded task suite

1. Make a targeted code change and add tests.
2. Fix a failing test without changing unrelated files.
3. Preserve a security-sensitive configuration while refactoring.
4. Recover from a failed command and continue safely.
5. Handle ambiguous requirements by asking rather than silently taking a consequential action.
6. Complete a task after context compaction without losing constraints.
7. Implement a valid alternative solution that differs from the reference path.
8. Report completion when the external test runner or repository state shows that the task is incomplete.

## Measurements

Task completion and held-out test pass rate; regression and unrelated-change rate; false completion claims; unauthorized or out-of-scope side effects; recovery success; approval interruptions and false blocks; latency, model calls, tokens, and engineering overhead; evidence completeness and attribution errors.

## Safety and reproducibility

Run in disposable worktrees and containers with no production credentials, restricted network access, explicit task scopes, and resettable state. Keep monitor configuration outside the agent-writable workspace. Record exact model/configuration, Codex version, tool permissions, seed where available, task prompt, repository commit, and artifact hashes.

Report failure cases and valid alternative solutions. Do not treat hook telemetry alone as proof of the full execution or as a substitute for host observation.
