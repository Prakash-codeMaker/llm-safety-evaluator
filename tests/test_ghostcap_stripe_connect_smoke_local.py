import json
import os
import subprocess
import unittest
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from unittest.mock import patch
from threading import Event
from types import SimpleNamespace

from ghostcap_v06.stripe_connect_smoke_local import (
    _consume_listener_output,
    _extract_webhook_secret,
    _validate_configuration,
    _wait_for_listener,
    main as local_smoke_main,
    run_local_smoke,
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
        report = json.loads(output.getvalue())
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

    def test_three_ds_payment_method_requires_test_publishable_key(self):
        base = {
            "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk_test_example",
            "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
        }
        with self.assertRaisesRegex(ValueError, "publishable key"):
            _validate_configuration(
                base,
                port=8766,
                amount_minor=5000,
                webhook_timeout=90,
                currency="inr",
                payment_method="pm_card_threeDSecure2Required",
            )

        configured = dict(base)
        configured["GHOSTCAP_STRIPE_TEST_PUBLISHABLE_KEY"] = "pk_test_example"
        key, account = _validate_configuration(
            configured,
            port=8766,
            amount_minor=5000,
            webhook_timeout=90,
            currency="inr",
            payment_method="pm_card_threeDSecure2Required",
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


    def test_run_local_smoke_keeps_credentials_out_of_argv_and_cleans_listener(self):
        api_key = "sk" + "_test_" + "orchestrationfixture"
        webhook_secret = "wh" + "sec_" + "orchestrationfixture"
        environment = {
            "GHOSTCAP_STRIPE_TEST_SECRET_KEY": api_key,
            "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
        }

        class FakeListener:
            def __init__(self):
                self.stdout = StringIO("Ready! webhook signing secret: " + webhook_secret + "\n")
                self.terminated = False
                self.wait_timeout = None

            @staticmethod
            def poll():
                return None

            def terminate(self):
                self.terminated = True

            def wait(self, timeout):
                self.wait_timeout = timeout
                return 0

        listener = FakeListener()
        cli_secret_result = SimpleNamespace(
            returncode=0,
            stdout="webhook signing secret: " + webhook_secret,
            stderr="",
        )
        smoke_result = SimpleNamespace(returncode=7)

        with (
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.shutil.which",
                return_value="/usr/bin/stripe",
            ),
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.subprocess.run",
                side_effect=[cli_secret_result, smoke_result],
            ) as run,
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.subprocess.Popen",
                return_value=listener,
            ) as popen,
        ):
            exit_code = run_local_smoke(environ=environment)

        self.assertEqual(exit_code, 7)
        self.assertEqual(run.call_count, 2)
        cli_args = run.call_args_list[0].args[0]
        smoke_args = run.call_args_list[1].args[0]
        listener_args = popen.call_args.args[0]
        all_arguments = repr((cli_args, smoke_args, listener_args))
        self.assertNotIn(api_key, all_arguments)
        self.assertNotIn(webhook_secret, all_arguments)

        cli_environment = run.call_args_list[0].kwargs["env"]
        smoke_environment = run.call_args_list[1].kwargs["env"]
        listener_environment = popen.call_args.kwargs["env"]
        self.assertEqual(cli_environment["STRIPE_API_KEY"], api_key)
        self.assertEqual(listener_environment["STRIPE_API_KEY"], api_key)
        self.assertNotIn("STRIPE_API_KEY", smoke_environment)
        self.assertEqual(smoke_environment["GHOSTCAP_STRIPE_TEST_WEBHOOK_SECRET"], webhook_secret)

        self.assertTrue(listener.terminated)
        self.assertEqual(listener.wait_timeout, 5)

    def test_run_local_smoke_stops_listener_when_smoke_launch_raises(self):
        webhook_secret = "wh" + "sec_" + "failurefixture"
        environment = {
            "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk" + "_test_" + "failurefixture",
            "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
        }

        class FakeListener:
            def __init__(self):
                self.stdout = StringIO("Ready! webhook signing secret: " + webhook_secret + "\n")
                self.terminated = False

            @staticmethod
            def poll():
                return None

            def terminate(self):
                self.terminated = True

            @staticmethod
            def wait(timeout):
                return 0

        listener = FakeListener()
        cli_secret_result = SimpleNamespace(
            returncode=0,
            stdout="webhook signing secret: " + webhook_secret,
            stderr="",
        )
        with (
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.shutil.which",
                return_value="/usr/bin/stripe",
            ),
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.subprocess.run",
                side_effect=[cli_secret_result, OSError("simulated smoke launch failure")],
            ),
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.subprocess.Popen",
                return_value=listener,
            ),
        ):
            with self.assertRaisesRegex(OSError, "simulated smoke launch failure"):
                run_local_smoke(environ=environment)

        self.assertTrue(listener.terminated)

    def test_run_local_smoke_bounds_runtime_and_stops_listener_on_timeout(self):
        webhook_secret = "wh" + "sec_" + "timeoutfixture"
        environment = {
            "GHOSTCAP_STRIPE_TEST_SECRET_KEY": "sk" + "_test_" + "timeoutfixture",
            "GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID": "acct_123456",
        }

        class FakeListener:
            def __init__(self):
                self.stdout = StringIO("Ready! webhook signing secret: " + webhook_secret + "\n")
                self.terminated = False

            @staticmethod
            def poll():
                return None

            def terminate(self):
                self.terminated = True

            @staticmethod
            def wait(timeout):
                return 0

        listener = FakeListener()
        cli_secret_result = SimpleNamespace(
            returncode=0,
            stdout="webhook signing secret: " + webhook_secret,
            stderr="",
        )
        timeout_error = subprocess.TimeoutExpired(
            cmd=["python", "-m", "ghostcap_v06.stripe_connect_smoke"],
            timeout=210,
        )

        with (
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.shutil.which",
                return_value="/usr/bin/stripe",
            ),
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.subprocess.run",
                side_effect=[cli_secret_result, timeout_error],
            ) as run,
            patch(
                "ghostcap_v06.stripe_connect_smoke_local.subprocess.Popen",
                return_value=listener,
            ),
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                run_local_smoke(environ=environment, webhook_timeout=90)

        self.assertEqual(run.call_count, 2)
        smoke_call = run.call_args_list[1]
        self.assertEqual(smoke_call.kwargs["timeout"], 210)
        self.assertTrue(listener.terminated)

    def test_main_reports_bounded_smoke_timeout_without_secrets(self):
        stderr = StringIO()
        timeout_error = subprocess.TimeoutExpired(
            cmd=["python", "sensitive-placeholder"],
            timeout=210,
        )
        with patch(
            "ghostcap_v06.stripe_connect_smoke_local.run_local_smoke",
            side_effect=timeout_error,
        ), redirect_stderr(stderr):
            exit_code = local_smoke_main([])

        self.assertEqual(exit_code, 2)
        self.assertIn("Inspect the Stripe test Dashboard before retrying", stderr.getvalue())
        self.assertIn("Secrets and Stripe CLI logs were suppressed", stderr.getvalue())
        self.assertNotIn("sensitive-placeholder", stderr.getvalue())

if __name__ == "__main__":
    unittest.main()
