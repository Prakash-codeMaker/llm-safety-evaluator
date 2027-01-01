"""Tests for the manual, bounded Razorpay Test Mode smoke check."""
from __future__ import annotations

import unittest

from ghostcap_v06.external_effects import (
    AmbiguousProviderOutcome,
    ProviderExecutionResult,
    ProviderLookupResult,
    ProviderPermanentError,
    ProviderRetryableError,
)
from scripts.razorpay_test_mode_smoke import (
    SmokeCheckError,
    run_provider_smoke,
    validate_smoke_inputs,
)


class FakeProvider:
    def __init__(self, execute_result=None, execute_error=None, lookups=None):
        self.execute_result = execute_result or ProviderExecutionResult(
            provider_reference="rfnd_TEST123456",
            response={"status": "processed"},
            status="SUCCEEDED",
        )
        self.execute_error = execute_error
        self.lookups = list(lookups or [])
        self.execute_calls = []
        self.lookup_calls = []

    def execute(self, *, operation, payload, idempotency_key):
        self.execute_calls.append((operation, payload, idempotency_key))
        if self.execute_error is not None:
            raise self.execute_error
        return self.execute_result

    def lookup_by_idempotency_key(self, *, operation, idempotency_key, payload):
        self.lookup_calls.append((operation, idempotency_key, payload))
        if self.lookups:
            outcome = self.lookups.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return ProviderLookupResult("UNKNOWN")


class RazorpayTestModeSmokeTests(unittest.TestCase):
    def test_input_guard_requires_test_key_confirmation_and_small_amount(self):
        base = {
            "key_id": "rzp_test_123",
            "key_secret": "test-secret",
            "payment_id": "pay_TEST123456",
            "amount_paise": 5000,
            "idempotency_key": "gh-test-123456789",
            "confirmed": True,
        }
        validate_smoke_inputs(**base)
        for changes in (
            {"key_id": "rzp_live_123"},
            {"confirmed": False},
            {"amount_paise": 5001},
            {"amount_paise": True},
            {"payment_id": "pay_bad/path"},
            {"idempotency_key": "short"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    validate_smoke_inputs(**{**base, **changes})

    def test_immediate_success_performs_one_execution_and_no_poll(self):
        provider = FakeProvider()
        result = run_provider_smoke(
            provider=provider,
            payment_id="pay_TEST123456",
            amount_paise=2500,
            idempotency_key="gh-test-123456789",
        )
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(result["amount_paise"], 2500)
        self.assertEqual(len(provider.execute_calls), 1)
        self.assertEqual(provider.lookup_calls, [])

    def test_ambiguous_submission_reconciles_same_key_without_second_post(self):
        provider = FakeProvider(
            execute_error=AmbiguousProviderOutcome("request timed out"),
            lookups=[ProviderLookupResult(
                "SUCCEEDED",
                provider_reference="rfnd_TEST123456",
                response={"status": "processed"},
            )],
        )
        result = run_provider_smoke(
            provider=provider,
            payment_id="pay_TEST123456",
            amount_paise=2500,
            idempotency_key="gh-test-123456789",
            timeout_seconds=1,
            poll_interval_seconds=0.2,
            monotonic=iter([0, 0.1, 0.2]).__next__,
            sleep=lambda _duration: None,
        )
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertTrue(result["reconciled"])
        self.assertEqual(len(provider.execute_calls), 1)
        self.assertEqual(
            provider.lookup_calls[0][1],
            provider.execute_calls[0][2],
        )

    def test_pending_result_polls_until_processed_without_second_post(self):
        provider = FakeProvider(
            execute_result=ProviderExecutionResult(
                provider_reference="rfnd_TEST123456",
                response={"status": "pending"},
                status="PENDING",
            ),
            lookups=[
                ProviderLookupResult("PENDING", "rfnd_TEST123456", {"status": "pending"}),
                ProviderLookupResult("SUCCEEDED", "rfnd_TEST123456", {"status": "processed"}),
            ],
        )
        clock_values = iter([0, 0.1, 0.2, 0.3, 0.4])
        result = run_provider_smoke(
            provider=provider,
            payment_id="pay_TEST123456",
            amount_paise=2500,
            idempotency_key="gh-test-123456789",
            timeout_seconds=1,
            poll_interval_seconds=0.2,
            monotonic=lambda: next(clock_values),
            sleep=lambda _duration: None,
        )
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(len(provider.execute_calls), 1)
        self.assertEqual(len(provider.lookup_calls), 2)

    def test_ambiguous_not_found_timeout_never_reposts(self):
        provider = FakeProvider(
            execute_error=AmbiguousProviderOutcome("timeout after send"),
            lookups=[
                ProviderLookupResult("NOT_FOUND"),
                ProviderLookupResult("UNKNOWN"),
            ],
        )
        clock_values = iter([0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 1.0])
        with self.assertRaises(SmokeCheckError):
            run_provider_smoke(
                provider=provider,
                payment_id="pay_TEST123456",
                amount_paise=2500,
                idempotency_key="gh-test-123456789",
                timeout_seconds=1,
                poll_interval_seconds=0.2,
                monotonic=lambda: next(clock_values),
                sleep=lambda _duration: None,
            )
        self.assertEqual(len(provider.execute_calls), 1)

    def test_confirmed_failure_is_not_reported_as_success(self):
        provider = FakeProvider(
            execute_result=ProviderExecutionResult(
                provider_reference="rfnd_TEST123456",
                response={"status": "failed"},
                status="FAILED",
            )
        )
        with self.assertRaises(SmokeCheckError):
            run_provider_smoke(
                provider=provider,
                payment_id="pay_TEST123456",
                amount_paise=2500,
                idempotency_key="gh-test-123456789",
            )
        self.assertEqual(len(provider.execute_calls), 1)

    def test_confirmed_retryable_not_accepted_is_not_automatically_reposted(self):
        provider = FakeProvider(execute_error=ProviderRetryableError("rate limited"))
        with self.assertRaises(SmokeCheckError):
            run_provider_smoke(
                provider=provider,
                payment_id="pay_TEST123456",
                amount_paise=2500,
                idempotency_key="gh-test-123456789",
            )
        self.assertEqual(len(provider.execute_calls), 1)
        self.assertEqual(provider.lookup_calls, [])


if __name__ == "__main__":
    unittest.main()
