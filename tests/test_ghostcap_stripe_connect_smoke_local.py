import os
import unittest
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from unittest.mock import patch
from threading import Event

from ghostcap_v06.stripe_connect_smoke_local import (
    _consume_listener_output,
    check_local_smoke_configuration,
    _extract_webhook_secret,
    _validate_configuration,
    _wait_for_listener,
    main as local_smoke_main,
)


class StripeConnectLocalSmokeTests(unittest.TestCase):
    def test_check_config_is_offline_and_does_not_start_cli_or_create_payment(self):
        environment = {
            "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk_test_fixture_only",
            "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
        }
        output = StringIO()
        with (
            patch.dict(os.environ, environment, clear=True),
            patch("ghostcap_v06.stripe_connect_smoke_local.shutil.which", return_value="/usr/bin/stripe") as which,
            patch("ghostcap_v06.stripe_connect_smoke_local.subprocess.run") as run,
            patch("ghostcap_v06.stripe_connect_smoke_local.subprocess.Popen") as popen,
            redirect_stdout(output),
        ):
            exit_code = local_smoke_main(["--check-config"])

        self.assertEqual(exit_code, 0)
        self.assertEqual(which.call_args.args, ("stripe",))
        run.assert_not_called()
        popen.assert_not_called()
        report = __import__("json").loads(output.getvalue())
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["stripe_mode"], "test")
        self.assertEqual(report["network_calls_made"], 0)
        self.assertEqual(report["payment_intents_created"], 0)
        self.assertEqual(report["refunds_created"], 0)
        self.assertNotIn("sk_test_fixture_only", output.getvalue())
        self.assertNotIn("acct_123456", output.getvalue())

    def test_check_config_rejects_live_key_before_resolving_or_starting_cli(self):
        environment = {
            "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk_live_never_allowed",
            "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
        }
        stdout = StringIO()
        stderr = StringIO()
        with (
            patch.dict(os.environ, environment, clear=True),
            patch("ghostcap_v06.stripe_connect_smoke_local.shutil.which") as which,
            patch("ghostcap_v06.stripe_connect_smoke_local.subprocess.run") as run,
            patch("ghostcap_v06.stripe_connect_smoke_local.subprocess.Popen") as popen,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            exit_code = local_smoke_main(["--check-config"])

        self.assertEqual(exit_code, 2)
        which.assert_not_called()
        run.assert_not_called()
        popen.assert_not_called()
        self.assertNotIn("sk_live_never_allowed", stdout.getvalue() + stderr.getvalue())

    def test_check_config_requires_stripe_cli_without_starting_it(self):
        environment = {
            "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk_test_fixture_only",
            "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
        }
        stderr = StringIO()
        with (
            patch.dict(os.environ, environment, clear=True),
            patch("ghostcap_v06.stripe_connect_smoke_local.shutil.which", return_value=None),
            patch("ghostcap_v06.stripe_connect_smoke_local.subprocess.run") as run,
            patch("ghostcap_v06.stripe_connect_smoke_local.subprocess.Popen") as popen,
            redirect_stderr(stderr),
        ):
            exit_code = local_smoke_main(["--check-config"])

        self.assertEqual(exit_code, 2)
        run.assert_not_called()
        popen.assert_not_called()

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
