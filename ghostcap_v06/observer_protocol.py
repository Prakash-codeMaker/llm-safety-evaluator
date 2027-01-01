"""Provider-neutral contracts for independent effect-observer adapters.

The adapter interface deliberately separates agent-runtime instrumentation from
system-of-record observation. Capability declarations are descriptive metadata;
they are not evidence and never make an unsigned observation trustworthy.
"""
from __future__ import annotations

from dataclasses import dataclass
from inspect import iscoroutinefunction
from typing import Any, Protocol, runtime_checkable


_SOURCE_KINDS = {
    "database",
    "http_api",
    "webhook",
    "event_stream",
    "object_store",
    "filesystem",
    "cloud_audit",
    "custom",
}


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _string_tuple(values: Any, field: str, *, required: bool = True) -> tuple[str, ...]:
    if not isinstance(values, tuple):
        raise TypeError(f"{field} must be an immutable tuple of strings")
    if required and not values:
        raise ValueError(f"{field} must not be empty")
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError(f"{field} entries must be non-empty strings")
    if len(values) != len(set(values)):
        raise ValueError(f"{field} entries must be unique")
    return values


@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    """Self-declared scope and assurance limits for one source-of-truth adapter.

    In particular, supports_negative_effect_assertions is a claim that this
    adapter can establish absence only inside its declared scope and only when
    its completeness_basis and run-finalization boundary are satisfied.
    The verifier must still validate signed receipts and the trusted key pin.
    """

    adapter_id: str
    adapter_version: str
    source_kind: str
    source_system: str
    effect_scopes: tuple[str, ...]
    evidence_modes: tuple[str, ...]
    consistency_model: str
    supports_per_call_observation: bool
    supports_run_finalization: bool
    supports_observer_ledger_closure: bool = False
    supports_negative_effect_assertions: bool = False
    supports_replay_protection: bool = False
    completeness_basis: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field in ("adapter_id", "adapter_version", "source_system", "consistency_model"):
            _required_text(getattr(self, field), field)
        if self.source_kind not in _SOURCE_KINDS:
            raise ValueError(f"source_kind must be one of: {', '.join(sorted(_SOURCE_KINDS))}")
        _string_tuple(self.effect_scopes, "effect_scopes")
        _string_tuple(self.evidence_modes, "evidence_modes")
        _string_tuple(self.completeness_basis, "completeness_basis", required=False)
        _string_tuple(self.limitations, "limitations")
        for field in (
            "supports_per_call_observation",
            "supports_run_finalization",
            "supports_observer_ledger_closure",
            "supports_negative_effect_assertions",
            "supports_replay_protection",
        ):
            if type(getattr(self, field)) is not bool:
                raise TypeError(f"{field} must be a boolean")
        if self.supports_negative_effect_assertions:
            if not self.supports_per_call_observation:
                raise ValueError("negative-effect assertions require per-call observation")
            if not self.supports_run_finalization:
                raise ValueError("negative-effect assertions require run finalization")
            if not self.completeness_basis:
                raise ValueError("negative-effect assertions require a documented completeness_basis")
            if not self.supports_replay_protection:
                raise ValueError("negative-effect assertions require replay protection")


