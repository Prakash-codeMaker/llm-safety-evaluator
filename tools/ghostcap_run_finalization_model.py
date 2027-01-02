"""Bounded explicit-state model for GHOSTCAP run finalization.

This is a small, dependency-free model of two unobserved public.orders writes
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
    marker_check_after_lock: bool = True
    watermark_check: bool = True


@dataclass(frozen=True)
class State:
    writers: tuple[str, str, str] = ("new", "new", "new")  # each: new | started | checked_before_lock | holding_clock | committed | rejected | aborted
    finalizer: str = "waiting"  # waiting | holding_clock | checked_unlocked | finalized | failed
    lock_owner: str = "none"  # none | writer:0 | writer:1 | writer:2 | finalizer
    watermark: int = 0
    expected_watermark: int = 0  # last watermark accepted by completed observer calls
    source_version: int = 0
    snapshot_version: int | None = None
    snapshot_watermark: int | None = None
    marker: bool = False
    writer_committed_after_finalization: tuple[bool, bool, bool] = (False, False, False)


@dataclass(frozen=True)
class Exploration:
    explored_states: int
    max_concurrent_writers: int
    violation: str | None
    trace: tuple[str, ...]


def _replace_writer(
    state: State,
    index: int,
    writer_state: str,
    *,
    committed_after_finalization: bool | None = None,
    **changes: object,
) -> State:
    writers = list(state.writers)
    writers[index] = writer_state
    committed = list(state.writer_committed_after_finalization)
    if committed_after_finalization is not None:
        committed[index] = committed_after_finalization
    return State(
        **{
            **asdict(state),
            "writers": tuple(writers),
            "writer_committed_after_finalization": tuple(committed),
            **changes,
        }
    )


def successors(state: State, config: ModelConfig) -> Iterable[tuple[str, State]]:
    """Return every enabled atomic transition from a model state."""

    for index, writer in enumerate(state.writers):
        owner = f"writer:{index}"
        if writer == "new":
            yield (
                f"writer[{index}].opens_transaction",
                _replace_writer(state, index, "started"),
            )

        # Deliberate mutant: check the marker before waiting for the shared
        # clock lock. The transaction can observe "not finalized", then block
        # while the finalizer commits the marker, and continue on stale data.
        if writer == "started" and config.marker_check and not config.marker_check_after_lock:
            if state.marker:
                yield (
                    f"writer[{index}].pre_lock_marker_check_rejects_write",
                    _replace_writer(state, index, "rejected"),
                )
            else:
                yield (
                    f"writer[{index}].checks_marker_before_clock_lock",
                    _replace_writer(state, index, "checked_before_lock"),
                )

        if writer == "started" and state.lock_owner == "none" and (
            not config.marker_check or config.marker_check_after_lock
        ):
            yield (
                f"writer[{index}].trigger_acquires_shared_audit_clock_row",
                _replace_writer(state, index, "holding_clock", lock_owner=owner),
            )

        if writer == "checked_before_lock" and state.lock_owner == "none":
            yield (
                f"writer[{index}].acquires_clock_after_stale_marker_check",
                _replace_writer(state, index, "holding_clock", lock_owner=owner),
            )

        if writer == "holding_clock" and state.lock_owner == owner:
            # Correct protocol: inspect the marker only after obtaining the
            # same row lock that finalization uses. The early-check mutant
            # intentionally skips this recheck after lock acquisition.
            if config.marker_check and config.marker_check_after_lock and state.marker:
                yield (
                    f"writer[{index}].trigger_sees_finalization_marker_and_rejects_write",
                    _replace_writer(state, index, "rejected", lock_owner="none"),
                )
            else:
                yield (
                    f"writer[{index}].commits_audit_row_and_watermark_atomically",
                    _replace_writer(
                        state,
                        index,
                        "committed",
                        committed_after_finalization=state.marker,
                        lock_owner="none",
                        watermark=state.watermark + 1,
                        source_version=state.source_version + 1,
                    ),
                )
            yield (
                f"writer[{index}].aborts_and_releases_audit_clock_row",
                _replace_writer(state, index, "aborted", lock_owner="none"),
            )

    if state.finalizer == "waiting" and state.lock_owner == "none":
        if config.shared_clock_lock:
            yield (
                "finalizer.acquires_shared_clock_row_lock",
                State(**{**asdict(state), "finalizer": "holding_clock", "lock_owner": "finalizer"}),
            )
        else:
            # Mutant: capture a snapshot without participating in the writer's
            # clock-row serialization. Another writer can commit before the
            # finalizer stores the earlier snapshot and marker.
            if config.watermark_check and state.watermark != state.expected_watermark:
                yield (
                    "finalizer.reads_unlocked_clock_detects_changed_watermark_and_fails",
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
        if config.watermark_check and state.watermark != state.expected_watermark:
            yield (
                "finalizer.locks_clock_detects_changed_watermark_and_fails",
                State(**{**asdict(state), "finalizer": "failed", "lock_owner": "none"}),
            )
        else:
            yield (
                "finalizer.persists_marker_snapshot_and_receipt_then_releases_clock",
                State(
                    **{
                        **asdict(state),
                        "finalizer": "finalized",
                        "marker": True,
                        "lock_owner": "none",
                        "snapshot_version": state.source_version,
                        "snapshot_watermark": state.watermark,
                    }
                ),
            )

    if state.finalizer == "checked_unlocked":
        yield (
            "finalizer.persists_marker_using_previously_captured_snapshot",
            State(**{**asdict(state), "finalizer": "finalized", "marker": True}),
        )


def invariant_violation(state: State) -> str | None:
    """Safety invariants for up to three same-run, in-scope writers."""

    if any(state.writer_committed_after_finalization):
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
    max_concurrent_writers = 0

    while queue:
        state = queue.popleft()
        open_writers = sum(writer in {"started", "holding_clock"} for writer in state.writers)
        max_concurrent_writers = max(max_concurrent_writers, open_writers)

        violation = invariant_violation(state)
        if violation is not None:
            return Exploration(len(traces), max_concurrent_writers, violation, traces[state])

        for action, next_state in successors(state, config):
            if next_state not in traces:
                traces[next_state] = traces[state] + (action,)
                queue.append(next_state)

    return Exploration(len(traces), max_concurrent_writers, None, ())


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
    "marker_check_before_clock_lock": (
        ModelConfig(
            shared_clock_lock=True,
            marker_check=True,
            marker_check_after_lock=False,
            watermark_check=True,
        ),
        "same_run_write_committed_after_finalization",
        (
            "PostgresObserverProcessTests.test_write_trigger_locks_clock_before_marker_check",
            "PostgresObserverProcessTests.test_finalization_fence_rejects_a_delayed_same_run_write",
        ),
    ),
}


def analyze() -> dict:
    safe = explore(ModelConfig())
    if safe.violation is not None:
        raise AssertionError(
            f"reference protocol violates {safe.violation}: {' -> '.join(safe.trace)}"
        )
    if safe.max_concurrent_writers != 3:
        raise AssertionError(
            "reference exploration did not reach a state with all three writer transactions open"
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
            "max_concurrent_writers": safe.max_concurrent_writers,
            "violation": None,
        },
        "mutants": mutant_results,
        "scope": "up to three concurrently open unobserved writers tagged with the finalized run ID on public.orders.*",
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
        f"no invariant violation; reached {result['reference_model']['max_concurrent_writers']} concurrently open writers."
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
