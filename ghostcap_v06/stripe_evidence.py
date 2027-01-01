"""Stripe refund effect observer: signed webhook plus API read-back.

This reference adapter observes one specific refund resource. It does not claim
run-wide completeness, run finalization, or proof that no other effects occurred.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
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
    """Verify Stripe's v1 HMAC over the exact raw body and parse a snapshot event."""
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
        elif key == "v1" and re.fullmatch(r"[0-9a-f]{64}", value):
            signatures.append(value)

    if timestamp is None or not signatures:
        raise StripeWebhookSignatureError("Stripe-Signature must contain t and at least one valid v1 value")
    current_time = int(time.time()) if now is None else now
    if not isinstance(current_time, int) or isinstance(current_time, bool):
        raise TypeError("now must be an integer Unix timestamp")
    if abs(current_time - timestamp) > tolerance_seconds:
        raise StripeWebhookSignatureError("Stripe webhook signature timestamp is outside the tolerance window")

    signed_payload = str(timestamp).encode("ascii") + b"." + raw_body
    expected_signature = hmac.new(
        endpoint_secret.encode("utf-8"), signed_payload, hashlib.sha256
    ).hexdigest()
    if not any(hmac.compare_digest(expected_signature, candidate) for candidate in signatures):
        raise StripeWebhookSignatureError("Stripe webhook signature verification failed")

    event = _strict_json_object(raw_body, "Stripe webhook")
    event_id, event_type = event.get("id"), event.get("type")
    created, livemode = event.get("created"), event.get("livemode")
    data, request = event.get("data"), event.get("request")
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
    object_id, object_type = obj.get("id"), obj.get("object")
    if not isinstance(object_id, str) or not _STRIPE_ID.fullmatch(object_id):
        raise StripeEvidenceError("Stripe event resource ID is invalid")
    if not isinstance(object_type, str) or not object_type:
        raise StripeEvidenceError("Stripe event resource type is missing")
    if request is None:
        request_id, idempotency_key = None, None
    elif isinstance(request, Mapping):
        request_id, idempotency_key = request.get("id"), request.get("idempotency_key")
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
        if not isinstance(secret_key, str) or not secret_key.startswith(
            ("sk_test_", "sk_live_", "rk_test_", "rk_live_")
        ):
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

    def retrieve_payment_intent(self, payment_intent_id: str) -> dict[str, Any]:
        safe_id = self._validate_object_id(payment_intent_id, "pi_", "payment_intent_id")
        return self._get("/v1/payment_intents/" + safe_id)