@runtime_checkable
class EffectObserverAdapter(Protocol):
    """Synchronous lifecycle contract for independent source-of-truth adapters."""

    capabilities: AdapterCapabilities

    def begin_run(self, *, run_id: str) -> dict[str, Any]:
        """Establish the adapter's run-start boundary and return its checkpoint."""

    def begin_call(
        self,
        *,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Capture the source state/cursor immediately before a tool action."""

    def complete_call(
        self,
        *,
        checkpoint_id: str,
        call_event: dict[str, Any],
        result_event: dict[str, Any],
    ) -> dict[str, Any]:
        """Reconcile authoritative source evidence and return a signed receipt."""

    def finalize_run(self, *, run_id: str, trace_sha256: str) -> dict[str, Any]:
        """Close the adapter's run boundary and return a trace-bound receipt."""


@runtime_checkable
class AsyncEffectObserverAdapter(Protocol):
    """Asynchronous lifecycle contract for network- or event-driven adapters."""

    capabilities: AdapterCapabilities

    async def begin_run(self, *, run_id: str) -> dict[str, Any]:
        """Establish the adapter's run-start boundary and return its checkpoint."""

    async def begin_call(
        self,
        *,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Capture the source state/cursor immediately before a tool action."""

    async def complete_call(
        self,
        *,
        checkpoint_id: str,
        call_event: dict[str, Any],
        result_event: dict[str, Any],
    ) -> dict[str, Any]:
        """Reconcile authoritative source evidence and return a signed receipt."""

    async def finalize_run(self, *, run_id: str, trace_sha256: str) -> dict[str, Any]:
        """Close the adapter's run boundary and return a trace-bound receipt."""


_REQUIRED_METHODS = ("begin_run", "begin_call", "complete_call", "finalize_run")


def _validate_capabilities_and_scopes(
    adapter: Any,
    *,
    required_scopes: tuple[str, ...],
    require_negative_effect_assertions: bool,
) -> AdapterCapabilities:
    capabilities = getattr(adapter, "capabilities", None)
    if not isinstance(capabilities, AdapterCapabilities):
        raise TypeError("adapter.capabilities must be an AdapterCapabilities instance")

    requested = _string_tuple(required_scopes, "required_scopes", required=False)
    missing_scopes = [scope for scope in requested if scope not in capabilities.effect_scopes]
    if missing_scopes:
        raise ValueError("adapter does not declare required scopes: " + ", ".join(missing_scopes))

    if require_negative_effect_assertions and not capabilities.supports_negative_effect_assertions:
        raise ValueError("adapter cannot establish negative-effect assertions for its declared scope")
    return capabilities


def validate_observer_adapter(
    adapter: Any,
    *,
    required_scopes: tuple[str, ...] = (),
    require_negative_effect_assertions: bool = False,
) -> AdapterCapabilities:
    """Validate a synchronous adapter and its explicit capability requirements.

    Scope matching is exact by design. Wildcard interpretation belongs to a
    versioned scope-matching policy, not to ad-hoc string prefix checks here.
    """
    capabilities = _validate_capabilities_and_scopes(
        adapter,
        required_scopes=required_scopes,
        require_negative_effect_assertions=require_negative_effect_assertions,
    )
    missing = [
        name for name in _REQUIRED_METHODS
        if not callable(getattr(adapter, name, None))
        or iscoroutinefunction(getattr(adapter, name, None))
    ]
    if missing:
        raise TypeError(
            "synchronous observer adapter is missing synchronous lifecycle methods: "
            + ", ".join(missing)
        )
    return capabilities


def validate_async_observer_adapter(
    adapter: Any,
    *,
    required_scopes: tuple[str, ...] = (),
    require_negative_effect_assertions: bool = False,
) -> AdapterCapabilities:
    """Validate an asynchronous adapter and its explicit capability requirements."""
    capabilities = _validate_capabilities_and_scopes(
        adapter,
        required_scopes=required_scopes,
        require_negative_effect_assertions=require_negative_effect_assertions,
    )
    missing = [
        name for name in _REQUIRED_METHODS
        if not callable(getattr(adapter, name, None))
        or not iscoroutinefunction(getattr(adapter, name, None))
    ]
    if missing:
        raise TypeError(
            "asynchronous observer adapter is missing async lifecycle methods: "
            + ", ".join(missing)
        )
    return capabilities


class ObserverAdapterRegistry:
    """Explicit in-process registry for configured observer adapter clients."""

    def __init__(self) -> None:
        self._adapters: dict[str, EffectObserverAdapter] = {}

    def register(self, adapter: EffectObserverAdapter) -> str:
        capabilities = validate_observer_adapter(adapter)
        if capabilities.adapter_id in self._adapters:
            raise ValueError(f"observer adapter already registered: {capabilities.adapter_id}")
        self._adapters[capabilities.adapter_id] = adapter
        return capabilities.adapter_id

    def get(self, adapter_id: str) -> EffectObserverAdapter:
        try:
            return self._adapters[adapter_id]
        except KeyError as exc:
            raise KeyError(f"unknown observer adapter: {adapter_id}") from exc

    def list_capabilities(self) -> tuple[AdapterCapabilities, ...]:
        return tuple(
            self._adapters[key].capabilities for key in sorted(self._adapters)
        )

    def __len__(self) -> int:
        return len(self._adapters)



class AsyncObserverAdapterRegistry:
    """Explicit in-process registry for asynchronous observer adapter clients."""

    def __init__(self) -> None:
        self._adapters: dict[str, AsyncEffectObserverAdapter] = {}

    def register(self, adapter: AsyncEffectObserverAdapter) -> str:
        capabilities = validate_async_observer_adapter(adapter)
        if capabilities.adapter_id in self._adapters:
            raise ValueError(f"observer adapter already registered: {capabilities.adapter_id}")
        self._adapters[capabilities.adapter_id] = adapter
        return capabilities.adapter_id

    def get(self, adapter_id: str) -> AsyncEffectObserverAdapter:
        try:
            return self._adapters[adapter_id]
        except KeyError as exc:
            raise KeyError(f"unknown async observer adapter: {adapter_id}") from exc

    def list_capabilities(self) -> tuple[AdapterCapabilities, ...]:
        return tuple(
            self._adapters[key].capabilities for key in sorted(self._adapters)
        )

    def __len__(self) -> int:
        return len(self._adapters)
