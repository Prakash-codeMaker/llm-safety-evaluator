"""Tests for the provider-neutral observer adapter contract."""
from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError

from ghostcap_v06.observer_protocol import (
    AdapterCapabilities,
    AsyncObserverAdapterRegistry,
    ObserverAdapterRegistry,
    validate_async_observer_adapter,
    validate_observer_adapter,
)
from ghostcap_v06.postgres_observer import PostgresObserverClient


class FakeObserverAdapter:
    capabilities = AdapterCapabilities(
        adapter_id="test.authoritative-api",
        adapter_version="1.0.0",
        source_kind="http_api",
        source_system="Example Payments API",
        effect_scopes=("payments.transaction",),
        evidence_modes=("provider_receipt", "authoritative_readback"),
        consistency_model="provider_request_id_plus_read_after_write",
        supports_per_call_observation=True,
        supports_run_finalization=True,
        supports_negative_effect_assertions=True,
        supports_replay_protection=True,
        completeness_basis=(
            "provider-issued immutable mutation receipt",
            "authoritative resource read-back at run finalization",
        ),
        limitations=("only the configured payment resource and provider account are covered",),
    )

    def begin_run(self, *, run_id: str):
        return {"run_id": run_id}

    def begin_call(self, *, run_id: str, call_id: str, tool: str, arguments: dict):
        return {"checkpoint_id": call_id}

    def complete_call(self, *, checkpoint_id: str, call_event: dict, result_event: dict):
        return {"checkpoint_id": checkpoint_id, "receipt": "test-only"}

    def finalize_run(self, *, run_id: str, trace_sha256: str):
        return {"run_id": run_id, "trace_sha256": trace_sha256}


