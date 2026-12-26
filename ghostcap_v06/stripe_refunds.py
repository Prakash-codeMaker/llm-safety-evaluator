"""Stripe API client and signed GHOSTCAP corroboration for refund operations.

Read methods retrieve account/refund state over certificate-validated HTTPS.
The explicit create_refund method is the only write operation and is used by
the separate Stripe action service with a pinned Connect account, a server-side
PaymentIntent mapping, and an idempotency key.
"""
from __future__ import annotations

import argparse
import base64
import errno
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .external_attestations import create_external_attestation

STRIPE_API_BASE_URL = "https://api.stripe.com"
STRIPE_API_VERSION = "2026-12-16.endive"
MAX_STRIPE_RESPONSE_BYTES = 1024 * 1024
MAX_SIGNING_KEY_BYTES = 64 * 1024
_ACCOUNT_ID_RE = re.compile(r"acct_[A-Za-z0-9]{8,64}")
_REFUND_ID_RE = re.compile(r"re_[A-Za-z0-9]{8,80}")
_API_VERSION_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.[A-Za-z0-9_-]{1,40}")
_REFUND_OUTCOMES = {
    "succeeded": "succeeded",
    "failed": "failed",
    "pending": "pending",
    "requires_action": "pending",
    "canceled": "canceled",
}


class StripeAdapterError(RuntimeError):
    """Sanitized, non-secret Stripe adapter error."""


Transport = Callable[
    [str, str, Mapping[str, str], float],
    tuple[int, bytes, str],
]
PostTransport = Callable[
    [str, Mapping[str, str], bytes, float],
    tuple[int, bytes, str],
]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward an authenticated request or key to a redirect target.
        return None


def _urllib_get(
    method: str,
    url: str,
    headers: Mapping[str, str],
    timeout: float,
) -> tuple[int, bytes, str]:
    if method != "GET":
        raise StripeAdapterError("Stripe adapter permits GET requests only")
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(MAX_STRIPE_RESPONSE_BYTES + 1)
            content_type = response.headers.get("Content-Type", "")
            return response.status, body, content_type
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        finally:
            return exc.code, b"", exc.headers.get("Content-Type", "") if exc.headers else ""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # Do not interpolate exception text: some HTTP stacks include request
        # metadata in diagnostics, and the API key must never reach logs.
        raise StripeAdapterError("Stripe HTTPS request failed") from exc



def _urllib_post(
    url: str,
    headers: Mapping[str, str],
    body: bytes,
    timeout: float,
) -> tuple[int, bytes, str]:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_STRIPE_RESPONSE_BYTES + 1)
            return response.status, raw, response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        finally:
            return exc.code, b"", exc.headers.get("Content-Type", "") if exc.headers else ""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StripeAdapterError("Stripe HTTPS request failed") from exc


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Stripe response contains duplicate JSON object keys")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("Stripe response contains a non-standard JSON constant")


def _object_id(value: Any, label: str) -> str:
    if isinstance(value, dict):
        value = value.get("id")
    if type(value) is not str or not value or len(value) > 128:
        raise StripeAdapterError(f"Stripe returned an invalid {label} reference")
    return value


def _iso_utc(unix_seconds: int) -> str:
    try:
        return datetime.fromtimestamp(unix_seconds, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError) as exc:
        raise StripeAdapterError("Stripe returned an invalid refund creation timestamp") from exc


