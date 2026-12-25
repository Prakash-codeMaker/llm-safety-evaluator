import unittest

from ghostcap_v06.stripe_connect_smoke_local import (
    _extract_webhook_secret,
    _validate_configuration,
)


class StripeConnectLocalSmokeTests(unittest.TestCase):
    def test_extracts_one_webhook_secret_from_cli_output(self):
        secret = "wh" + "sec_" + "unit_test_fixture_one"
        self.assertEqual(
            _extract_webhook_secret("Ready! Your webhook signing secret is " + secret),
            secret,
        )

    def test_extracts_secret_when_cli_writes_it_to_stderr(self):
        secret = "wh" + "sec_" + "unit_test_fixture_two"
        self.assertEqual(_extract_webhook_secret("", "webhook secret: " + secret), secret)

    def test_rejects_missing_or_ambiguous_webhook_secret(self):
        with self.assertRaises(RuntimeError):
            _extract_webhook_secret("Stripe CLI did not produce a secret")
        with self.assertRaises(RuntimeError):
            _extract_webhook_secret("wh" + "sec_" + "first_fixture " + "wh" + "sec_" + "second_fixture")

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
