# SPDX-License-Identifier: Apache-2.0
"""Conservative coordination for before/after state-delta attribution.

A global state snapshot cannot attribute changes to one invocation when
instrumented tool windows overlap. In that case all overlapping observations
are downgraded to unknown instead of emitting possibly misattributed effects.
"""
from __future__ import annotations

from threading import RLock
from typing import Any, Callable


class EffectObservationCoordinator:
    """Track overlapping tool windows and serialize the final observation read.

    This detects concurrency among calls passing through the same coordinator.
    It cannot detect writes from other processes or uninstrumented application
    code; callers must use an appropriately isolated/source-of-truth snapshot.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._active: set[str] = set()
        self._ambiguous: set[str] = set()

    def begin(self, call_id: str) -> None:
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("call_id must be a non-empty string")
        with self._lock:
            if call_id in self._active:
                raise ValueError(f"effect observation already active for call_id: {call_id}")
            if self._active:
                self._ambiguous.update(self._active)
                self._ambiguous.add(call_id)
            self._active.add(call_id)

    def complete(
        self,
        call_id: str,
        observe: Callable[[], Any],
    ) -> tuple[Any, bool]:
        """Run the final observer while excluding new starts; return (value, ambiguous).

        The lock remains held while the synchronous snapshot/observer callback
        runs. A new tool may begin only after this observation boundary closes.
        If any call overlapped this call, its observer is not run at all.
        """
        with self._lock:
            if call_id not in self._active:
                return None, False
            ambiguous = call_id in self._ambiguous
            try:
                if ambiguous:
                    return None, True
                return observe(), False
            finally:
                self._active.discard(call_id)
                self._ambiguous.discard(call_id)

    def abort(self, call_id: str) -> None:
        """Release a reservation when invocation recording fails before tool entry."""
        with self._lock:
            self._active.discard(call_id)
            self._ambiguous.discard(call_id)
