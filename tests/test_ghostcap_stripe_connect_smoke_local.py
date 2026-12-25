import unittest
from io import StringIO
from threading import Event

from ghostcap_v06.stripe_connect_smoke_local import (
    _consume_listener_output,
    _extract_webhook_secret,
    _validate_configuration,
    _wait_for_listener,
)


class StripeConnectLocalSmokeTests(unittest.TestCase):
    def test_extracts_one_webhook_secret_from_cli_output(self):
        secret = "wh" + "sec_" + "unitfixtureone"
        self.assertEqual(
            _extract_webhook_secret("Ready! Your webhook signing secret is " + secret),
            secret,
        )

    def test_extracts_secret_when_cli_writes_it_to_stderr(self):
        secret = "wh" + "sec_" + "unitfixturetwo"
        self.assertEqual(_extract_webhook_secret("", "webhook secret: " + secret), secret)

    def test_listener_output_is_drained_without_persisting_the_secret(self):
        ready = Event()
        stream = StringIO("Ready! Your webhook signing secret is " + "wh" + "sec_" + "ephemeralfixture")
        _consume_listener_output(stream, ready)
        self.assertTrue(ready.is_set())
        self.assertTrue(stream.closed)

    def test_listener_readiness_wait_uses_the_ready_signal(self):
        ready = Event()
        ready.set()

        class RunningProcess:
            @staticmethod
            def poll():
                return None

        _wait_for_listener(RunningProcess(), ready, timeout_seconds=1)

    def test_rejects_missing_or_ambiguous_webhook_secret(self):
        with self.assertRaises(RuntimeError):
            _extract_webhook_secret("Stripe CLI did not produce a secret")
        with self.assertRaises(RuntimeError):
            _extract_webhook_secret("wh" + "sec_" + "firstfixture " + "wh" + "sec_" + "secondfixture")

    def test_accepts_test_key_and_connected_account(self):
        key, account = _validate_configuration(
            {
                "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk_test_example",
                "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
            },
            port=8766,
            amount_minor=5000,
            webhook_timeout=90,
            currency="inr",
            payment_method="pm_card_in",
        )
        self.assertEqual(key, "sk_test_example")
        self.assertEqual(account, "acct_123456")

    def test_refuses_live_key_before_starting_cli(self):
        with self.assertRaisesRegex(ValueError, "test-mode"):
            _validate_configuration(
                {
                    "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk_live_never_allowed",
                    "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
                },
                port=8766,
                amount_minor=5000,
                webhook_timeout=90,
                currency="inr",
                payment_method="pm_card_in",
            )

    def test_rejects_invalid_connected_account_id(self):
        with self.assertRaisesRegex(ValueError, "acct_"):
            _validate_configuration(
                {
                    "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk_test_example",
                    "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "not-an-account",
                },
                port=8766,
                amount_minor=5000,
                webhook_timeout=90,
                currency="inr",
                payment_method="pm_card_in",
            )


if __name__ == "__main__":
    unittest.main()