class StripeAPIClient:
    """Minimal Stripe API client with bounded strict reads and one explicit refund-create operation."""

    def __init__(
        self,
        secret_key: str,
        *,
        api_version: str = STRIPE_API_VERSION,
        timeout: float = 15.0,
        transport: Transport | None = None,
        post_transport: PostTransport | None = None,
    ) -> None:
        if type(secret_key) is not str or not (
            secret_key.startswith("sk_test_")
            or secret_key.startswith("sk_live_")
            or secret_key.startswith("rk_test_")
            or secret_key.startswith("rk_live_")
        ):
            raise ValueError("Stripe secret key must use a supported sk_ or rk_ test/live prefix")
        if any(ch.isspace() for ch in secret_key) or any(ch in secret_key for ch in "\r\n"):
            raise ValueError("Stripe secret key contains invalid whitespace")
        if len(secret_key) > 4096:
            raise ValueError("Stripe secret key exceeds the supported length")
        if type(api_version) is not str or _API_VERSION_RE.fullmatch(api_version) is None:
            raise ValueError("Stripe API version must use YYYY-MM-DD.codename format")
        if type(timeout) not in (int, float) or not (1 <= timeout <= 60):
            raise ValueError("Stripe request timeout must be between 1 and 60 seconds")

        self._secret_key = secret_key
        self.api_version = api_version
        self.timeout = float(timeout)
        self._transport = transport or _urllib_get
        self._post_transport = post_transport or _urllib_post
        self._mode = "test" if secret_key.startswith(("sk_test_", "rk_test_")) else "live"

    @property
    def api_key_mode(self) -> str:
        """Return the test/live scope inferred from the authenticated key prefix."""
        return self._mode

    def _get_json(
        self,
        path: str,
        *,
        account_context: str | None = None,
    ) -> dict[str, Any]:
        if not path.startswith("/v1/") or "?" in path or "#" in path:
            raise StripeAdapterError("Stripe adapter received an invalid fixed API path")
        headers = {
            "Accept": "application/json",
            "Stripe-Version": self.api_version,
            "Authorization": "Basic " + base64.b64encode(
                (self._secret_key + ":").encode("utf-8")
            ).decode("ascii"),
        }
        if account_context is not None:
            headers["Stripe-Account"] = account_context

        status, body, content_type = self._transport(
            "GET", STRIPE_API_BASE_URL + path, headers, self.timeout,
        )
        if status != 200:
            # Never include response bodies, request headers or credentials.
            raise StripeAdapterError(f"Stripe API returned HTTP {status}")
        if not content_type.lower().split(";", 1)[0].strip() == "application/json":
            raise StripeAdapterError("Stripe API response was not application/json")
        if type(body) is not bytes or len(body) > MAX_STRIPE_RESPONSE_BYTES:
            raise StripeAdapterError("Stripe API response exceeded the configured size limit")
        try:
            parsed = json.loads(
                body.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise StripeAdapterError("Stripe API returned malformed strict JSON") from exc
        if type(parsed) is not dict:
            raise StripeAdapterError("Stripe API response must be a JSON object")
        return parsed


    def _post_form(
        self,
        path: str,
        *,
        fields: Mapping[str, str | int],
        idempotency_key: str,
        account_context: str,
    ) -> dict[str, Any]:
        if not path.startswith("/v1/") or "?" in path or "#" in path:
            raise StripeAdapterError("Stripe adapter received an invalid fixed API path")
        if type(idempotency_key) is not str or not (1 <= len(idempotency_key) <= 255):
            raise ValueError("Stripe idempotency key must contain 1-255 characters")
        if type(account_context) is not str or _ACCOUNT_ID_RE.fullmatch(account_context) is None:
            raise ValueError("Stripe connected account ID is invalid")
        encoded_fields: dict[str, str] = {}
        for name, value in fields.items():
            if type(name) is not str or not name or type(value) not in (str, int):
                raise ValueError("Stripe form fields must contain string names and string/integer values")
            encoded_fields[name] = str(value)
        body = urllib.parse.urlencode(encoded_fields).encode("ascii")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "Stripe-Version": self.api_version,
            "Authorization": "Basic " + base64.b64encode(
                (self._secret_key + ":").encode("utf-8")
            ).decode("ascii"),
            "Stripe-Account": account_context,
            "Idempotency-Key": idempotency_key,
        }
        status, response_body, content_type = self._post_transport(
            STRIPE_API_BASE_URL + path, headers, body, self.timeout,
        )
        if status not in (200, 201):
            raise StripeAdapterError(f"Stripe API returned HTTP {status}")
        if content_type.lower().split(";", 1)[0].strip() != "application/json":
            raise StripeAdapterError("Stripe API response was not application/json")
        if type(response_body) is not bytes or len(response_body) > MAX_STRIPE_RESPONSE_BYTES:
            raise StripeAdapterError("Stripe API response exceeded the configured size limit")
        try:
            parsed = json.loads(
                response_body.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise StripeAdapterError("Stripe API returned malformed strict JSON") from exc
        if type(parsed) is not dict:
            raise StripeAdapterError("Stripe API response must be a JSON object")
        return parsed

    def create_refund(
        self,
        *,
        account_id: str,
        payment_intent_id: str,
        amount_minor: int,
        currency: str,
        idempotency_key: str,
        metadata: Mapping[str, str],
    ) -> dict[str, Any]:
        """Create one Connect refund with Stripe-side idempotency."""
        if type(account_id) is not str or _ACCOUNT_ID_RE.fullmatch(account_id) is None:
            raise ValueError("Stripe account ID must have the acct_ prefix and a valid identifier")
        if type(payment_intent_id) is not str or not re.fullmatch(r"pi_[A-Za-z0-9]{8,80}", payment_intent_id):
            raise ValueError("Stripe PaymentIntent ID must have the pi_ prefix and a valid identifier")
        if type(amount_minor) is not int or amount_minor <= 0:
            raise ValueError("refund amount must be a positive integer in minor currency units")
        if type(currency) is not str or re.fullmatch(r"[a-z]{3}", currency) is None:
            raise ValueError("refund currency must be a lowercase three-letter code")
        if not isinstance(metadata, Mapping) or any(
            type(key) is not str or not re.fullmatch(r"[A-Za-z0-9_]{1,40}", key)
            or type(value) is not str or len(value) > 500
            for key, value in metadata.items()
        ):
            raise ValueError("Stripe refund metadata must be a bounded string map")
        self.retrieve_account(account_id)
        fields: dict[str, str | int] = {
            "payment_intent": payment_intent_id,
            "amount": amount_minor,
            "currency": currency,
        }
        for key, value in metadata.items():
            fields["metadata[" + key + "]"] = value
        refund = self._post_form(
            "/v1/refunds",
            fields=fields,
            idempotency_key=idempotency_key,
            account_context=account_id,
        )
        if refund.get("object") != "refund" or type(refund.get("id")) is not str:
            raise StripeAdapterError("Stripe refund creation response has an invalid object identity")
        if type(refund.get("amount")) is not int or refund["amount"] != amount_minor:
            raise StripeAdapterError("Stripe refund creation response amount does not match the request")
        if refund.get("currency") != currency:
            raise StripeAdapterError("Stripe refund creation response currency does not match the request")
        if _object_id(refund.get("payment_intent"), "PaymentIntent") != payment_intent_id:
            raise StripeAdapterError("Stripe refund creation response PaymentIntent does not match the request")
        return {"id": refund["id"], "object": "refund"}

    def create_test_payment_intent(
        self,
        *,
        account_id: str,
        amount_minor: int,
        currency: str,
        idempotency_key: str,
        smoke_test_id: str,
        payment_method: str = "pm_card_in",
        confirm: bool = True,
    ) -> dict[str, Any]:
        """Create a narrowly scoped direct charge with a Stripe test key only.

        When confirm=False, the returned client secret is intended only for a
        short-lived, loopback browser handoff using Stripe.js to complete 3DS.
        """
        if self._mode != "test":
            raise ValueError("GHOSTCAP smoke tests refuse to create PaymentIntents outside Stripe test mode")
        if type(account_id) is not str or _ACCOUNT_ID_RE.fullmatch(account_id) is None:
            raise ValueError("Stripe connected account ID is invalid")
        if type(amount_minor) is not int or not (50 <= amount_minor <= 50000):
            raise ValueError("smoke-test amount must be between 50 and 50000 minor units")
        if type(currency) is not str or re.fullmatch(r"[a-z]{3}", currency) is None:
            raise ValueError("smoke-test currency must be a lowercase three-letter code")
        if type(smoke_test_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", smoke_test_id):
            raise ValueError("smoke_test_id must be a 32-character lowercase hexadecimal identifier")
        if type(payment_method) is not str or payment_method not in {
            "pm_card_in", "pm_card_visa", "pm_card_threeDSecure2Required"
        }:
            raise ValueError("unsupported Stripe test PaymentMethod fixture")
        if type(confirm) is not bool:
            raise ValueError("confirm must be a boolean")
        if type(idempotency_key) is not str or not re.fullmatch(r"ghostcap-smoke-pi-[a-f0-9]{32}", idempotency_key):
            raise ValueError("smoke-test PaymentIntent idempotency key is malformed")

        self.retrieve_account(account_id)
        payment_intent = self._post_form(
            "/v1/payment_intents",
            fields={
                "amount": amount_minor,
                "currency": currency,
                "payment_method": payment_method,
                "confirm": "true" if confirm else "false",
                "capture_method": "automatic",
                "description": "GHOSTCAP automated Stripe test-mode smoke payment",
                "metadata[ghostcap_smoke_test]": smoke_test_id,
            },
            idempotency_key=idempotency_key,
            account_context=account_id,
        )
        payment_intent_id = payment_intent.get("id")
        expected_status = "succeeded" if confirm else "requires_confirmation"
        client_secret = payment_intent.get("client_secret")
        if (
            payment_intent.get("object") != "payment_intent"
            or type(payment_intent_id) is not str
            or not re.fullmatch(r"pi_[A-Za-z0-9]{8,80}", payment_intent_id)
        ):
            raise StripeAdapterError("Stripe did not return a valid test PaymentIntent identity")
        if payment_intent.get("status") != expected_status:
            raise StripeAdapterError("Stripe test PaymentIntent did not enter its expected initial state")
        if not confirm and (
            type(client_secret) is not str
            or not re.fullmatch(re.escape(payment_intent_id) + r"_secret_[A-Za-z0-9]+", client_secret)
        ):
            raise StripeAdapterError("Stripe test PaymentIntent did not return a valid client secret")
        if payment_intent.get("amount") != amount_minor or payment_intent.get("currency") != currency:
            raise StripeAdapterError("Stripe test PaymentIntent amount or currency did not match")
        if payment_intent.get("livemode") is not False:
            raise StripeAdapterError("Stripe test PaymentIntent response did not explicitly report livemode=false")
        result = {
            "id": payment_intent_id,
            "status": expected_status,
            "amount": amount_minor,
            "currency": currency,
            "livemode": False,
            "payment_method": payment_method,
        }
        if not confirm:
            result["client_secret"] = client_secret
        return result

    def retrieve_payment_intent(self, account_id: str, payment_intent_id: str) -> dict[str, Any]:
        """Re-read a connected-account PaymentIntent and return allow-listed state."""
        if type(account_id) is not str or _ACCOUNT_ID_RE.fullmatch(account_id) is None:
            raise ValueError("Stripe account ID must have the acct_ prefix and a valid identifier")
        if type(payment_intent_id) is not str or not re.fullmatch(r"pi_[A-Za-z0-9]{8,80}", payment_intent_id):
            raise ValueError("Stripe PaymentIntent ID must have the pi_ prefix and a valid identifier")
        self.retrieve_account(account_id)
        payment_intent = self._get_json(
            "/v1/payment_intents/" + payment_intent_id,
            account_context=account_id,
        )
        if payment_intent.get("object") != "payment_intent" or payment_intent.get("id") != payment_intent_id:
            raise StripeAdapterError("Stripe PaymentIntent response identity did not match the requested object")
        amount = payment_intent.get("amount")
        currency = payment_intent.get("currency")
        status = payment_intent.get("status")
        livemode = payment_intent.get("livemode")
        if type(amount) is not int or amount <= 0:
            raise StripeAdapterError("Stripe PaymentIntent amount is malformed")
        if type(currency) is not str or re.fullmatch(r"[a-z]{3}", currency) is None:
            raise StripeAdapterError("Stripe PaymentIntent currency is malformed")
        if type(status) is not str or not status or len(status) > 64:
            raise StripeAdapterError("Stripe PaymentIntent status is malformed")
        if type(livemode) is not bool:
            raise StripeAdapterError("Stripe PaymentIntent livemode flag is malformed")
        return {
            "id": payment_intent_id,
            "status": status,
            "amount": amount,
            "currency": currency,
            "livemode": livemode,
        }

    def retrieve_account(self, account_id: str) -> dict[str, Any]:
        if type(account_id) is not str or _ACCOUNT_ID_RE.fullmatch(account_id) is None:
            raise ValueError("Stripe account ID must have the acct_ prefix and a valid identifier")
        account = self._get_json("/v1/accounts/" + account_id)
        if account.get("object") != "account" or account.get("id") != account_id:
            raise StripeAdapterError("Stripe account response identity did not match the requested account")
        return {
            "id": account_id,
            "object": "account",
        }

    def retrieve_refund(self, account_id: str, refund_id: str) -> dict[str, Any]:
        if type(account_id) is not str or _ACCOUNT_ID_RE.fullmatch(account_id) is None:
            raise ValueError("Stripe account ID must have the acct_ prefix and a valid identifier")
        if type(refund_id) is not str or _REFUND_ID_RE.fullmatch(refund_id) is None:
            raise ValueError("Stripe refund ID must have the re_ prefix and a valid identifier")

        # Prove that the API credential can read the caller-pinned account,
        # then scope the refund read to that account using Stripe Connect.
        self.retrieve_account(account_id)
        refund = self._get_json(
            "/v1/refunds/" + refund_id,
            account_context=account_id,
        )
        if refund.get("object") != "refund" or refund.get("id") != refund_id:
            raise StripeAdapterError("Stripe refund response identity did not match the requested refund")

        amount = refund.get("amount")
        created = refund.get("created")
        currency = refund.get("currency")
        raw_status = refund.get("status")
        status = "unknown" if raw_status is None else raw_status
        if type(amount) is not int or amount <= 0:
            raise StripeAdapterError("Stripe refund amount must be a positive integer in minor currency units")
        if type(created) is not int or created <= 0:
            raise StripeAdapterError("Stripe refund created must be a positive Unix timestamp")
        if type(currency) is not str or re.fullmatch(r"[a-z]{3}", currency) is None:
            raise StripeAdapterError("Stripe refund currency must be a lowercase three-letter code")
        if type(status) is not str or not status or len(status) > 64:
            raise StripeAdapterError("Stripe refund status is malformed")
        # Stripe's Refund object does not expose a livemode attribute. The
        # request's test/live scope is determined by the authenticated API key.

        charge_raw = refund.get("charge")
        charge_id = None if charge_raw is None else _object_id(charge_raw, "charge")
        payment_intent_raw = refund.get("payment_intent")
        payment_intent_id = None if payment_intent_raw is None else _object_id(
            payment_intent_raw, "PaymentIntent",
        )
        # Stripe documents both references as nullable. Preserve nulls rather
        # than inventing a relationship or rejecting a provider-valid record.
        reason = refund.get("reason")
        if reason is not None and (type(reason) is not str or len(reason) > 128):
            raise StripeAdapterError("Stripe refund reason is malformed")

        # Only an explicit allow-list is copied; no customer data, metadata,
        # card details, URLs or unneeded provider fields enter the package.
        return {
            "provider": "stripe",
            "account_id": account_id,
            "refund_id": refund_id,
            "amount_minor": amount,
            "currency": currency,
            "charge_id": charge_id,
            "payment_intent_id": payment_intent_id,
            "status": status,
            "reason": reason,
            "created_unix": created,
            "created_at": _iso_utc(created),
            "api_key_mode": self._mode,
        }


def create_stripe_refund_attestation(
    client: StripeAPIClient,
    *,
    account_id: str,
    refund_id: str,
    issuer_id: str,
    key_id: str,
    run_id: str,
    task_id: str,
    action_id: str,
    issuer_private_key_pem: str | bytes,
) -> dict[str, Any]:
    """Retrieve an authoritative Stripe refund record and sign its allow-listed evidence."""
    if not isinstance(client, StripeAPIClient):
        raise ValueError("client must be a StripeAPIClient")
    evidence = client.retrieve_refund(account_id, refund_id)
    status = evidence["status"]
    outcome = _REFUND_OUTCOMES.get(status, "unknown")
    return create_external_attestation(
        evidence,
        issuer_id=issuer_id,
        key_id=key_id,
        source_system="stripe-connect:" + account_id,
        attestation_id="stripe-refund-" + refund_id,
        source_record_id=refund_id,
        run_id=run_id,
        task_id=task_id,
        action_id=action_id,
        source_timestamp=evidence["created_at"],
        source_timestamp_semantics="provider_record_time",
        outcome=outcome,
        private_key_pem=issuer_private_key_pem,
    )


def _read_private_key_file(path: Path) -> bytes:
    """Read a private key through a checked descriptor, without following symlinks."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("issuer private key path must be a regular non-symlink file") from None
        raise

    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("issuer private key path must be a regular non-symlink file")
        if info.st_size <= 0 or info.st_size > MAX_SIGNING_KEY_BYTES:
            raise ValueError("issuer private key file must be between 1 byte and 64 KiB")
        if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("issuer private key file must be mode 0600 or stricter")

        # Verify the path still names this regular file. This also enforces
        # the no-symlink rule on platforms without O_NOFOLLOW.
        try:
            path_info = path.stat(follow_symlinks=False)
        except OSError:
            raise ValueError("issuer private key path changed while being opened") from None
        if (
            not stat.S_ISREG(path_info.st_mode)
            or (path_info.st_dev, path_info.st_ino) != (info.st_dev, info.st_ino)
        ):
            raise ValueError("issuer private key path must be a regular non-symlink file")

        with os.fdopen(fd, "rb") as handle:
            fd = -1  # Ownership transferred to the file object.
            raw = handle.read(MAX_SIGNING_KEY_BYTES + 1)
            final_info = os.fstat(handle.fileno())
            if (
                len(raw) == 0
                or len(raw) > MAX_SIGNING_KEY_BYTES
                or len(raw) != final_info.st_size
                or (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                != (final_info.st_size, final_info.st_mtime_ns, final_info.st_ctime_ns)
            ):
                raise ValueError("issuer private key file changed or exceeded the configured size limit")
            return raw
    finally:
        if fd >= 0:
            os.close(fd)


def _write_private_output(path: Path, content: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except BaseException:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostcap-stripe-refund-attest",
        description="Read a Stripe refund and emit a GHOSTCAP external-action attestation.",
    )
    parser.add_argument("--account-id", required=True, help="Stripe connected account ID from trusted account configuration")
    parser.add_argument("--refund-id", required=True, help="existing Stripe refund ID (re_...)")
    parser.add_argument("--run-id", required=True, help="expected GHOSTCAP run ID from independent run control")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--action-id", required=True, help="contract action ID that this refund is intended to corroborate")
    parser.add_argument("--issuer-id", required=True, help="independent auditor/issuer identity")
    parser.add_argument("--key-id", required=True, help="issuer Ed25519 key ID")
    parser.add_argument("--issuer-private-key-file", required=True, type=Path)
    parser.add_argument("--api-version", default=STRIPE_API_VERSION, help="Stripe API version (default: pinned current version)")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument(
        "--test-mode-only",
        action="store_true",
        help="refuse live-mode API keys before making any Stripe request",
    )
    parser.add_argument("--out", required=True, type=Path, help="new output path; created with mode 0600")
    parser.add_argument("--quiet", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        api_key = os.environ.get("GHOSTCAP_STRIPE_SECRET_KEY")
        if not api_key:
            raise ValueError("GHOSTCAP_STRIPE_SECRET_KEY environment variable is required")
        private_key = _read_private_key_file(args.issuer_private_key_file)
        client = StripeAPIClient(
            api_key,
            api_version=args.api_version,
            timeout=args.timeout,
        )
        if args.test_mode_only and client.api_key_mode != "test":
            raise ValueError("--test-mode-only refuses a live-mode Stripe API key")
        package = create_stripe_refund_attestation(
            client,
            account_id=args.account_id,
            refund_id=args.refund_id,
            issuer_id=args.issuer_id,
            key_id=args.key_id,
            run_id=args.run_id,
            task_id=args.task_id,
            action_id=args.action_id,
            issuer_private_key_pem=private_key,
        )
        encoded = json.dumps(package, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        _write_private_output(args.out, encoded)
        if not args.quiet:
            sys.stdout.write(json.dumps({
                "written": str(args.out),
                "provider": "stripe",
                "account_id": args.account_id,
                "refund_id": args.refund_id,
                "outcome": _REFUND_OUTCOMES.get(package["evidence"]["status"], "unknown"),
            }, indent=2) + "\n")
        return 0
    except (OSError, UnicodeError, ValueError, StripeAdapterError, RuntimeError) as exc:
        if not args.quiet:
            sys.stderr.write(f"ghostcap-stripe-refund-attest: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
