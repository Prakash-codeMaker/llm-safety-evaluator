"""One-command local Stripe CLI orchestration for the GHOSTCAP sandbox smoke test.

The Stripe CLI webhook secret is obtained at runtime, passed only through the
child process environment, and kept out of terminal output and persistent files.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import threading
from collections.abc import Mapping
from typing import Any

_WEBHOOK_SECRET_RE = re.compile(r"(?<![A-Za-z0-9_])whsec_[A-Za-z0-9]+")
_CONNECT_EVENTS = "refund.created,refund.updated,refund.failed"


def _validate_configuration(
    environ: Mapping[str, str],
    *,
    port: int,
    amount_minor: int,
    webhook_timeout: int,
    currency: str,
    payment_method: str,
    authentication_timeout: int = 180,
) -> tuple[str, str]:
    secret_key = environ.get("GHOSTCAP_STRIPE_TEST_SECRET_KEY", "")
    connected_account_id = environ.get("GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID", "")
    publishable_key = environ.get("GHOSTCAP_STRIPE_TEST_PUBLISHABLE_KEY", "")
    missing = [
        name
        for name, value in (
            ("GHOSTCAP_STRIPE_TEST_SECRET_KEY", secret_key),
            ("GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID", connected_account_id),
        )
        if not value
    ]
    if missing:
        raise ValueError("missing required environment variables: " + ", ".join(missing))
    if not secret_key.startswith(("sk_test_", "rk_test_")):
        raise ValueError("only Stripe test-mode secret/restricted keys are accepted")
    if re.fullmatch(r"acct_[A-Za-z0-9]+", connected_account_id) is None:
        raise ValueError("connected account ID must be a valid acct_ identifier")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("port must be between 1024 and 65535")
    if type(amount_minor) is not int or not 50 <= amount_minor <= 50000:
        raise ValueError("amount_minor must be between 50 and 50000")
    if (
        type(currency) is not str
        or len(currency) != 3
        or not currency.isascii()
        or not currency.isalpha()
        or currency.lower() != currency
    ):
        raise ValueError("currency must be a lowercase three-letter code")
    if type(webhook_timeout) is not int or not 10 <= webhook_timeout <= 300:
        raise ValueError("webhook_timeout must be between 10 and 300 seconds")
    if type(authentication_timeout) is not int or not 30 <= authentication_timeout <= 600:
        raise ValueError("authentication_timeout must be between 30 and 600 seconds")
    if payment_method not in {"pm_card_in", "pm_card_visa", "pm_card_threeDSecure2Required"}:
        raise ValueError("unsupported Stripe test PaymentMethod fixture")
    if payment_method == "pm_card_threeDSecure2Required":
        if not publishable_key.startswith("pk_test_") or any(ch.isspace() for ch in publishable_key):
            raise ValueError("GHOSTCAP_STRIPE_TEST_PUBLISHABLE_KEY must be a Stripe test publishable key for 3DS")
    return secret_key, connected_account_id


def _resolve_stripe_cli(stripe_cli: str | None) -> str:
    """Resolve the Stripe CLI executable without starting it."""
    executable = shutil.which(stripe_cli or "stripe")
    if not executable:
        raise RuntimeError("Stripe CLI was not found on PATH; install it and retry")
    return executable


def check_local_smoke_configuration(
    *,
    port: int = 8766,
    currency: str = "inr",
    amount_minor: int = 5000,
    webhook_timeout: int = 90,
    payment_method: str = "pm_card_in",
    authentication_timeout: int = 180,
    environ: Mapping[str, str] | None = None,
    stripe_cli: str | None = None,
) -> dict[str, Any]:
    """Validate local sandbox prerequisites without starting Stripe CLI or making network calls.

    This checks only the test-key prefix and connected-account identifier shape.
    It does not prove that Stripe recognizes the key, that Connect access is
    enabled, or that the account has the required capabilities.
    """
    source_env = dict(os.environ if environ is None else environ)
    _validate_configuration(
        source_env,
        port=port,
        amount_minor=amount_minor,
        webhook_timeout=webhook_timeout,
        currency=currency,
        payment_method=payment_method,
        authentication_timeout=authentication_timeout,
    )
    _resolve_stripe_cli(stripe_cli)
    publishable_key = source_env.get("GHOSTCAP_STRIPE_TEST_PUBLISHABLE_KEY", "")
    return {
        "status": "ready",
        "stripe_mode": "test",
        "test_key_prefix_accepted": True,
        "connected_test_account_id_shape_accepted": True,
        "stripe_cli_available": True,
        "currency": currency,
        "amount_minor": amount_minor,
        "payment_method": payment_method,
        "requires_browser_authentication": payment_method == "pm_card_threeDSecure2Required",
        "publishable_test_key_present": bool(publishable_key) if payment_method == "pm_card_threeDSecure2Required" else False,
        "webhook_timeout_seconds": webhook_timeout,
        "authentication_timeout_seconds": authentication_timeout,
        "network_calls_made": 0,
        "payment_intents_created": 0,
        "refunds_created": 0,
    }


def _extract_webhook_secret(stdout: str, stderr: str = "") -> str:
    """Return one unambiguous Stripe CLI webhook secret without displaying it."""
    matches = set(_WEBHOOK_SECRET_RE.findall((stdout or "") + "\n" + (stderr or "")))
    if len(matches) != 1:
        raise RuntimeError("Stripe CLI did not return exactly one webhook signing secret")
    return matches.pop()


def _read_webhook_secret(stripe_cli: str, cli_env: Mapping[str, str]) -> str:
    try:
        result = subprocess.run(
            [stripe_cli, "listen", "--print-secret"],
            env=dict(cli_env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("could not obtain a webhook signing secret from Stripe CLI") from exc
    if result.returncode != 0:
        raise RuntimeError("Stripe CLI could not obtain a webhook signing secret")
    return _extract_webhook_secret(result.stdout, result.stderr)


def _consume_listener_output(
    output: Any,
    ready_event: threading.Event,
) -> None:
    """Drain CLI output without writing its Ready line (which contains whsec_) anywhere."""
    try:
        for line in iter(output.readline, ""):
            if "Ready!" in line:
                ready_event.set()
    finally:
        try:
            output.close()
        except OSError:
            pass


def _wait_for_listener(
    process: subprocess.Popen[Any],
    ready_event: threading.Event,
    *,
    timeout_seconds: int = 45,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if ready_event.wait(timeout=0.2):
            return
        if process.poll() is not None:
            raise RuntimeError("Stripe CLI Connect listener exited before becoming ready")
    raise TimeoutError("Stripe CLI Connect listener did not become ready in time")


def _stop_process(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run_local_smoke(
    *,
    port: int = 8766,
    currency: str = "inr",
    amount_minor: int = 5000,
    webhook_timeout: int = 90,
    payment_method: str = "pm_card_in",
    authentication_timeout: int = 180,
    environ: Mapping[str, str] | None = None,
    stripe_cli: str | None = None,
) -> int:
    """Start Stripe CLI Connect forwarding, then run the existing smoke test."""
    source_env = dict(os.environ if environ is None else environ)
    secret_key, _ = _validate_configuration(
        source_env,
        port=port,
        amount_minor=amount_minor,
        webhook_timeout=webhook_timeout,
        currency=currency,
        payment_method=payment_method,
        authentication_timeout=authentication_timeout,
    )
    cli_path = _resolve_stripe_cli(stripe_cli)

    # Stripe CLI reads STRIPE_API_KEY from its environment. Avoid putting the
    # credential in command-line arguments, logs, or the smoke runner's env.
    cli_env = dict(source_env)
    cli_env["STRIPE_API_KEY"] = secret_key
    webhook_secret = _read_webhook_secret(cli_path, cli_env)

    smoke_env = dict(source_env)
    smoke_env.pop("STRIPE_API_KEY", None)
    smoke_env["GHOSTCAP_STRIPE_TEST_WEBHOOK_SECRET"] = webhook_secret

    listener_command = [
        cli_path,
        "listen",
        "--events",
        _CONNECT_EVENTS,
        "--forward-connect-to",
        f"127.0.0.1:{port}/webhooks/stripe",
    ]
    listener: subprocess.Popen[Any] | None = None
    output_thread: threading.Thread | None = None
    ready_event = threading.Event()
    try:
        listener = subprocess.Popen(
            listener_command,
            env=cli_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        if listener.stdout is None:
            raise RuntimeError("Stripe CLI output pipe was not created")
        output_thread = threading.Thread(
            target=_consume_listener_output,
            args=(listener.stdout, ready_event),
            name="ghostcap-stripe-cli-output",
            daemon=True,
        )
        output_thread.start()
        _wait_for_listener(listener, ready_event)
        command = [
            sys.executable,
            "-m",
            "ghostcap_v06.stripe_connect_smoke",
            "--port",
            str(port),
            "--currency",
            currency,
            "--amount-minor",
            str(amount_minor),
            "--webhook-timeout",
            str(webhook_timeout),
            "--payment-method",
            payment_method,
            "--authentication-timeout",
            str(authentication_timeout),
        ]
        # Bound the child process independently of its internal webhook wait.
        # The extra margin covers PaymentIntent/refund API work and local teardown.
        result = subprocess.run(
            command,
            env=smoke_env,
            check=False,
            timeout=webhook_timeout + authentication_timeout + 120,
        )
        return result.returncode
    finally:
        if listener is not None:
            _stop_process(listener)
        if output_thread is not None:
            output_thread.join(timeout=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ghostcap-stripe-connect-smoke-local",
        description="Start Stripe CLI Connect forwarding and run the GHOSTCAP test-mode refund smoke test.",
    )
    parser.add_argument("--stripe-cli", help="Stripe CLI executable (default: locate 'stripe' on PATH)")
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="validate local test-mode setup without starting Stripe CLI or making network calls",
    )
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--currency", default="inr")
    parser.add_argument("--amount-minor", type=int, default=5000)
    parser.add_argument(
        "--payment-method",
        choices=("pm_card_in", "pm_card_visa", "pm_card_threeDSecure2Required"),
        default="pm_card_in",
    )
    parser.add_argument("--webhook-timeout", type=int, default=90)
    parser.add_argument("--authentication-timeout", type=int, default=180)
    args = parser.parse_args(argv)
    try:
        if args.check_config:
            report = check_local_smoke_configuration(
                port=args.port,
                currency=args.currency,
                amount_minor=args.amount_minor,
                webhook_timeout=args.webhook_timeout,
                payment_method=args.payment_method,
                authentication_timeout=args.authentication_timeout,
                stripe_cli=args.stripe_cli,
            )
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
        return run_local_smoke(
            port=args.port,
            currency=args.currency,
            amount_minor=args.amount_minor,
            webhook_timeout=args.webhook_timeout,
            payment_method=args.payment_method,
            authentication_timeout=args.authentication_timeout,
            stripe_cli=args.stripe_cli,
        )
    except KeyboardInterrupt:
        print("INTERRUPTED: Stripe CLI listener was stopped; check the Stripe test Dashboard before retrying.")
        return 130
    except subprocess.TimeoutExpired:
        print(
            "FAILED: smoke runner exceeded its bounded runtime. Inspect the Stripe test Dashboard "
            "before retrying; a PaymentIntent or refund may already have completed. "
            "Secrets and Stripe CLI logs were suppressed.",
            file=sys.stderr,
        )
        return 2
    except Exception as exc:
        # Never print CLI output or exception text: either may contain credentials
        # or provider payloads. The exception type is enough for safe triage.
        print(f"FAILED: {type(exc).__name__}. Secrets and Stripe CLI logs were suppressed.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
