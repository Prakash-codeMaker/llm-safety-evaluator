import asyncio
import hashlib
import html
import hmac
import json
import logging
import os
import re
import time
import uuid
from typing import Any

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.datastructures import UploadFile

from csv_import import CsvReportError, persist_csv_reports
from poller import (
    RazorpayReadOnlyClient,
    _upsert_observation,
    normalize_payment,
    normalize_refund,
    RazorpayResponseError,
    run_poll_once,
)
from oauth_extension import install_oauth_extension
from edge_ingest import install_edge_ingest_extension

logger = logging.getLogger("ghostcap.razorpay.stage")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
CSV_IMPORT_TOKEN = os.environ.get("RAZORPAY_CSV_IMPORT_TOKEN", "")
CSV_IMPORT_EXPIRES_EPOCH = int(os.environ.get("RAZORPAY_CSV_IMPORT_EXPIRES_EPOCH", "0"))
MAX_BODY_BYTES = 1_048_576
MAX_CSV_IMPORT_BODY_BYTES = 10_000_000
EVENT_ID_RE = re.compile(r"^[\x21-\x7e]{1,128}$")
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_\-]{1,200}$")

app = FastAPI(
    title="GHOSTCAP Razorpay Staging Receiver",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _db_connect():
    if not DATABASE_URL:
        raise RuntimeError("database_not_configured")
    return psycopg.connect(DATABASE_URL, connect_timeout=5)


def _ensure_schema() -> None:
    with _db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_staging_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    refund_id TEXT,
                    payment_id TEXT,
                    receipt TEXT,
                    amount_paise BIGINT,
                    currency TEXT,
                    payload_sha256 CHAR(64) NOT NULL,
                    outcome TEXT NOT NULL
                        CHECK (outcome IN ('QUARANTINED', 'IGNORED')),
                    reason_code TEXT NOT NULL,
                    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                """
                ALTER TABLE ghostcap_razorpay_staging_events
                DROP CONSTRAINT IF EXISTS ghostcap_razorpay_staging_events_outcome_check
                """
            )
            cur.execute(
                """
                ALTER TABLE ghostcap_razorpay_staging_events
                ADD CONSTRAINT ghostcap_razorpay_staging_events_outcome_check
                CHECK (outcome IN ('QUARANTINED', 'IGNORED', 'OBSERVED'))
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_staging_received_idx
                ON ghostcap_razorpay_staging_events (received_at DESC)
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_staging_refund_idx
                ON ghostcap_razorpay_staging_events (refund_id)
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_api_observations (
                    entity_type TEXT NOT NULL CHECK (entity_type IN ('payment', 'refund')),
                    entity_id TEXT NOT NULL,
                    payment_id TEXT NOT NULL,
                    receipt TEXT,
                    status TEXT NOT NULL,
                    amount_paise BIGINT NOT NULL CHECK (amount_paise >= 0),
                    currency CHAR(3) NOT NULL,
                    created_at_epoch BIGINT,
                    amount_refunded_paise BIGINT,
                    refund_status TEXT,
                    payload_sha256 CHAR(64) NOT NULL,
                    source TEXT NOT NULL DEFAULT 'api',
                    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (entity_type, entity_id)
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_api_pending_refunds_idx
                ON ghostcap_razorpay_api_observations (last_seen_at ASC, entity_id)
                WHERE entity_type = 'refund' AND status = 'pending'
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_api_payment_created_idx
                ON ghostcap_razorpay_api_observations (created_at_epoch DESC)
                WHERE entity_type = 'payment'
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_api_poll_state (
                    poll_name TEXT PRIMARY KEY,
                    last_success_at BIGINT,
                    last_payment_count INTEGER NOT NULL DEFAULT 0,
                    last_refund_count INTEGER NOT NULL DEFAULT 0,
                    last_pending_refresh_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                """
                ALTER TABLE ghostcap_razorpay_api_observations
                ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'api'
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_csv_import_state (
                    singleton_id SMALLINT PRIMARY KEY CHECK (singleton_id = 1),
                    token_sha256 CHAR(64) NOT NULL,
                    used_at TIMESTAMPTZ,
                    batch_id TEXT
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_csv_import_batches (
                    batch_id TEXT PRIMARY KEY,
                    payments_sha256 CHAR(64),
                    refunds_sha256 CHAR(64),
                    payment_rows INTEGER NOT NULL,
                    refund_rows INTEGER NOT NULL,
                    imported_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )


def _polling_configuration() -> tuple[str, str, str]:
    disabled = os.environ.get("RAZORPAY_API_POLLING_DISABLED", "false").lower() == "true"
    key_id = os.environ.get("RAZORPAY_API_KEY_ID", "")
    key_secret = os.environ.get("RAZORPAY_API_KEY_SECRET", "")
    mode = os.environ.get("RAZORPAY_API_KEY_MODE", "test").strip().lower()
    if disabled:
        return "disabled", "", ""
    if not key_id or not key_secret:
        return "blocked_missing_api_credentials", "", ""
    if mode not in ("test", "live"):
        return "blocked_invalid_api_key_mode", "", ""
    expected_prefix = "rzp_test_" if mode == "test" else "rzp_live_"
    if not key_id.startswith(expected_prefix):
        return f"blocked_requires_{mode}_mode_key", "", ""
    return "ready", key_id, key_secret


async def _run_read_only_api_poller(key_id: str, key_secret: str) -> None:
    mode = os.environ.get("RAZORPAY_API_KEY_MODE", "test").strip().lower()
    client = RazorpayReadOnlyClient(key_id=key_id, key_secret=key_secret, mode=mode)
    interval = int(os.environ.get("RAZORPAY_API_POLL_INTERVAL_SECONDS", "300"))
    lookback = int(os.environ.get("RAZORPAY_API_LOOKBACK_DAYS", "30"))
    max_pages = int(os.environ.get("RAZORPAY_API_MAX_PAGES", "100"))
    max_pending = int(os.environ.get("RAZORPAY_API_MAX_PENDING_REFRESH_PER_RUN", "100"))
    if not 30 <= interval <= 3600:
        raise ValueError("RAZORPAY_API_POLL_INTERVAL_SECONDS must be 30..3600")
    if not 1 <= lookback <= 90:
        raise ValueError("RAZORPAY_API_LOOKBACK_DAYS must be 1..90")
    backoff = interval
    while True:
        try:
            counts = await asyncio.to_thread(
                run_poll_once,
                db_connect=_db_connect,
                client=client,
                lookback_days=lookback,
                max_pages=max_pages,
                max_pending_refunds=max_pending,
            )
            app.state.razorpay_polling_status = "active"
            logger.info("read_only_api_poll_completed %s", counts)
            backoff = interval
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            app.state.razorpay_polling_status = "degraded"
            # Exception text and provider response bodies may contain secrets.
            logger.warning("read_only_api_poll_failed error_type=%s", type(exc).__name__)
            backoff = min(max(interval, backoff * 2), 1800)
        await asyncio.sleep(backoff)


def _ensure_csv_import_token_state() -> None:
    if not CSV_IMPORT_TOKEN:
        return
    if CSV_IMPORT_EXPIRES_EPOCH and int(time.time()) > CSV_IMPORT_EXPIRES_EPOCH:
        return
    token_digest = hashlib.sha256(CSV_IMPORT_TOKEN.encode("utf-8")).hexdigest()
    with _db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ghostcap_razorpay_csv_import_state
                    (singleton_id, token_sha256, used_at, batch_id)
                VALUES (1, %s, NULL, NULL)
                ON CONFLICT (singleton_id) DO UPDATE SET
                    token_sha256 = EXCLUDED.token_sha256,
                    used_at = NULL,
                    batch_id = NULL
                WHERE ghostcap_razorpay_csv_import_state.token_sha256
                    IS DISTINCT FROM EXCLUDED.token_sha256
                """,
                (token_digest,),
            )


@app.on_event("startup")
def startup() -> None:
    _ensure_schema()
    _ensure_csv_import_token_state()
    status, key_id, key_secret = _polling_configuration()
    app.state.razorpay_polling_status = status
    app.state.razorpay_polling_task = None
    if status == "ready":
        app.state.razorpay_polling_status = "starting"
        app.state.razorpay_polling_task = asyncio.create_task(
            _run_read_only_api_poller(key_id, key_secret)
        )


@app.on_event("shutdown")
async def shutdown() -> None:
    task = getattr(app.state, "razorpay_polling_task", None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "ghostcap-razorpay-neon-stage",
        "status": "ok",
        "mode": "signature-verified-inbox-and-read-only-api-observer",
        "razorpay_api_polling": getattr(app.state, "razorpay_polling_status", "starting"),
        "financial_mutations_enabled": False,
        "webhook_path": "/webhooks/razorpay",
        "razorpay_webhook_secret_set": bool(WEBHOOK_SECRET),
                "razorpay_webhook_dashboard_registration": "not_verifiable_from_server",
        "health_path": "/healthz",
        "csv_report_import_path": "/imports/razorpay",
        "csv_report_import_available": bool(CSV_IMPORT_TOKEN),
        "razorpay_oauth_available": bool(os.environ.get("RAZORPAY_OAUTH_CLIENT_ID")),
        "razorpay_oauth_connect_path": "/oauth/connect",
        "razorpay_oauth_polling": getattr(app.state, "razorpay_oauth_polling_status", "not_configured"),
    }


def _csv_import_html_response(
    title: str,
    message: str,
    *,
    status_code: int = 200,
    details: str = "",
) -> HTMLResponse:
    content = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<meta name="referrer" content="no-referrer">
<title>GHOSTCAP — {html.escape(title)}</title>
<style>
body{{font:16px system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 18px;line-height:1.5;color:#17202a}}
main{{border:1px solid #d8dee4;border-radius:14px;padding:24px}}
.result{{white-space:pre-wrap;border:1px solid #d8dee4;border-radius:10px;padding:14px;margin:18px 0}}
a{{color:#164e9b}}
</style>
</head>
<body><main>
<h1>{html.escape(title)}</h1>
<div class="result">{html.escape(message)}{html.escape(details)}</div>
<p><a href="/imports/razorpay">Return to secure report import</a></p>
<p><small>Imports are read-only. GHOSTCAP does not create refunds or change order balances.</small></p>
</main></body></html>"""
    response = HTMLResponse(content, status_code=status_code)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


CSV_IMPORT_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<meta name="referrer" content="no-referrer">
<title>GHOSTCAP — Razorpay report import</title>
<style>
body{font:16px system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 18px;line-height:1.5;color:#17202a}
main{border:1px solid #d8dee4;border-radius:14px;padding:24px}
label{display:block;font-weight:600;margin:18px 0 6px}
input,button{font:inherit;padding:10px;border:1px solid #b8c2cc;border-radius:8px;max-width:100%}
button{margin-top:20px;background:#17202a;color:white;cursor:pointer;padding:12px 18px}
small{color:#536171}
</style>
</head>
<body><main>
<h1>Razorpay report import</h1>
<p>This is a standard browser form. Select the Payments and/or Refunds CSV report downloaded from your Razorpay Dashboard, enter the one-time import code, and submit.</p>
<form method="post" action="/imports/razorpay-report" enctype="multipart/form-data" accept-charset="UTF-8">
<label for="token">One-time import code</label>
<input id="token" name="token" type="password" autocomplete="off" spellcheck="false" required maxlength="256" style="width:100%">
<label for="payments_csv">Payments report (.csv)</label>
<input id="payments_csv" name="payments_csv" type="file" accept=".csv,text/csv">
<label for="refunds_csv">Refunds report (.csv)</label>
<input id="refunds_csv" name="refunds_csv" type="file" accept=".csv,text/csv">
<p><small>Each report must be 5 MB or smaller. Customer email, phone, notes and payment instrument details are discarded. Raw CSV files are not stored.</small></p>
<button type="submit">Import reports securely</button>
</form>
</main></body></html>"""


@app.get("/imports/razorpay", response_class=HTMLResponse)
def razorpay_csv_import_page() -> HTMLResponse:
    response = HTMLResponse(CSV_IMPORT_HTML)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.post("/imports/razorpay-report")
async def razorpay_csv_import(request: Request):
    if not CSV_IMPORT_TOKEN:
        if request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return _csv_import_html_response(
                "Import unavailable",
                "Secure report import is not configured on the server.",
                status_code=503,
            )
        return JSONResponse({"error": "csv_import_not_configured"}, status_code=503)
    if CSV_IMPORT_EXPIRES_EPOCH and int(time.time()) > CSV_IMPORT_EXPIRES_EPOCH:
        if request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return _csv_import_html_response(
                "Import code expired",
                "The one-time import code has expired. A new code must be configured.",
                status_code=410,
            )
        return JSONResponse({"error": "csv_import_code_expired"}, status_code=410)

    content_type = request.headers.get("content-type", "").lower()
    html_mode = content_type.startswith("multipart/form-data")
    payments_csv = None
    refunds_csv = None

    if html_mode:
        try:
            content_length = request.headers.get("content-length", "")
            if content_length and (not content_length.isdigit() or int(content_length) > MAX_CSV_IMPORT_BODY_BYTES):
                return _csv_import_html_response(
                    "Upload too large",
                    "The combined upload exceeds the 10 MB limit.",
                    status_code=413,
                )
            form = await request.form(max_files=2, max_fields=3)
        except Exception as exc:
            detail = getattr(exc, "detail", type(exc).__name__)
            logger.warning(
                "razorpay_csv_multipart_parse_failed error_type=%s detail=%s",
                type(exc).__name__,
                str(detail)[:160],
            )
            return _csv_import_html_response(
                "Could not read upload",
                "The browser form could not be read. Reload the page and select the CSV files again.",
                status_code=400,
                details=f"\\nParser detail: {detail}",
            )

        try:
            token_values = form.getlist("token")
            supplied_token = token_values[0].strip() if len(token_values) == 1 and isinstance(token_values[0], str) else ""
            if not supplied_token or len(supplied_token) > 256:
                return _csv_import_html_response(
                    "Import code missing",
                    "Enter the one-time import code and submit again.",
                    status_code=401,
                )
            if not hmac.compare_digest(
                hashlib.sha256(supplied_token.encode("utf-8")).hexdigest(),
                hashlib.sha256(CSV_IMPORT_TOKEN.encode("utf-8")).hexdigest(),
            ):
                return _csv_import_html_response(
                    "Import code not accepted",
                    "The one-time import code was not accepted. Check it and submit again.",
                    status_code=401,
                )

            payment_values = form.getlist("payments_csv")
            refund_values = form.getlist("refunds_csv")
            if len(payment_values) > 1 or len(refund_values) > 1:
                return _csv_import_html_response(
                    "Invalid file selection",
                    "Choose no more than one Payments CSV and one Refunds CSV.",
                    status_code=400,
                )

            async def read_csv_upload(values: list[Any], label: str) -> str | None:
                if not values:
                    return None
                upload = values[0]
                # Some clients encode an unselected file input as an empty
                # text field rather than an empty UploadFile part.
                if isinstance(upload, str) and not upload.strip():
                    return None
                if not isinstance(upload, UploadFile):
                    raise CsvReportError(f"invalid_{label}_report")
                # Browsers submit empty file parts for unselected file inputs.
                if not upload.filename and upload.size in (None, 0):
                    return None
                if upload.size is not None and upload.size > 5_000_000:
                    raise CsvReportError("csv_report_empty_or_too_large")
                raw = await upload.read(5_000_001)
                if len(raw) > 5_000_000:
                    raise CsvReportError("csv_report_empty_or_too_large")
                try:
                    return raw.decode("utf-8-sig")
                except UnicodeDecodeError as exc:
                    raise CsvReportError(f"invalid_{label}_report_encoding") from exc

            payments_csv = await read_csv_upload(payment_values, "payments")
            refunds_csv = await read_csv_upload(refund_values, "refunds")
            total_size = sum(len(value.encode("utf-8")) for value in (payments_csv, refunds_csv) if value is not None)
            if total_size > MAX_CSV_IMPORT_BODY_BYTES:
                return _csv_import_html_response(
                    "Upload too large",
                    "The combined report files exceed the 10 MB limit.",
                    status_code=413,
                )
        except CsvReportError as exc:
            return _csv_import_html_response(
                "Report could not be read",
                "Please check that you selected the original Razorpay CSV export, not an empty template.",
                status_code=400,
                details=f"\nReason: {exc}",
            )
        finally:
            await form.close()
    elif content_type.startswith("application/json"):
        authorization = request.headers.get("authorization", "")
        supplied_token = authorization[7:] if authorization.startswith("Bearer ") else ""
        body_buffer = bytearray()
        async for chunk in request.stream():
            if len(body_buffer) + len(chunk) > MAX_CSV_IMPORT_BODY_BYTES:
                return JSONResponse({"error": "upload_too_large"}, status_code=413)
            body_buffer.extend(chunk)
        try:
            payload = json.loads(bytes(body_buffer).decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return JSONResponse({"error": "invalid_json"}, status_code=400)
        if type(payload) is not dict or set(payload) != {"payments_csv", "refunds_csv"}:
            return JSONResponse({"error": "invalid_import_payload"}, status_code=400)
        payments_csv = payload["payments_csv"]
        refunds_csv = payload["refunds_csv"]
        if payments_csv is not None and type(payments_csv) is not str:
            return JSONResponse({"error": "invalid_payments_report"}, status_code=400)
        if refunds_csv is not None and type(refunds_csv) is not str:
            return JSONResponse({"error": "invalid_refunds_report"}, status_code=400)
    else:
        return JSONResponse({"error": "unsupported_content_type"}, status_code=415)

    if not html_mode:
        authorization = request.headers.get("authorization", "")
        supplied_token = authorization[7:] if authorization.startswith("Bearer ") else ""
    if not supplied_token or not hmac.compare_digest(
        hashlib.sha256(supplied_token.encode("utf-8")).hexdigest(),
        hashlib.sha256(CSV_IMPORT_TOKEN.encode("utf-8")).hexdigest(),
    ):
        if html_mode:
            return _csv_import_html_response(
                "Import code not accepted",
                "The one-time import code was not accepted. Check it and submit again.",
                status_code=401,
            )
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    if payments_csv is None and refunds_csv is None:
        if html_mode:
            return _csv_import_html_response(
                "No report selected",
                "Choose the Payments CSV, the Refunds CSV, or both, then submit again.",
                status_code=400,
            )
        return JSONResponse({"error": "at_least_one_report_required"}, status_code=400)

    batch_id = uuid.uuid4().hex
    token_digest = hashlib.sha256(CSV_IMPORT_TOKEN.encode("utf-8")).hexdigest()
    try:
        with _db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT token_sha256, used_at
                      FROM ghostcap_razorpay_csv_import_state
                     WHERE singleton_id = 1
                     FOR UPDATE
                    """
                )
                state = cur.fetchone()
                if not state or not hmac.compare_digest(state[0].strip(), token_digest):
                    if html_mode:
                        return _csv_import_html_response(
                            "Import code is no longer valid",
                            "The configured code has changed. Request a fresh import code.",
                            status_code=401,
                        )
                    return JSONResponse({"error": "csv_import_code_invalid"}, status_code=401)
                if state[1] is not None:
                    if html_mode:
                        return _csv_import_html_response(
                            "Import code already used",
                            "This one-time code has already been used successfully. A new code is required for another import.",
                            status_code=409,
                        )
                    return JSONResponse({"error": "csv_import_code_already_used"}, status_code=409)

                summary = persist_csv_reports(
                    cur,
                    payments_csv=payments_csv,
                    refunds_csv=refunds_csv,
                    batch_id=batch_id,
                )
                cur.execute(
                    """
                    INSERT INTO ghostcap_razorpay_csv_import_batches (
                        batch_id, payments_sha256, refunds_sha256,
                        payment_rows, refund_rows
                    )
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        batch_id,
                        summary["payments_sha256"],
                        summary["refunds_sha256"],
                        summary["payments_imported"],
                        summary["refunds_imported"],
                    ),
                )
                cur.execute(
                    """
                    UPDATE ghostcap_razorpay_csv_import_state
                       SET used_at = now(), batch_id = %s
                     WHERE singleton_id = 1 AND used_at IS NULL
                    """,
                    (batch_id,),
                )
        logger.info(
            "razorpay_csv_import_completed batch_id=%s payments=%s refunds=%s",
            batch_id,
            summary["payments_imported"],
            summary["refunds_imported"],
        )
        if html_mode:
            return _csv_import_html_response(
                "Import completed successfully",
                f"Batch: {batch_id}\nPayments imported: {summary['payments_imported']}\nRefunds imported: {summary['refunds_imported']}\nThe one-time code has been consumed.",
            )
        return JSONResponse(
            {
                "status": "imported",
                "batch_id": batch_id,
                "payments_imported": summary["payments_imported"],
                "refunds_imported": summary["refunds_imported"],
                "financial_mutations_enabled": False,
            }
        )
    except CsvReportError as exc:
        if html_mode:
            return _csv_import_html_response(
                "Report validation failed",
                "No records were imported. Download the actual Razorpay report and retry.",
                status_code=400,
                details=f"\nReason: {exc}",
            )
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.warning("razorpay_csv_import_failed error_type=%s", type(exc).__name__)
        if html_mode:
            return _csv_import_html_response(
                "Import service unavailable",
                "The import could not be committed. No success was recorded. Please retry after checking service health.",
                status_code=503,
            )
        return JSONResponse({"error": "csv_import_unavailable"}, status_code=503)


@app.get("/healthz")
def healthz() -> JSONResponse:
    try:
        with _db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
                cur.execute(
                    "SELECT last_success_at FROM ghostcap_razorpay_api_poll_state WHERE poll_name = %s",
                    ("razorpay_read_only",),
                )
                poll_state = cur.fetchone()
                cur.execute(
                    "SELECT count(*) FROM ghostcap_razorpay_staging_events"
                )
                webhook_count_row = cur.fetchone()
                webhook_event_count = int(webhook_count_row[0]) if webhook_count_row else 0
        return JSONResponse(
            {
                "status": "ok",
                "database": "reachable",
                "razorpay_api_polling": getattr(app.state, "razorpay_polling_status", "starting"),
                "last_api_poll_success_epoch": poll_state[0] if poll_state else None,
                "razorpay_oauth_polling": getattr(app.state, "razorpay_oauth_polling_status", "not_configured"),
                "razorpay_webhook_secret_set": bool(WEBHOOK_SECRET),
                "razorpay_webhook_dashboard_registration": "not_verifiable_from_server",
                "webhook_event_count": webhook_event_count,
                "financial_mutations_enabled": False,
            }
        )
    except Exception:
        return JSONResponse(
            {"status": "degraded", "database": "unavailable"},
            status_code=503,
        )


@app.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request) -> JSONResponse:
    if not WEBHOOK_SECRET:
        return JSONResponse(
            {"error": "webhook_secret_not_configured"},
            status_code=503,
        )

    # Verify exactly the raw bytes Razorpay signed. Do not parse or re-serialise
    # the JSON before HMAC validation.
    body_buffer = bytearray()
    async for chunk in request.stream():
        if len(body_buffer) + len(chunk) > MAX_BODY_BYTES:
            return JSONResponse({"error": "body_too_large"}, status_code=413)
        body_buffer.extend(chunk)
    body = bytes(body_buffer)

    signature = request.headers.get("x-razorpay-signature", "")
    expected = hmac.new(
        WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature):
        return JSONResponse({"error": "invalid_signature"}, status_code=401)

    event_id = request.headers.get("x-razorpay-event-id", "")
    if not EVENT_ID_RE.fullmatch(event_id):
        return JSONResponse({"error": "invalid_event_id"}, status_code=400)

    try:
        payload = json.loads(body, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if type(payload) is not dict:
        return JSONResponse({"error": "invalid_payload"}, status_code=400)

    event_type = payload.get("event")
    if type(event_type) is not str or not event_type or len(event_type) > 128:
        return JSONResponse({"error": "invalid_event_type"}, status_code=400)

    entity = None
    observation = None
    refund_id = None
    payment_id = None
    receipt = None
    amount_paise = None
    currency = None

    try:
        if event_type in ("payment.authorized", "payment.captured", "payment.failed", "order.paid"):
            entity = payload["payload"]["payment"]["entity"]
            if type(entity) is not dict:
                raise ValueError("invalid_payment_entity")
            observation = normalize_payment(entity)
            payment_id = observation.payment_id
            receipt = observation.receipt
            amount_paise = observation.amount_paise
            currency = observation.currency
            outcome = "OBSERVED"
            reason_code = "payment_snapshot_observed"
        elif event_type in ("refund.created", "refund.processed", "refund.failed", "refund.speed_changed"):
            entity = payload["payload"]["refund"]["entity"]
            if type(entity) is not dict:
                raise ValueError("invalid_refund_entity")
            observation = normalize_refund(entity)
            refund_id = observation.entity_id
            payment_id = observation.payment_id
            receipt = observation.receipt
            amount_paise = observation.amount_paise
            currency = observation.currency
            outcome = "OBSERVED"
            reason_code = "refund_snapshot_only_not_refund_finalization"
        else:
            outcome = "IGNORED"
            reason_code = "unsupported_event_type"
    except (KeyError, TypeError, ValueError, RazorpayResponseError) as exc:
        # Never return provider payload fragments or customer data.
        reason = str(exc)
        if reason not in {
            "invalid_payment_entity",
            "invalid_refund_entity",
            "razorpay_payment_id_invalid",
            "razorpay_payment_status_invalid",
            "razorpay_observation_integer_invalid",
            "razorpay_observation_currency_invalid",
            "razorpay_refund_id_invalid",
            "razorpay_refund_payment_id_invalid",
            "razorpay_refund_status_invalid",
            "razorpay_observation_text_invalid",
        }:
            reason = "invalid_webhook_entity"
        return JSONResponse({"error": reason}, status_code=400)

    payload_digest = hashlib.sha256(body).hexdigest()
    try:
        # Event idempotency and the minimised observation are committed in one
        # transaction. A retry cannot create a second observation.
        with _db_connect() as conn:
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
                        event_id,
                        event_type,
                        refund_id,
                        payment_id,
                        receipt,
                        amount_paise,
                        currency,
                        payload_digest,
                        outcome,
                        reason_code,
                    ),
                )
                inserted = cur.fetchone()
                if inserted:
                    if observation is not None:
                        _upsert_observation(cur, observation, source="webhook")
                    return JSONResponse(
                        {
                            "status": "recorded",
                            "event_id": event_id,
                            "outcome": outcome,
                            "reason_code": reason_code,
                            "observation_type": observation.entity_type if observation else None,
                            "financial_mutations_enabled": False,
                        },
                        status_code=200,
                    )

                cur.execute(
                    """
                    SELECT payload_sha256
                    FROM ghostcap_razorpay_staging_events
                    WHERE event_id = %s
                    """,
                    (event_id,),
                )
                existing = cur.fetchone()
                if existing and hmac.compare_digest(
                    existing[0].strip(), payload_digest
                ):
                    return JSONResponse(
                        {"status": "duplicate", "event_id": event_id},
                        status_code=200,
                    )
                return JSONResponse(
                    {"error": "event_id_payload_conflict", "event_id": event_id},
                    status_code=409,
                )
    except Exception as exc:
        # Provider retries non-2xx responses. Do not expose SQL, secrets, or data.
        logger.warning("razorpay_webhook_persist_failed error_type=%s", type(exc).__name__)
        return JSONResponse({"error": "inbox_unavailable"}, status_code=503)


# OAuth is opt-in and requests the Razorpay read_only scope only.
install_edge_ingest_extension(app, _db_connect, logger)
install_oauth_extension(app, _db_connect, logger)
