"""Shared pure helpers for the AWS acceptance-harness offline tests."""
from __future__ import annotations


def rate_slots_are_serialized(
    reserved_times: list[float],
    *,
    minimum_gap_seconds: float,
) -> bool:
    if len(reserved_times) < 2 or any(
        not isinstance(value, (int, float)) for value in reserved_times
    ):
        return False
    ordered = sorted(float(value) for value in reserved_times)
    return all(
        right - left >= minimum_gap_seconds
        for left, right in zip(ordered, ordered[1:])
    )
