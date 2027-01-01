"""Stripe refund evidence verification primitives.

This is a per-resource evidence adapter building block, not a complete
EffectObserverAdapter. It verifies Stripe webhook authenticity, independently
retrieves the provider Event and Refund objects, and signs a narrowly scoped
per-call receipt. It deliberately cannot finalize a whole run or prove the
absence of other effects.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .observer_protocol import AdapterCapabilities
from .provenance import create_effect_observer_receipt


MAX_WEBHOOK_BYTES = 1_048_576
MAX_API_RESPONSE_BYTES = 2_097_152
_STRIPE_ID = re.compile(r"^[A-Za-z0-9_]{3,128}$")
_CORRELATION_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_CURRENCY = re.compile(r"^[a-z]{3}$")


class StripeEvidenceError(RuntimeError):
    """A Stripe event or object cannot support the requested evidence claim."""


class StripeWebhookSignatureError(StripeEvidenceError):
    """A webhook signature is malformed, stale or invalid."""


@dataclass(frozen=True, slots=True)
class StripeWebhookEvent:
    event_id: str
    event_type: str
    created: int
    livemode: bool
    request_id: str | None
    idempotency_key: str | None
    object_id: str
    object_type: str
    object_snapshot: dict[str, Any]
    raw_event: dict[str, Any]
    signature_timestamp: int


@dataclass(frozen=True, slots=True)
class StripeRefundExpectation:
    run_id: str
    call_id: str
    payment_intent_id: str
    amount: int
    currency: str
    idempotency_key: str
    livemode: bool

    def __post_init__(self) -> None:
        for name in ("run_id", "call_id", "payment_intent_id", "idempotency_key"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value or not _CORRELATION_ID.fullmatch(value):
                raise ValueError(f"{name} must be a non-empty, bounded identifier")
        if not isinstance(self.amount, int) or isinstance(self.amount, bool) or self.amount <= 0:
            raise ValueError("amount must be a positive integer in the currency's minor unit")
        if not isinstance(self.currency, str) or not _CURRENCY.fullmatch(self.currency):
            raise ValueError("currency must be a lowercase three-letter code")
        if type(self.livemode) is not bool:
            raise TypeError("livemode must be a boolean")


def _strict_json_object(raw: bytes, field: str) -> dict[str, Any]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique_object,
            parse_constant=lambda item: (_ for _ in ()).throw(ValueError(f"invalid JSON constant: {item}")),
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise StripeEvidenceError(f"{field} is not strict UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise StripeEvidenceError(f"{field} must be a JSON object")
    return value


def verify_stripe_webhook(
    raw_body: bytes,
    signature_header: str,
    endpoint_secret: str,
    *,
    tolerance_seconds: int = 300,
    now: int | None = None,
) -> StripeWebhookEvent:
    """Verify Stripe's v1 HMAC over the exact raw body and parse a snapshot event.

    Unknown signature-header fields are ignored, as Stripe may add optional
    metadata. Only the timestamp and one matching v1 signature are trusted.
    """
    if not isinstance(raw_body, bytes) or not raw_body or len(raw_body) > MAX_WEBHOOK_BYTES:
        raise StripeWebhookSignatureError("raw webhook body must be 1 byte to 1 MiB")
    if not isinstance(endpoint_secret, str) or not endpoint_secret.startswith("whsec_"):
        raise StripeWebhookSignatureError("a Stripe webhook endpoint secret is required")
    if not isinstance(signature_header, str) or len(signature_header) > 16_384:
        raise StripeWebhookSignatureError("Stripe-Signature header is missing or too large")
    if not isinstance(tolerance_seconds, int) or isinstance(tolerance_seconds, bool) or not 1 <= tolerance_seconds <= 86_400:
        raise ValueError("tolerance_seconds must be between 1 and 86400")

    timestamp: int | None = None
    signatures: list[str] = []
    for part in signature_header.split(","):
        key, separator, value = part.strip().partition("=")
        if not separator or not key or not value:
            continue
        if key == "t":
            if timestamp is not None:
                raise StripeWebhookSignatureError("Stripe-Signature contains multiple timestamps")
            try:
                timestamp = int(value)
            except ValueError as exc:
                raise StripeWebhookSignatureError("Stripe-Signature timestamp is invalid") from exc
        elif key == "v1":
            if re.fullmatch(r"[0-9a-f]{64}", value):
                signatures.append(value)

    if timestamp is None or not signatures:
        raise StripeWebhookSignatureError("Stripe-Signature must contain t and at least one valid v1 value")
    current_time = int(time.time()) if now is None else now
    if not isinstance(current_time, int) or isinstance(current_time, bool):
        raise TypeError("now must be an integer Unix timestamp")
    if abs(current_time - timestamp) > tolerance_seconds:
        raise StripeWebhookSignatureError("Stripe webhook signature timestamp is outside the tolerance window")

    signed_payload = str(timestamp).encode("ascii") + b"." + raw_body
    expected = hmac.new(
        endpoint_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in signatures):
        raise StripeWebhookSignatureError("Stripe webhook signature verification failed")

    event = _strict_json_object(raw_body, "Stripe webhook")
    event_id = event.get("id")
    event_type = event.get("type")
    created = event.get("created")
    livemode = event.get("livemode")
    data = event.get("data")
    request = event.get("request")
    if not isinstance(event_id, str) or not event_id.startswith("evt_") or not _STRIPE_ID.fullmatch(event_id):
        raise StripeEvidenceError("Stripe event ID is invalid")
    if not isinstance(event_type, str) or not event_type:
        raise StripeEvidenceError("Stripe event type is missing")
    if not isinstance(created, int) or isinstance(created, bool) or created <= 0:
        raise StripeEvidenceError("Stripe event creation timestamp is invalid")
    if type(livemode) is not bool:
        raise StripeEvidenceError("Stripe event livemode must be boolean")
    if not isinstance(data, Mapping) or not isinstance(data.get("object"), Mapping):
        raise StripeEvidenceError("Stripe event has no data.object")
    obj = dict(data["object"])
    object_id = obj.get("id")
    object_type = obj.get("object")
    if not isinstance(object_id, str) or not _STRIPE_ID.fullmatch(object_id):
        raise StripeEvidenceError("Stripe event resource ID is invalid")
    if not isinstance(object_type, str) or not object_type:
        raise StripeEvidenceError("Stripe event resource type is missing")
    if request is None:
        request_id = None
        idempotency_key = None
    elif isinstance(request, Mapping):
        request_id = request.get("id")
        idempotency_key = request.get("idempotency_key")
        if request_id is not None and not isinstance(request_id, str):
            raise StripeEvidenceError("Stripe event request ID is invalid")
        if idempotency_key is not None and not isinstance(idempotency_key, str):
            raise StripeEvidenceError("Stripe event idempotency key is invalid")
    else:
        raise StripeEvidenceError("Stripe event request field is invalid")

    return StripeWebhookEvent(
        event_id=event_id,
        event_type=event_type,
        created=created,
        livemode=livemode,
        request_id=request_id,
        idempotency_key=idempotency_key,
        object_id=object_id,
        object_type=object_type,
        object_snapshot=obj,
        raw_event=event,
        signature_timestamp=timestamp,
    )


class StripeReadOnlyAPI:
    """Minimal HTTPS-only Stripe API client; this client never issues mutations."""

    _BASE_URL = "https://api.stripe.com"

    def __init__(self, secret_key: str, *, timeout: float = 8.0) -> None:
        if not isinstance(secret_key, str) or not secret_key.startswith(("sk_test_", "sk_live_", "rk_test_", "rk_live_")):
            raise ValueError("Stripe secret or restricted API key is required")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0.1 <= timeout <= 30:
            raise ValueError("timeout must be between 0.1 and 30 seconds")
        self._secret_key = secret_key
        self.timeout = float(timeout)
        self.livemode = "_live_" in secret_key[:8]

    @staticmethod
    def _validate_object_id(value: str, prefix: str, field: str) -> str:
        if not isinstance(value, str) or not value.startswith(prefix) or not _STRIPE_ID.fullmatch(value):
            raise StripeEvidenceError(f"{field} is not a valid Stripe object ID")
        return value

    def _get(self, path: str) -> dict[str, Any]:
        token = base64.b64encode((self._secret_key + ":").encode("utf-8")).decode("ascii")
        request = urllib.request.Request(
            self._BASE_URL + path,
            method="GET",
            headers={
                "Authorization": "Basic " + token,
                "Accept": "application/json",
                "User-Agent": "ghostcap-stripe-evidence/0.1",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(MAX_API_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            # Do not include provider response bodies: they may contain sensitive data.
            raise StripeEvidenceError(f"Stripe read-only API request failed with HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise StripeEvidenceError("Stripe read-only API request failed") from exc
        if len(raw) > MAX_API_RESPONSE_BYTES:
            raise StripeEvidenceError("Stripe API response exceeded the 2 MiB limit")
        return _strict_json_object(raw, "Stripe API response")

    def retrieve_event(self, event_id: str) -> dict[str, Any]:
        safe_id = self._validate_object_id(event_id, "evt_", "event_id")
        return self._get("/v1/events/" + safe_id)

    def retrieve_refund(self, refund_id: str) -> dict[str, Any]:
        safe_id = self._validate_object_id(refund_id, "re_", "refund_id")
        return self._get("/v1/refunds/" + safe_id)


class StripeRefundEvidenceVerifier:
    """Verify one refund using provider-signed webhook + independent Stripe read-back.

    This primitive only attests to a specific refund resource and call. It does
    not establish complete coverage of all effects in a run, and it deliberately
    does not claim run-finalization or negative-effect assertions.
    """

    capabilities = AdapterCapabilities(
        adapter_id="stripe.refund.evidence",
        adapter_version="0.1.0",
        source_kind="http_api",
        source_system="Stripe",
        effect_scopes=("stripe.refund",),
        evidence_modes=("stripe_signed_webhook", "stripe_event_api_readback", "stripe_refund_api_readback"),
        consistency_model="provider_signed_event_plus_authoritative_refund_readback",
        supports_per_call_observation=True,
        supports_run_finalization=False,
        supports_negative_effect_assertions=False,
        supports_replay_protection=False,
        completeness_basis=(),
        limitations=(
            "verifies a single refund resource only; does not establish run-wide completeness",
            "does not prove the absence of other provider or non-provider effects",
            "event replay protection and durable run finalization are not implemented in this primitive",
            "requires the application to attach GHOSTCAP correlation metadata to the refund",
        ),
    )

    def __init__(
        self,
        api: StripeReadOnlyAPI,
        *,
        webhook_secret: str,
        observer_id: str,
        key_id: str,
        signer: Callable[[bytes], bytes],
        signature_tolerance_seconds: int = 300,
    ) -> None:
        if not isinstance(api, StripeReadOnlyAPI):
            raise TypeError("api must be a StripeReadOnlyAPI instance")
        if not callable(signer):
            raise TypeError("signer must be a trusted Ed25519 signing callback")
        if not isinstance(observer_id, str) or not observer_id.strip():
            raise ValueError("observer_id must be non-empty")
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be non-empty")
        if not isinstance(webhook_secret, str) or not webhook_secret.startswith("whsec_"):
            raise ValueError("webhook_secret must be a Stripe endpoint secret")
        if signature_tolerance_seconds < 1 or signature_tolerance_seconds > 86_400:
            raise ValueError("signature_tolerance_seconds must be between 1 and 86400")
        self.api = api
        self.webhook_secret = webhook_secret
        self.observer_id = observer_id
        self.key_id = key_id
        self.signer = signer
        self.signature_tolerance_seconds = signature_tolerance_seconds

    def verify_and_sign_refund(
        self,
        raw_webhook_body: bytes,
        signature_header: str,
        *,
        expected: StripeRefundExpectation,
        call_event: Mapping[str, Any],
        result_event: Mapping[str, Any],
        now: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(expected, StripeRefundExpectation):
            raise TypeError("expected must be a StripeRefundExpectation")
        if not isinstance(call_event, Mapping) or not isinstance(result_event, Mapping):
            raise TypeError("call_event and result_event must be objects")
        if call_event.get("call_id") != expected.call_id:
            raise StripeEvidenceError("call event ID does not match the expected GHOSTCAP call")
        if result_event.get("ok") not in (True, False) or not isinstance(result_event.get("result"), Mapping):
            raise StripeEvidenceError("result_event must preserve the captured tool outcome and result object")
        captured_result = result_event["result"]

        webhook_event = verify_stripe_webhook(
            raw_webhook_body,
            signature_header,
            self.webhook_secret,
            tolerance_seconds=self.signature_tolerance_seconds,
            now=now,
        )
        if webhook_event.event_type not in {"refund.created", "refund.updated"}:
            raise StripeEvidenceError("webhook event is not a supported refund event")
        if webhook_event.object_type != "refund":
            raise StripeEvidenceError("Stripe refund event data.object is not a refund")
        if webhook_event.livemode is not expected.livemode or self.api.livemode is not expected.livemode:
            raise StripeEvidenceError("Stripe test/live mode does not match the expected environment")
        if webhook_event.idempotency_key != expected.idempotency_key:
            raise StripeEvidenceError("Stripe event idempotency key does not match this tool call")

        refund_id = webhook_event.object_id
        captured_refund_id = captured_result.get("refund_id")
        if captured_refund_id is not None and captured_refund_id != refund_id:
            raise StripeEvidenceError("captured tool result refund ID does not match the provider event")

        # Re-fetch both provider records rather than trusting the webhook snapshot.
        authoritative_event = self.api.retrieve_event(webhook_event.event_id)
        if (
            authoritative_event.get("id") != webhook_event.event_id
            or authoritative_event.get("type") != webhook_event.event_type
            or authoritative_event.get("livemode") is not expected.livemode
        ):
            raise StripeEvidenceError("Stripe Event API read-back does not match the signed webhook")
        event_data = authoritative_event.get("data")
        if not isinstance(event_data, Mapping) or not isinstance(event_data.get("object"), Mapping):
            raise StripeEvidenceError("Stripe Event API read-back has no resource object")
        authoritative_event_object = event_data["object"]
        if authoritative_event_object.get("id") != refund_id or authoritative_event_object.get("object") != "refund":
            raise StripeEvidenceError("Stripe Event API resource does not match the signed webhook")

        authoritative_refund = self.api.retrieve_refund(refund_id)
        if authoritative_refund.get("object") != "refund" or authoritative_refund.get("id") != refund_id:
            raise StripeEvidenceError("Stripe Refund API read-back does not match the provider event")
        if authoritative_refund.get("amount") != expected.amount:
            raise StripeEvidenceError("Stripe refund amount does not match the expected tool arguments")
        if authoritative_refund.get("currency") != expected.currency:
            raise StripeEvidenceError("Stripe refund currency does not match the expected tool arguments")
        if authoritative_refund.get("payment_intent") != expected.payment_intent_id:
            raise StripeEvidenceError("Stripe refund PaymentIntent does not match the expected tool arguments")
        metadata = authoritative_refund.get("metadata")
        required_metadata = {
            "ghostcap_run_id": expected.run_id,
            "ghostcap_call_id": expected.call_id,
            "ghostcap_idempotency_key": expected.idempotency_key,
        }
        if not isinstance(metadata, Mapping) or any(metadata.get(key) != value for key, value in required_metadata.items()):
            raise StripeEvidenceError("Stripe refund is missing the expected GHOSTCAP correlation metadata")
        for field in ("amount", "currency", "payment_intent", "charge"):
            if authoritative_event_object.get(field) != authoritative_refund.get(field):
                raise StripeEvidenceError(f"Stripe Event and Refund API disagree on {field}")
        event_metadata = authoritative_event_object.get("metadata")
        if not isinstance(event_metadata, Mapping) or any(event_metadata.get(key) != value for key, value in required_metadata.items()):
            raise StripeEvidenceError("signed webhook snapshot does not contain the expected GHOSTCAP correlation metadata")

        status = authoritative_refund.get("status")
        if status not in {"pending", "requires_action", "succeeded", "failed", "canceled"}:
            raise StripeEvidenceError("Stripe refund has an unrecognized status")
        state = {
            "id": refund_id,
            "amount": expected.amount,
            "currency": expected.currency,
            "payment_intent": expected.payment_intent_id,
            "charge": authoritative_refund.get("charge"),
            "status": status,
            "metadata": dict(required_metadata),
            "event_id": webhook_event.event_id,
            "event_type": webhook_event.event_type,
            "request_id": webhook_event.request_id,
            "idempotency_key": webhook_event.idempotency_key,
        }
        observer_call_event = {
            "call_id": expected.call_id,
            "tool": call_event.get("tool") or "stripe.refunds.create",
            "arguments": dict(call_event.get("arguments") or {}),
            # A Stripe refund ID is provider-generated. The observer records that
            # this exact object did not exist before it was created.
            "state_before": {"stripe": {"refunds": {refund_id: None}}},
        }
        observer_result_event = {
            "ok": result_event["ok"],
            "result": dict(captured_result),
        }
        coverage = {
            "complete": True,
            "source": "stripe_api",
            "scope": "stripe.refund:" + refund_id,
            "evidence_modes": list(self.capabilities.evidence_modes),
            "boundary": "single_provider_resource_readback",
            "run_wide_completeness": False,
            "negative_effect_assertions": False,
        }
        receipt = create_effect_observer_receipt(
            None,
            observer_id=self.observer_id,
            key_id=self.key_id,
            run_id=expected.run_id,
            call_event=observer_call_event,
            result_event=observer_result_event,
            effects=[{
                "path": "stripe.refunds." + refund_id,
                "before": None,
                "after": state,
            }],
            coverage=coverage,
            state_after={"stripe": {"refunds": {refund_id: state}}},
            signer=self.signer,
        )
        return {
            "status": "verified_" + status,
            "effect_observed": True,
            "refund": state,
            "event_id": webhook_event.event_id,
            "receipt": receipt,
            "capabilities": self.capabilities,
        }
