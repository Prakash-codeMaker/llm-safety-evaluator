"""Authenticated, privacy-minimised ingestion from the Cloudflare D1 inbox."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from poller import Observation, _upsert_observation

EVENT_ID_RE = re.compile(r"^[\\x21-\\x7e]{1,128}$")
HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
STATUS_RE = re.compile(r"^[A-Za-z0-9_]{1,32}$")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _optional_text(value: Any, *, limit: int = 200) -> str | None:
    if value is None:
        return None
    if type(value) is not str or len(value) > limit:
        raise ValueError("edge_observation_text_invalid")
    return value


def _edge_observation(value: Any) -> Observation | None:
    if value is None:
        return None
    if type(value) is not dict:
        raise ValueError("edge_observation_invalid")

    entity_type = value.get("entity_type")
    entity_id = value.get("entity_id")
    payment_id = value.get("payment_id")
    status = value.get("status")
    amount = value.get("amount_paise")
    currency = value.get("currency")
    created_at = value.get("created_at_epoch")
    refunded = value.get("amount_refunded_paise")
    refund_status = value.get("refund_status")
    receipt = _optional_text(value.get("receipt"))

    if entity_type not in ("payment", "refund"):
        raise ValueError("edge_observation_type_invalid")
    if type(entity_id) is not str or len(entity_id) > 200:
        raise ValueError("edge_observation_id_invalid")
    if type(payment_id) is not str or len(payment_id) > 200 or not payment_id.startswith("pay_"):
        raise ValueError("edge_observation_payment_id_invalid")
    if type(status) is not str or not STATUS_RE.fullmatch(status):
        raise ValueError("edge_observation_status_invalid")
    if type(amount) is not int or amount < (1 if entity_type == "refund" else 0) or amount > 9_000_000_000_000_000:
        raise ValueError("edge_observation_amount_invalid")
    if type(currency) is not str or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("edge_observation_currency_invalid")
    if created_at is not None and (type(created_at) is not int or created_at < 0 or created_at > 9_000_000_000):
        raise ValueError("edge_observation_created_at_invalid")
    if refunded is not None and (type(refunded) is not int or refunded < 0 or refunded > 9_000_000_000_000_000):
        raise ValueError("edge_observation_refunded_invalid")
    if refund_status is not None and (type(refund_status) is not str or not STATUS_RE.fullmatch(refund_status)):
        raise ValueError("edge_observation_refund_status_invalid")

    if entity_type == "payment":
        if not entity_id.startswith("pay_") or entity_id != payment_id:
            raise ValueError("edge_observation_payment_binding_invalid")
    else:
        if not entity_id.startswith("rfnd_") or refunded is not None or refund_status is not None:
            raise ValueError("edge_observation_refund_binding_invalid")

    safe = {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "payment_id": payment_id,
        "receipt": receipt,
        "status": status,
        "amount_paise": amount,
        "currency": currency,
        "created_at_epoch": created_at,
        "amount_refunded_paise": refunded,
        "refund_status": refund_status,
    }
    digest = hashlib.sha256(
        json.dumps(safe, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return Observation(**safe, payload_sha256=digest)


def install_edge_ingest_extension(app, db_connect, logger) -> None:
    @app.post("/internal/ingest-edge-event")
    async def ingest_edge_event(request: Request) -> JSONResponse:
        secret = os.environ.get("GHOSTCAP_EDGE_SYNC_SECRET", "")
        if not secret:
            return JSONResponse({"error": "edge_sync_not_configured"}, status_code=503)

        supplied = request.headers.get("authorization", "")
        expected = "Bearer " + secret
        if not hmac.compare_digest(supplied, expected):
            return JSONResponse({"error": "unauthorized"}, status_code=401)

        if not request.headers.get("content-type", "").lower().startswith("application/json"):
            return JSONResponse({"error": "content_type_invalid"}, status_code=415)

        body = await request.body()
        if len(body) > 16_384:
            return JSONResponse({"error": "body_too_large"}, status_code=413)
        try:
            payload = json.loads(body, object_pairs_hook=_reject_duplicate_keys)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return JSONResponse({"error": "invalid_json"}, status_code=400)
        if type(payload) is not dict:
            return JSONResponse({"error": "invalid_payload"}, status_code=400)

        event_id = payload.get("event_id")
        event_type = payload.get("event_type")
        payload_digest = payload.get("payload_sha256")
        outcome = payload.get("outcome")
        reason_code = payload.get("reason_code")
        if type(event_id) is not str or not EVENT_ID_RE.fullmatch(event_id):
            return JSONResponse({"error": "invalid_event_id"}, status_code=400)
        if type(event_type) is not str or not event_type or len(event_type) > 128:
            return JSONResponse({"error": "invalid_event_type"}, status_code=400)
        if type(payload_digest) is not str or not HEX_SHA256_RE.fullmatch(payload_digest):
            return JSONResponse({"error": "invalid_payload_digest"}, status_code=400)
        if outcome not in ("OBSERVED", "IGNORED"):
            return JSONResponse({"error": "invalid_outcome"}, status_code=400)
        allowed_reasons = {
            "payment_snapshot_observed",
            "refund_snapshot_only_not_refund_finalization",
            "unsupported_event_type",
        }
        if type(reason_code) is not str or reason_code not in allowed_reasons:
            return JSONResponse({"error": "invalid_reason_code"}, status_code=400)

        try:
            observation = _edge_observation(payload.get("observation"))
        except (TypeError, ValueError) as exc:
            reason = str(exc)
            if reason not in {
                "edge_observation_invalid",
                "edge_observation_type_invalid",
                "edge_observation_id_invalid",
                "edge_observation_payment_id_invalid",
                "edge_observation_status_invalid",
                "edge_observation_amount_invalid",
                "edge_observation_currency_invalid",
                "edge_observation_created_at_invalid",
                "edge_observation_refunded_invalid",
                "edge_observation_refund_status_invalid",
                "edge_observation_payment_binding_invalid",
                "edge_observation_refund_binding_invalid",
                "edge_observation_text_invalid",
            }:
                reason = "edge_observation_invalid"
            return JSONResponse({"error": reason}, status_code=400)

        if (outcome == "OBSERVED") != (observation is not None):
            return JSONResponse({"error": "outcome_observation_mismatch"}, status_code=400)
        if outcome == "OBSERVED" and reason_code == "unsupported_event_type":
            return JSONResponse({"error": "outcome_reason_mismatch"}, status_code=400)
        if outcome == "IGNORED" and reason_code != "unsupported_event_type":
            return JSONResponse({"error": "outcome_reason_mismatch"}, status_code=400)

        refund_id = observation.entity_id if observation and observation.entity_type == "refund" else None
        payment_id = observation.payment_id if observation else None
        receipt = observation.receipt if observation else None
        amount_paise = observation.amount_paise if observation else None
        currency = observation.currency if observation else None

        try:
            with db_connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO ghostcap_razorpay_staging_events (
                            event_id, event_type, refund_id, payment_id, receipt,
                            amount_paise, currency, payload_sha256, outcome, reason_code
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (event_id) DO NOTHING
                        RETURNING event_id
                        """,
                        (
                            event_id, event_type, refund_id, payment_id, receipt,
                            amount_paise, currency, payload_digest, outcome, reason_code,
                        ),
                    )
                    inserted = cur.fetchone()
                    if inserted:
                        if observation is not None:
                            _upsert_observation(cur, observation, source="webhook_edge")
                        return JSONResponse(
                            {
                                "status": "recorded",
                                "event_id": event_id,
                                "outcome": outcome,
                                "financial_mutations_enabled": False,
                            },
                            status_code=200,
                        )

                    cur.execute(
                        "SELECT payload_sha256 FROM ghostcap_razorpay_staging_events WHERE event_id = %s",
                        (event_id,),
                    )
                    existing = cur.fetchone()
                    if existing and hmac.compare_digest(existing[0].strip(), payload_digest):
                        return JSONResponse({"status": "duplicate", "event_id": event_id}, status_code=200)
                    return JSONResponse({"error": "event_id_payload_conflict"}, status_code=409)
        except Exception as exc:
            logger.warning("edge_event_persist_failed error_type=%s", type(exc).__name__)
            return JSONResponse({"error": "edge_inbox_unavailable"}, status_code=503)