class StripeRefundObserverAdapter:
    """Per-call Stripe refund observer with explicit UNKNOWN run-finalization.

    The webhook_lookup callback must read raw request bytes and the original
    Stripe-Signature header from a separately authenticated, durable webhook
    inbox. This reference adapter keeps run/checkpoint state in memory, so it
    is not horizontally scalable or crash durable.
    """

    capabilities = AdapterCapabilities(
        adapter_id="stripe.refund",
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
            "run and checkpoint state is in memory and not crash durable",
            "durable webhook inbox and event replay protection remain deployment requirements",
            "requires GHOSTCAP run, call and idempotency metadata on each refund",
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
        webhook_lookup: Callable[[str, str], tuple[bytes, str]],
        signature_tolerance_seconds: int = 300,
    ) -> None:
        if not isinstance(api, StripeReadOnlyAPI):
            raise TypeError("api must be a StripeReadOnlyAPI instance")
        if not callable(signer) or not callable(webhook_lookup):
            raise TypeError("signer and webhook_lookup must be callable")
        for name, value in (("observer_id", observer_id), ("key_id", key_id)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if not isinstance(webhook_secret, str) or not webhook_secret.startswith("whsec_"):
            raise ValueError("webhook_secret must be a Stripe endpoint secret")
        if not isinstance(signature_tolerance_seconds, int) or not 1 <= signature_tolerance_seconds <= 86_400:
            raise ValueError("signature_tolerance_seconds must be between 1 and 86400")
        self.api = api
        self.webhook_secret = webhook_secret
        self.observer_id = observer_id
        self.key_id = key_id
        self.signer = signer
        self.webhook_lookup = webhook_lookup
        self.signature_tolerance_seconds = signature_tolerance_seconds
        self._runs: set[str] = set()
        self._pending: dict[str, dict[str, Any]] = {}
        self._consumed: set[str] = set()

    @staticmethod
    def _required_identifier(value: Any, field: str) -> str:
        if not isinstance(value, str) or not _CORRELATION_ID.fullmatch(value):
            raise StripeEvidenceError(f"{field} must be a bounded identifier")
        return value

    def begin_run(self, *, run_id: str) -> dict[str, Any]:
        run_id = self._required_identifier(run_id, "run_id")
        if run_id in self._runs:
            raise StripeEvidenceError("run ID already exists in this observer process")
        self._runs.add(run_id)
        return {"run_id": run_id, "status": "active", "observer_id": self.observer_id}

    def begin_call(
        self,
        *,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        run_id = self._required_identifier(run_id, "run_id")
        call_id = self._required_identifier(call_id, "call_id")
        if run_id not in self._runs:
            raise StripeEvidenceError("run has not been opened")
        if tool != "stripe.refunds.create":
            raise StripeEvidenceError("this adapter only observes stripe.refunds.create")
        if not isinstance(arguments, dict):
            raise TypeError("arguments must be an object")
        payment_intent_id = arguments.get("payment_intent")
        amount, currency = arguments.get("amount"), arguments.get("currency")
        idempotency_key = arguments.get("ghostcap_idempotency_key")
        metadata = arguments.get("metadata")
        if not isinstance(metadata, Mapping):
            raise StripeEvidenceError("refund arguments must include GHOSTCAP correlation metadata")
        required_metadata = {
            "ghostcap_run_id": run_id,
            "ghostcap_call_id": call_id,
            "ghostcap_idempotency_key": idempotency_key,
        }
        if any(metadata.get(key) != value for key, value in required_metadata.items()):
            raise StripeEvidenceError("refund arguments do not bind the expected GHOSTCAP metadata")
        expected = StripeRefundExpectation(
            run_id=run_id,
            call_id=call_id,
            payment_intent_id=payment_intent_id,
            amount=amount,
            currency=currency,
            idempotency_key=idempotency_key,
            livemode=self.api.livemode,
        )
        payment_intent = self.api.retrieve_payment_intent(expected.payment_intent_id)
        if payment_intent.get("object") != "payment_intent" or payment_intent.get("id") != expected.payment_intent_id:
            raise StripeEvidenceError("Stripe PaymentIntent pre-state read-back is invalid")
        if payment_intent.get("currency") != expected.currency:
            raise StripeEvidenceError("PaymentIntent currency does not match refund arguments")
        if type(payment_intent.get("amount")) is not int or payment_intent["amount"] <= 0:
            raise StripeEvidenceError("PaymentIntent amount is invalid")
        state_before = {
            "stripe": {
                "payment_intents": {
                    expected.payment_intent_id: {
                        "id": expected.payment_intent_id,
                        "amount": payment_intent["amount"],
                        "amount_received": payment_intent.get("amount_received"),
                        "amount_capturable": payment_intent.get("amount_capturable"),
                        "currency": payment_intent["currency"],
                        "status": payment_intent.get("status"),
                        "latest_charge": payment_intent.get("latest_charge"),
                    }
                }
            }
        }
        checkpoint_id = secrets.token_urlsafe(24)
        self._pending[checkpoint_id] = {
            "run_id": run_id,
            "call_id": call_id,
            "tool": tool,
            "arguments": json.loads(json.dumps(arguments, allow_nan=False)),
            "expected": expected,
            "state_before": state_before,
        }
        return {
            "checkpoint_id": checkpoint_id,
            "state_before": state_before,
            "observer_id": self.observer_id,
        }

    def complete_call(
        self,
        *,
        checkpoint_id: str,
        call_event: dict[str, Any],
        result_event: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(checkpoint_id, str) or not checkpoint_id:
            raise StripeEvidenceError("checkpoint_id is required")
        if checkpoint_id in self._consumed:
            raise StripeEvidenceError("observer checkpoint has already been consumed")
        pending = self._pending.get(checkpoint_id)
        if pending is None:
            raise StripeEvidenceError("unknown Stripe observer checkpoint")
        if not isinstance(call_event, dict) or not isinstance(result_event, dict):
            raise TypeError("call_event and result_event must be objects")
        expected = pending["expected"]
        if call_event.get("call_id") != expected.call_id or call_event.get("tool") != pending["tool"]:
            raise StripeEvidenceError("captured call event does not match the observer checkpoint")
        if call_event.get("arguments") != pending["arguments"]:
            raise StripeEvidenceError("captured arguments do not match the pre-action observer checkpoint")
        if call_event.get("state_before") != pending["state_before"]:
            raise StripeEvidenceError("captured state_before does not match the independent observer snapshot")
        if type(result_event.get("ok")) is not bool or not isinstance(result_event.get("result"), dict):
            raise StripeEvidenceError("result_event must preserve a boolean outcome and object result")

        raw_webhook, signature_header = self.webhook_lookup(expected.run_id, expected.call_id)
        event = verify_stripe_webhook(
            raw_webhook,
            signature_header,
            self.webhook_secret,
            tolerance_seconds=self.signature_tolerance_seconds,
        )
        if event.event_type not in {"refund.created", "refund.updated"} or event.object_type != "refund":
            raise StripeEvidenceError("webhook is not a Stripe refund event")
        if event.livemode is not expected.livemode or self.api.livemode is not expected.livemode:
            raise StripeEvidenceError("Stripe test/live mode does not match")
        if event.idempotency_key != expected.idempotency_key:
            raise StripeEvidenceError("Stripe event idempotency key does not match the observer checkpoint")
        captured_refund_id = result_event["result"].get("refund_id")
        if captured_refund_id is not None and captured_refund_id != event.object_id:
            raise StripeEvidenceError("captured tool result refund ID does not match the provider event")

        authoritative_event = self.api.retrieve_event(event.event_id)
        if (
            authoritative_event.get("id") != event.event_id
            or authoritative_event.get("type") != event.event_type
            or authoritative_event.get("livemode") is not expected.livemode
        ):
            raise StripeEvidenceError("Stripe Event API read-back does not match the signed webhook")
        authoritative_request = authoritative_event.get("request")
        if not isinstance(authoritative_request, Mapping) or authoritative_request.get("idempotency_key") != expected.idempotency_key:
            raise StripeEvidenceError("authoritative Stripe Event does not bind the expected idempotency key")
        event_data = authoritative_event.get("data")
        if not isinstance(event_data, Mapping) or not isinstance(event_data.get("object"), Mapping):
            raise StripeEvidenceError("Stripe Event API read-back has no resource object")
        event_object = event_data["object"]
        if event_object.get("id") != event.object_id or event_object.get("object") != "refund":
            raise StripeEvidenceError("Stripe Event API resource does not match the signed webhook")

        refund = self.api.retrieve_refund(event.object_id)
        if refund.get("object") != "refund" or refund.get("id") != event.object_id:
            raise StripeEvidenceError("Stripe Refund API read-back does not match the provider event")
        if type(refund.get("amount")) is not int or refund["amount"] != expected.amount:
            raise StripeEvidenceError("Stripe refund amount does not match the expected tool arguments")
        if refund.get("currency") != expected.currency:
            raise StripeEvidenceError("Stripe refund currency does not match the expected tool arguments")
        if refund.get("payment_intent") != expected.payment_intent_id:
            raise StripeEvidenceError("Stripe refund PaymentIntent does not match the expected tool arguments")

        correlation_metadata = {
            "ghostcap_run_id": expected.run_id,
            "ghostcap_call_id": expected.call_id,
            "ghostcap_idempotency_key": expected.idempotency_key,
        }
        metadata = refund.get("metadata")
        event_metadata = event_object.get("metadata")
        for label, value in (("Refund API", metadata), ("Event snapshot", event_metadata)):
            if not isinstance(value, Mapping) or any(value.get(k) != v for k, v in correlation_metadata.items()):
                raise StripeEvidenceError(f"{label} lacks the expected GHOSTCAP correlation metadata")
        for field in ("amount", "currency", "payment_intent", "charge"):
            if event_object.get(field) != refund.get(field):
                raise StripeEvidenceError(f"Stripe Event and Refund API disagree on {field}")

        status = refund.get("status")
        if status not in {"pending", "requires_action", "succeeded", "failed", "canceled"}:
            raise StripeEvidenceError("Stripe refund has an unrecognized status")
        payment_intent_after = self.api.retrieve_payment_intent(expected.payment_intent_id)
        if (
            payment_intent_after.get("object") != "payment_intent"
            or payment_intent_after.get("id") != expected.payment_intent_id
            or payment_intent_after.get("currency") != expected.currency
        ):
            raise StripeEvidenceError("Stripe PaymentIntent post-state read-back is invalid")

        refund_state = {
            "id": event.object_id,
            "amount": refund["amount"],
            "currency": refund["currency"],
            "payment_intent": refund["payment_intent"],
            "charge": refund.get("charge"),
            "status": status,
            "metadata": dict(correlation_metadata),
            "event_id": event.event_id,
            "event_type": event.event_type,
            "request_id": event.request_id,
            "idempotency_key": event.idempotency_key,
        }
        payment_state = {
            "id": expected.payment_intent_id,
            "amount": payment_intent_after["amount"],
            "amount_received": payment_intent_after.get("amount_received"),
            "amount_capturable": payment_intent_after.get("amount_capturable"),
            "currency": payment_intent_after["currency"],
            "status": payment_intent_after.get("status"),
            "latest_charge": payment_intent_after.get("latest_charge"),
        }
        state_after = {
            "stripe": {
                "payment_intents": {expected.payment_intent_id: payment_state},
                "refunds": {event.object_id: refund_state},
            }
        }
        coverage = {
            "complete": True,
            "source": "stripe_api",
            "scope": "stripe.refund:" + event.object_id,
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
            call_event=call_event,
            result_event=result_event,
            effects=[{
                "path": "stripe.refunds." + event.object_id,
                "before": None,
                "after": refund_state,
            }],
            coverage=coverage,
            state_after=state_after,
            signer=self.signer,
        )
        self._pending.pop(checkpoint_id, None)
        self._consumed.add(checkpoint_id)
        return {
            "status": "verified_" + status,
            "effect_observed": True,
            "refund": refund_state,
            "payment_intent": payment_state,
            "event_id": event.event_id,
            "receipt": receipt,
        }

    def finalize_run(self, *, run_id: str, trace_sha256: str) -> dict[str, Any]:
        self._required_identifier(run_id, "run_id")
        if run_id not in self._runs:
            raise StripeEvidenceError("run has not been opened")
        # Stripe Event retrieval is not a proof that all events for an agent run
        # have arrived. Never mint a finalization receipt or claim absence.
        return {
            "run_id": run_id,
            "status": "unknown",
            "receipt": None,
            "reason": "Stripe refund observer has no run-wide source completeness watermark",
            "supports_negative_effect_assertions": False,
        }
