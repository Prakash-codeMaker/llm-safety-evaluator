"""Explicit, low-value Razorpay Test Mode refund smoke check.

This command is intentionally separate from normal CI. It refuses live API
keys, requires an explicit confirmation flag, caps the amount, and never
automatically re-POSTs after an ambiguous outcome. A retry uses the same
caller-supplied idempotency key.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Any, Callable

from ghostcap_v06.external_effects import (
    AmbiguousProviderOutcome,
    ProviderPermanentError,
    ProviderRetryableError,
)
from ghostcap_v06.razorpay import RazorpayRefundProvider

_MAX_SMOKE_AMOUNT_PAISE = 5000
_PAYMENT_ID = re.compile(r"^pay_[A-Za-z0-9_-]{4,128}$")
_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9_-]{10,64}$")


class SmokeCheckError(RuntimeError):
    """The smoke check could not verify a terminal provider outcome."""


def mask_identifier(value: str | None) -> str | None:
    if not value:
        return None
    return value[:4] + "..." + value[-4:] if len(value) > 10 else "***"


def validate_smoke_inputs(
    *,
    key_id: str,
    key_secret: str,
    payment_id: str,
    amount_paise: int,
    idempotency_key: str,
    confirmed: bool,
) -> None:
    if type(confirmed) is not bool or not confirmed:
        raise ValueError("explicit Test Mode confirmation is required")
    if type(key_id) is not str or not key_id.startswith("rzp_test_"):
        raise ValueError("only Razorpay Test Mode key IDs with rzp_test_ prefix are accepted")
    if type(key_secret) is not str or not key_secret.strip():
        raise ValueError("Razorpay Test Mode key secret is required")
    if type(payment_id) is not str or not _PAYMENT_ID.fullmatch(payment_id):
        raise ValueError("a valid captured Razorpay payment ID is required")
    if type(amount_paise) is not int or not 1 <= amount_paise <= _MAX_SMOKE_AMOUNT_PAISE:
        raise ValueError(f"amount_paise must be between 1 and {_MAX_SMOKE_AMOUNT_PAISE}")
    if type(idempotency_key) is not str or not _IDEMPOTENCY_KEY.fullmatch(idempotency_key):
        raise ValueError("idempotency_key must be 10-64 alphanumeric, underscore or hyphen characters")


def run_provider_smoke(
    *,
    provider: Any,
    payment_id: str,
    amount_paise: int,
    idempotency_key: str,
    timeout_seconds: float = 180,
    poll_interval_seconds: float = 5,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Submit at most one refund POST, then poll/reconcile the same idempotency key."""
    if not 1 <= amount_paise <= _MAX_SMOKE_AMOUNT_PAISE:
        raise ValueError("smoke amount exceeds the hard-coded 5,000-paise safety cap")
    if not 1 <= timeout_seconds <= 600:
        raise ValueError("timeout_seconds must be between 1 and 600")
    if not 0.2 <= poll_interval_seconds <= 30:
        raise ValueError("poll_interval_seconds must be between 0.2 and 30")

    payload = {
        "payment_id": payment_id,
        "amount": amount_paise,
        "order_id": "GHOSTCAP-TEST-MODE-SMOKE",
        "notes": {"source": "ghostcap-test-mode-smoke"},
    }
    try:
        result = provider.execute(
            operation="normal_refund",
            payload=payload,
            idempotency_key=idempotency_key,
        )
        status = result.status
        provider_reference = result.provider_reference
        response = result.response
    except AmbiguousProviderOutcome:
        status = "UNKNOWN"
        provider_reference = None
        response = None
    except ProviderRetryableError:
        raise SmokeCheckError(
            "provider confirmed the request was not accepted; rerun only with the same idempotency key"
        ) from None
    except ProviderPermanentError as exc:
        raise SmokeCheckError(f"provider permanently rejected the test refund ({str(exc)[:100]})") from None
    except Exception:
        raise SmokeCheckError("provider request failed; no automatic re-submission was attempted") from None

    if status == "SUCCEEDED":
        return {
            "status": "SUCCEEDED",
            "provider_reference": mask_identifier(provider_reference),
            "amount_paise": amount_paise,
            "payment_id": mask_identifier(payment_id),
            "idempotency_key": mask_identifier(idempotency_key),
        }
    if status == "FAILED":
        raise SmokeCheckError("Razorpay Test Mode reported a failed refund")
    if status not in {"PENDING", "UNKNOWN"}:
        raise SmokeCheckError("provider returned an unsupported refund status")

    deadline = monotonic() + timeout_seconds
    while monotonic() < deadline:
        try:
            lookup = provider.lookup_by_idempotency_key(
                operation="normal_refund",
                idempotency_key=idempotency_key,
                payload=payload,
            )
        except Exception:
            lookup = None
        if lookup is not None:
            if lookup.status == "SUCCEEDED":
                return {
                    "status": "SUCCEEDED",
                    "provider_reference": mask_identifier(lookup.provider_reference),
                    "amount_paise": amount_paise,
                    "payment_id": mask_identifier(payment_id),
                    "idempotency_key": mask_identifier(idempotency_key),
                    "reconciled": True,
                }
            if lookup.status == "FAILED":
                raise SmokeCheckError("Razorpay Test Mode reported a failed refund")
            # PENDING, UNKNOWN and NOT_FOUND do not trigger a second POST.
        sleep(min(poll_interval_seconds, max(0, deadline - monotonic())))

    raise SmokeCheckError(
        "refund outcome is not terminal; inspect the same idempotency key in Razorpay before taking further action"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run one explicitly confirmed Razorpay Test Mode refund smoke check.")
    parser.add_argument("--payment-id", required=True)
    parser.add_argument("--amount-paise", required=True, type=int)
    parser.add_argument("--idempotency-key", required=True)
    parser.add_argument(
        "--confirm-test-mode",
        action="store_true",
        help="confirm that the payment and credentials are from Razorpay Test Mode",
    )
    parser.add_argument("--timeout-seconds", type=float, default=180)
    parser.add_argument("--poll-interval-seconds", type=float, default=5)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    key_id = os.getenv("RAZORPAY_TEST_KEY_ID", "")
    key_secret = os.getenv("RAZORPAY_TEST_KEY_SECRET", "")
    try:
        validate_smoke_inputs(
            key_id=key_id,
            key_secret=key_secret,
            payment_id=args.payment_id,
            amount_paise=args.amount_paise,
            idempotency_key=args.idempotency_key,
            confirmed=args.confirm_test_mode,
        )
        provider = RazorpayRefundProvider(
            key_id=key_id,
            key_secret=key_secret,
            expected_currency="INR",
        )
        result = run_provider_smoke(
            provider=provider,
            payment_id=args.payment_id,
            amount_paise=args.amount_paise,
            idempotency_key=args.idempotency_key,
            timeout_seconds=args.timeout_seconds,
            poll_interval_seconds=args.poll_interval_seconds,
        )
    except Exception as exc:
        # Do not print provider response bodies, API credentials or request headers.
        print(json.dumps({"status": "NOT_VERIFIED", "reason": str(exc)[:180]}), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
