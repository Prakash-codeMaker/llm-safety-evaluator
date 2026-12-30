"""Bounded explicit-state model for GHOSTCAP run finalization.

This is a small, dependency-free model of one unobserved public.orders write
racing with run finalization. It is a design check, not a PostgreSQL emulator.
"""
from __future__ import annotations

import argparse
import json
from collections import deque
from dataclasses import asdict, dataclass
from typing import Iterable


@dataclass(frozen=True)
class ModelConfig:
    """Protocol primitives; each mutant deliberately removes one primitive."""

    shared_clock_lock: bool = True
    marker_check: bool = True
    watermark_check: bool = True


@dataclass(frozen=True)
class State:
    writer: str = "new"  # new | started | holding_clock | committed | rejected | aborted
    finalizer: str = "waiting"  # waiting | holding_clock | checked_unlocked | finalized | failed
    lock_owner: str = "none"  # none | writer | finalizer
    watermark: int = 0
    expected_watermark: int = 0  # last watermark accepted by completed observer calls
    source_version: int = 0
    snapshot_version: int | None = None
    snapshot_watermark: int | None = None
    marker: bool = False
    writer_committed_after_finalization: bool = False


@dataclass(frozen=True)
class Exploration:
    explored_states: int
    violation: str | None
    trace: tuple[str, ...]


def successors(state: State, config: ModelConfig) -> Iterable[tuple[str, State]]:
    """Return every enabled atomic transition from a model state."""

    if state.writer == "new":
        yield (
            "writer.opens_transaction_before_or_during_finalization",
            State(**{**asdict(state), "writer": "started"}),
        )

    if state.writer == "started" and state.lock_owner == "none":
        if config.marker_check and state.marker:
            # The real trigger raises after touching the clock row. PostgreSQL
            # rolls that transaction's clock update back with the failed write.
            yield (
                "writer.trigger_sees_finalization_marker_and_rejects_write",
                State(**{**asdict(state), "writer": "rejected"}),
            )
        else:
            yield (
                "writer.trigger_acquires_shared_audit_clock_row",
                State(**{**asdict(state), "writer": "holding_clock", "lock_owner": "writer"}),
            )

    if state.writer == "holding_clock" and state.lock_owner == "writer":
        yield (
            "writer.commits_audit_row_and_watermark_atomically",
            State(
                **{
                    **asdict(state),
                    "writer": "committed",
                    "lock_owner": "none",
                    "watermark": state.watermark + 1,
                    "source_version": state.source_version + 1,
                    "writer_committed_after_finalization": state.marker,
                }
            ),
        )
        yield (
            "writer.aborts_and_releases_audit_clock_row",
            State(**{**asdict(state), "writer": "aborted", "lock_owner": "none"}),
        )

    if state.finalizer == "waiting" and state.lock_owner == "none":
        if config.shared_clock_lock:
            if config.watermark_check and state.watermark != state.expected_watermark:
                yield (
                    "finalizer.locks_clock_detects_changed_watermark_and_fails",
                    State(**{**asdict(state), "finalizer": "failed"}),
                )
            else:
                yield (
                    "finalizer.locks_shared_clock_checks_watermark_and_captures_snapshot",
                    State(
                        **{
                            **asdict(state),
                            "finalizer": "holding_clock",
                            "lock_owner": "finalizer",
                            "snapshot_version": state.source_version,
                            "snapshot_watermark": state.watermark,
                        }
                    ),
                )
        else:
            if config.watermark_check and state.watermark != state.expected_watermark:
                yield (
                    "finalizer.reads_unlocked_clock_detects_change_and_fails",
                    State(**{**asdict(state), "finalizer": "failed"}),
                )
            else:
                yield (
                    "finalizer.reads_unlocked_clock_and_captures_snapshot",
                    State(
                        **{
                            **asdict(state),
                            "finalizer": "checked_unlocked",
                            "snapshot_version": state.source_version,
                            "snapshot_watermark": state.watermark,
                        }
                    ),
                )

    if state.finalizer == "holding_clock" and state.lock_owner == "finalizer":
        yield (
            "finalizer.persists_marker_snapshot_and_receipt_then_releases_clock",
            State(**{**asdict(state), "finalizer": "finalized", "marker": True, "lock_owner": "none"}),
        )

    if state.finalizer == "checked_unlocked":
        yield (
            "finalizer.persists_marker_using_previously_captured_snapshot",
            State(**{**asdict(state), "finalizer": "finalized", "marker": True}),
        )