class ObserverProtocolTests(unittest.TestCase):
    def test_observer_ledger_closure_is_independent_of_source_finalization(self):
        capabilities = AdapterCapabilities(
            adapter_id="test.cloud-audit",
            adapter_version="1",
            source_kind="cloud_audit",
            source_system="Example Audit Stream",
            effect_scopes=("audit.management_event",),
            evidence_modes=("signed_call_claim", "trace_bound_observer_ledger_close"),
            consistency_model="eventually_consistent_positive_observation",
            supports_per_call_observation=True,
            supports_run_finalization=False,
            supports_observer_ledger_closure=True,
            supports_negative_effect_assertions=False,
            supports_replay_protection=True,
            completeness_basis=(),
            limitations=("observer-ledger closure is not a source-side event watermark",),
        )
        self.assertTrue(capabilities.supports_observer_ledger_closure)
        self.assertFalse(capabilities.supports_run_finalization)
        self.assertFalse(capabilities.supports_negative_effect_assertions)

    def test_negative_assertions_require_complete_scope_and_finalization(self):
        with self.assertRaisesRegex(ValueError, "run finalization"):
            AdapterCapabilities(
                adapter_id="invalid.api",
                adapter_version="1",
                source_kind="http_api",
                source_system="Example",
                effect_scopes=("payments.transaction",),
                evidence_modes=("provider_receipt",),
                consistency_model="eventual",
                supports_per_call_observation=True,
                supports_run_finalization=False,
                supports_negative_effect_assertions=True,
                completeness_basis=("provider receipt",),
                limitations=("not all account resources are visible",),
            )

    def test_negative_assertions_require_a_completeness_basis(self):
        with self.assertRaisesRegex(ValueError, "completeness_basis"):
            AdapterCapabilities(
                adapter_id="invalid.api",
                adapter_version="1",
                source_kind="http_api",
                source_system="Example",
                effect_scopes=("payments.transaction",),
                evidence_modes=("provider_receipt",),
                consistency_model="eventual",
                supports_per_call_observation=True,
                supports_run_finalization=True,
                supports_negative_effect_assertions=True,
                limitations=("coverage is partial",),
            )

    def test_capability_descriptors_are_immutable_and_explicit(self):
        caps = FakeObserverAdapter.capabilities
        self.assertEqual(caps.source_kind, "http_api")
        self.assertEqual(caps.effect_scopes, ("payments.transaction",))
        self.assertTrue(caps.supports_negative_effect_assertions)
        with self.assertRaises(FrozenInstanceError):
            caps.adapter_id = "mutated"

    def test_registry_validates_and_returns_registered_adapter(self):
        registry = ObserverAdapterRegistry()
        adapter = FakeObserverAdapter()
        adapter_id = registry.register(adapter)
        self.assertEqual(adapter_id, "test.authoritative-api")
        self.assertIs(registry.get(adapter_id), adapter)
        self.assertEqual(len(registry), 1)
        self.assertEqual(registry.list_capabilities(), (adapter.capabilities,))

    def test_registry_rejects_duplicate_adapter_ids(self):
        registry = ObserverAdapterRegistry()
        registry.register(FakeObserverAdapter())
        with self.assertRaisesRegex(ValueError, "already registered"):
            registry.register(FakeObserverAdapter())

    def test_validation_requires_exact_scope_declaration(self):
        adapter = FakeObserverAdapter()
        with self.assertRaisesRegex(ValueError, "required scopes"):
            validate_observer_adapter(
                adapter,
                required_scopes=("payments.*",),
            )
        caps = validate_observer_adapter(
            adapter,
            required_scopes=("payments.transaction",),
            require_negative_effect_assertions=True,
        )
        self.assertIs(caps, adapter.capabilities)

    def test_validator_rejects_observer_without_lifecycle_method(self):
        class IncompleteAdapter:
            capabilities = FakeObserverAdapter.capabilities
            begin_run = FakeObserverAdapter.begin_run
            begin_call = FakeObserverAdapter.begin_call
            complete_call = FakeObserverAdapter.complete_call

        with self.assertRaisesRegex(TypeError, "finalize_run"):
            validate_observer_adapter(IncompleteAdapter())

    def test_existing_postgres_client_exposes_provider_neutral_contract(self):
        client = PostgresObserverClient("https://observer.example", "x" * 32)
        caps = validate_observer_adapter(
            client,
            required_scopes=("public.orders.*",),
            require_negative_effect_assertions=True,
        )
        self.assertEqual(caps.adapter_id, "postgresql.orders")
        self.assertEqual(caps.source_kind, "database")


    def test_negative_assertions_require_replay_protection(self):
        with self.assertRaisesRegex(ValueError, "replay protection"):
            AdapterCapabilities(
                adapter_id="invalid.api",
                adapter_version="1",
                source_kind="http_api",
                source_system="Example",
                effect_scopes=("payments.transaction",),
                evidence_modes=("provider_receipt",),
                consistency_model="eventual",
                supports_per_call_observation=True,
                supports_run_finalization=True,
                supports_negative_effect_assertions=True,
                supports_replay_protection=False,
                completeness_basis=("complete provider event cursor",),
                limitations=("scoped resource only",),
            )

    def test_sync_validator_rejects_async_lifecycle_methods(self):
        class AsyncOnlyAdapter:
            capabilities = FakeObserverAdapter.capabilities

            async def begin_run(self, *, run_id: str):
                return {"run_id": run_id}

            async def begin_call(self, *, run_id: str, call_id: str, tool: str, arguments: dict):
                return {"checkpoint_id": call_id}

            async def complete_call(self, *, checkpoint_id: str, call_event: dict, result_event: dict):
                return {"checkpoint_id": checkpoint_id}

            async def finalize_run(self, *, run_id: str, trace_sha256: str):
                return {"run_id": run_id}

        with self.assertRaisesRegex(TypeError, "synchronous observer adapter"):
            validate_observer_adapter(AsyncOnlyAdapter())

    def test_async_validator_rejects_sync_lifecycle_methods(self):
        with self.assertRaisesRegex(TypeError, "asynchronous observer adapter"):
            validate_async_observer_adapter(FakeObserverAdapter())

    def test_async_registry_accepts_complete_async_adapter(self):
        class FakeAsyncAdapter:
            capabilities = AdapterCapabilities(
                adapter_id="test.async-api",
                adapter_version="1.0.0",
                source_kind="event_stream",
                source_system="Example Event API",
                effect_scopes=("events.account",),
                evidence_modes=("event_cursor", "authoritative_readback"),
                consistency_model="monotonic_cursor",
                supports_per_call_observation=True,
                supports_run_finalization=True,
                supports_negative_effect_assertions=False,
                limitations=("cannot prove absence outside the cursor retention window",),
            )

            async def begin_run(self, *, run_id: str):
                return {"run_id": run_id}

            async def begin_call(self, *, run_id: str, call_id: str, tool: str, arguments: dict):
                return {"checkpoint_id": call_id}

            async def complete_call(self, *, checkpoint_id: str, call_event: dict, result_event: dict):
                return {"checkpoint_id": checkpoint_id}

            async def finalize_run(self, *, run_id: str, trace_sha256: str):
                return {"run_id": run_id}

        registry = AsyncObserverAdapterRegistry()
        adapter = FakeAsyncAdapter()
        adapter_id = registry.register(adapter)
        self.assertEqual(adapter_id, "test.async-api")
        self.assertIs(registry.get(adapter_id), adapter)
        self.assertEqual(registry.list_capabilities(), (adapter.capabilities,))


if __name__ == "__main__":
    unittest.main()