def invariant_violation(state: State) -> str | None:
    """Safety invariants for the single same-run, in-scope writer."""

    if state.writer_committed_after_finalization:
        return "same_run_write_committed_after_finalization"
    if state.finalizer == "finalized":
        if state.snapshot_version != state.source_version:
            return "finalization_used_a_stale_source_snapshot"
        if state.watermark != state.expected_watermark:
            return "finalization_accepted_an_unobserved_audit_change"
    return None


def explore(config: ModelConfig) -> Exploration:
    """Breadth-first exhaustive exploration; returns a shortest counterexample."""

    initial = State()
    queue = deque([initial])
    traces: dict[State, tuple[str, ...]] = {initial: ()}

    while queue:
        state = queue.popleft()
        violation = invariant_violation(state)
        if violation is not None:
            return Exploration(len(traces), violation, traces[state])

        for action, next_state in successors(state, config):
            if next_state not in traces:
                traces[next_state] = traces[state] + (action,)
                queue.append(next_state)

    return Exploration(len(traces), None, ())


MUTANTS: dict[str, tuple[ModelConfig, str, tuple[str, ...]]] = {
    "missing_shared_clock_row_lock": (
        ModelConfig(shared_clock_lock=False, marker_check=True, watermark_check=True),
        "finalization_used_a_stale_source_snapshot",
        (
            "PostgresObserverProcessTests.test_audit_clock_serializes_concurrent_writers_in_commit_order",
            "PostgresObserverProcessTests.test_finalization_waits_for_uncommitted_write_then_fails_closed",
        ),
    ),
    "missing_expected_watermark_check": (
        ModelConfig(shared_clock_lock=True, marker_check=True, watermark_check=False),
        "finalization_accepted_an_unobserved_audit_change",
        (
            "PostgresObserverProcessTests.test_run_start_watermark_rejects_write_before_first_tool_call",
            "PostgresObserverProcessTests.test_finalization_waits_for_uncommitted_write_then_fails_closed",
        ),
    ),
    "missing_same_run_marker_check": (
        ModelConfig(shared_clock_lock=True, marker_check=False, watermark_check=True),
        "same_run_write_committed_after_finalization",
        (
            "PostgresObserverProcessTests.test_finalization_fence_rejects_a_delayed_same_run_write",
            "PostgresObserverProcessTests.test_finalization_fence_rejects_repeatable_read_writer_with_stale_snapshot",
        ),
    ),
}


def analyze() -> dict:
    safe = explore(ModelConfig())
    if safe.violation is not None:
        raise AssertionError(
            f"reference protocol violates {safe.violation}: {' -> '.join(safe.trace)}"
        )

    mutant_results = {}
    for name, (config, expected_violation, regressions) in MUTANTS.items():
        result = explore(config)
        if result.violation != expected_violation:
            raise AssertionError(
                f"mutant {name!r} was not killed as expected; "
                f"expected={expected_violation!r}, observed={result.violation!r}"
            )
        mutant_results[name] = {
            "explored_states": result.explored_states,
            "violation": result.violation,
            "counterexample": list(result.trace),
            "postgres_regressions": list(regressions),
        }

    return {
        "reference_model": {
            "explored_states": safe.explored_states,
            "violation": None,
        },
        "mutants": mutant_results,
        "scope": "one unobserved writer tagged with the finalized run ID on public.orders.*",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print machine-readable model results")
    args = parser.parse_args()

    try:
        result = analyze()
    except AssertionError as exc:
        print(f"MODEL CHECK FAILED: {exc}")
        return 1

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    print("GHOSTCAP bounded run-finalization model")
    print(
        f"Reference protocol: PASS — explored {result['reference_model']['explored_states']} states; "
        "no safety invariant violation."
    )
    for name, item in result["mutants"].items():
        print(f"\nMutation detected: {name}")
        print(f"  Violated invariant: {item['violation']}")
        print("  Shortest counterexample:")
        for index, action in enumerate(item["counterexample"], start=1):
            print(f"    {index}. {action}")
        print("  PostgreSQL regression mapping:")
        for test_name in item["postgres_regressions"]:
            print(f"    - tests/test_ghostcap_postgres_observer.py::{test_name}")
    print("\nPASS: every modeled omission is detected and mapped to an executable PostgreSQL regression.")
    print("Scope is bounded; this is not a proof of PostgreSQL, host isolation, or out-of-scope writes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
