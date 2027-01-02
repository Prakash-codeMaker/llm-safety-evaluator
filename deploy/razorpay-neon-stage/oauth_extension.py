"""FastAPI extension for secure, read-only Razorpay Technology Partner OAuth."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import logging
import os
import secrets
import time
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from oauth import (
    RazorpayOAuthError,
    build_authorization_url,
    decrypt_oauth_token,
    encrypt_oauth_token,
    exchange_authorization_code,
    refresh_oauth_tokens,
)
from poller import RazorpayAuthenticationError, RazorpayOAuthReadOnlyClient, run_poll_once


def _settings() -> dict[str, str]:
    return {
        "client_id": os.environ.get("RAZORPAY_OAUTH_CLIENT_ID", "").strip(),
        "client_secret": os.environ.get("RAZORPAY_OAUTH_CLIENT_SECRET", "").strip(),
        "redirect_uri": os.environ.get("RAZORPAY_OAUTH_REDIRECT_URI", "").strip(),
        "encryption_key": os.environ.get("RAZORPAY_OAUTH_ENCRYPTION_KEY", "").strip(),
        "connect_token": os.environ.get("RAZORPAY_OAUTH_CONNECT_TOKEN", "").strip(),
        "mode": os.environ.get("RAZORPAY_OAUTH_MODE", "test").strip().lower(),
    }


def _oauth_configured(settings: dict[str, str]) -> bool:
    return all(settings.get(name) for name in (
        "client_id", "client_secret", "redirect_uri", "encryption_key", "connect_token"
    )) and settings.get("mode") in ("test", "live")


def _secure_response(response):
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    return response


def _page(title: str, message: str, *, status_code: int = 200) -> HTMLResponse:
    content = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<meta name="referrer" content="no-referrer">
<title>GHOSTCAP — {html.escape(title)}</title>
<style>
body{{font:16px system-ui,sans-serif;max-width:680px;margin:40px auto;padding:0 18px;line-height:1.5;color:#17202a}}
main{{border:1px solid #d8dee4;border-radius:14px;padding:24px}}
label{{display:block;font-weight:600;margin:18px 0 6px}}
input,button{{font:inherit;padding:10px;border:1px solid #b8c2cc;border-radius:8px;max-width:100%}}
button{{margin-top:20px;background:#17202a;color:white;cursor:pointer;padding:12px 18px}}
small{{color:#536171}}
</style></head><body><main>
<h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>
</main></body></html>"""
    return _secure_response(HTMLResponse(content, status_code=status_code))


def ensure_oauth_schema(db_connect: Callable[[], Any]) -> None:
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_oauth_states (
                    state_sha256 CHAR(64) PRIMARY KEY,
                    expires_at_epoch BIGINT NOT NULL,
                    consumed_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_oauth_states_expiry_idx
                ON ghostcap_razorpay_oauth_states (expires_at_epoch)
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_oauth_connection (
                    singleton_id SMALLINT PRIMARY KEY CHECK (singleton_id = 1),
                    razorpay_account_id TEXT NOT NULL,
                    access_token_ciphertext TEXT NOT NULL,
                    refresh_token_ciphertext TEXT NOT NULL,
                    access_token_expires_at_epoch BIGINT NOT NULL,
                    refresh_token_expires_at_epoch BIGINT NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )


async def _run_oauth_poller(
    db_connect: Callable[[], Any],
    set_status: Callable[[str], None],
    logger: logging.Logger,
) -> None:
    interval = int(os.environ.get("RAZORPAY_OAUTH_POLL_INTERVAL_SECONDS", "300"))
    lookback = int(os.environ.get("RAZORPAY_API_LOOKBACK_DAYS", "30"))
    max_pages = int(os.environ.get("RAZORPAY_API_MAX_PAGES", "100"))
    max_pending = int(os.environ.get("RAZORPAY_API_MAX_PENDING_REFRESH_PER_RUN", "100"))
    if not 30 <= interval <= 3600 or not 1 <= lookback <= 90:
        set_status("invalid_configuration")
        return
    backoff = interval
    while True:
        try:
            settings = _settings()
            if not _oauth_configured(settings):
                set_status("not_configured")
                await asyncio.sleep(interval)
                continue

            with db_connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT razorpay_account_id, access_token_ciphertext,
                               refresh_token_ciphertext, access_token_expires_at_epoch,
                               refresh_token_expires_at_epoch
                          FROM ghostcap_razorpay_oauth_connection
                         WHERE singleton_id = 1
                        """
                    )
                    row = cur.fetchone()

            if not row:
                set_status("awaiting_authorization")
                await asyncio.sleep(interval)
                continue

            account_id, access_cipher, refresh_cipher, access_expiry, refresh_expiry = row
            now = int(time.time())
            access_token = decrypt_oauth_token(access_cipher, settings["encryption_key"])
            if int(access_expiry) <= now + 600:
                if int(refresh_expiry) <= now:
                    set_status("reauthorization_required")
                    await asyncio.sleep(interval)
                    continue
                refresh_token = decrypt_oauth_token(refresh_cipher, settings["encryption_key"])
                refreshed = await asyncio.to_thread(
                    refresh_oauth_tokens,
                    client_id=settings["client_id"],
                    client_secret=settings["client_secret"],
                    refresh_token=refresh_token,
                    account_id=account_id,
                )
                access_token = refreshed["access_token"]
                new_access_expiry = now + refreshed["expires_in"]
                new_refresh_expiry = now + 180 * 86400
                access_cipher = encrypt_oauth_token(access_token, settings["encryption_key"])
                refresh_cipher = encrypt_oauth_token(refreshed["refresh_token"], settings["encryption_key"])
                with db_connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE ghostcap_razorpay_oauth_connection
                               SET access_token_ciphertext = %s,
                                   refresh_token_ciphertext = %s,
                                   access_token_expires_at_epoch = %s,
                                   refresh_token_expires_at_epoch = %s,
                                   updated_at = now()
                             WHERE singleton_id = 1 AND razorpay_account_id = %s
                            """,
                            (access_cipher, refresh_cipher, new_access_expiry,
                             new_refresh_expiry, account_id),
                        )

            client = RazorpayOAuthReadOnlyClient(access_token=access_token)
            counts = await asyncio.to_thread(
                run_poll_once,
                db_connect=db_connect,
                client=client,
                lookback_days=lookback,
                max_pages=max_pages,
                max_pending_refunds=max_pending,
                source="oauth",
            )
            set_status("active")
            logger.info(
                "read_only_oauth_poll_completed account_id_suffix=%s payments=%s refunds=%s",
                account_id[-6:], counts["payments_seen"], counts["refunds_seen"]
            )
            backoff = interval
        except asyncio.CancelledError:
            raise
        except RazorpayAuthenticationError:
            set_status("reauthorization_required")
            logger.warning("read_only_oauth_poll_authentication_rejected")
            backoff = min(max(interval, backoff * 2), 1800)
        except Exception as exc:
            set_status("degraded")
            logger.warning("read_only_oauth_poll_failed error_type=%s", type(exc).__name__)
            backoff = min(max(interval, backoff * 2), 1800)
        await asyncio.sleep(backoff)


def install_oauth_extension(
    app: FastAPI,
    db_connect: Callable[[], Any],
    logger: logging.Logger,
) -> None:
    router = APIRouter()

    @router.get("/oauth/connect", response_class=HTMLResponse)
    def oauth_connect_page() -> HTMLResponse:
        settings = _settings()
        if not _oauth_configured(settings):
            return _page(
                "Razorpay OAuth not configured",
                "GHOSTCAP is waiting for its approved Razorpay Technology Partner application credentials and secure server configuration.",
                status_code=503,
            )
        content = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow"><meta name="referrer" content="no-referrer">
<title>GHOSTCAP — Connect Razorpay</title></head><body>
<main><h1>Connect Razorpay securely</h1>
<p>GHOSTCAP requests read-only access to view payments and refunds. It cannot create payments or refunds.</p>
<form method="post" action="/oauth/start">
<label for="connect_token">One-time connection code</label>
<input id="connect_token" name="connect_token" type="password" autocomplete="off" required maxlength="256">
<button type="submit">Continue to Razorpay authorisation</button>
</form></main></body></html>"""
        return _secure_response(HTMLResponse(content))

    @router.post("/oauth/start")
    async def oauth_start(request: Request):
        settings = _settings()
        if not _oauth_configured(settings):
            return _page("OAuth unavailable", "The Razorpay OAuth connection is not configured on the server.", status_code=503)
        try:
            form = await request.form(max_files=0, max_fields=2)
            values = form.getlist("connect_token")
            supplied = values[0].strip() if len(values) == 1 and isinstance(values[0], str) else ""
            await form.close()
        except Exception:
            return _page("Request rejected", "The connection request could not be read.", status_code=400)
        if not supplied or len(supplied) > 256 or not hmac.compare_digest(
            hashlib.sha256(supplied.encode("utf-8")).digest(),
            hashlib.sha256(settings["connect_token"].encode("utf-8")).digest(),
        ):
            return _page("Connection code not accepted", "The one-time connection code was not accepted.", status_code=401)
        state = secrets.token_urlsafe(32)
        state_hash = hashlib.sha256(state.encode("ascii")).hexdigest()
        expiry = int(time.time()) + 600
        try:
            with db_connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO ghostcap_razorpay_oauth_states (state_sha256, expires_at_epoch)
                        VALUES (%s, %s)
                        """,
                        (state_hash, expiry),
                    )
            target = build_authorization_url(
                client_id=settings["client_id"],
                redirect_uri=settings["redirect_uri"],
                state=state,
            )
        except Exception as exc:
            logger.warning("razorpay_oauth_start_failed error_type=%s", type(exc).__name__)
            return _page("Could not start connection", "The secure authorisation request could not be created.", status_code=503)
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(
            "gc_razorpay_oauth_state",
            state,
            max_age=600,
            httponly=True,
            secure=True,
            samesite="lax",
            path="/oauth/callback",
        )
        return _secure_response(response)

    @router.get("/oauth/callback", response_class=HTMLResponse)
    def oauth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        settings = _settings()
        if not _oauth_configured(settings):
            return _page("OAuth unavailable", "The Razorpay OAuth connection is not configured.", status_code=503)
        cookie_state = request.cookies.get("gc_razorpay_oauth_state", "")
        response: HTMLResponse
        if error:
            response = _page("Razorpay authorisation declined", "No account connection was saved.", status_code=400)
        elif not code or not state or not cookie_state or not hmac.compare_digest(state, cookie_state):
            response = _page("Authorisation could not be verified", "The one-time state check failed. Restart the connection process.", status_code=400)
        else:
            state_hash = hashlib.sha256(state.encode("ascii", errors="ignore")).hexdigest()
            try:
                with db_connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT expires_at_epoch, consumed_at
                              FROM ghostcap_razorpay_oauth_states
                             WHERE state_sha256 = %s
                             FOR UPDATE
                            """,
                            (state_hash,),
                        )
                        row = cur.fetchone()
                        if not row or row[1] is not None or int(row[0]) < int(time.time()):
                            response = _page("Authorisation expired", "The one-time authorisation request has expired. Restart the connection process.", status_code=400)
                        else:
                            cur.execute(
                                """
                                UPDATE ghostcap_razorpay_oauth_states
                                   SET consumed_at = now()
                                 WHERE state_sha256 = %s AND consumed_at IS NULL
                                """,
                                (state_hash,),
                            )
                            response = None
                if response is None:
                    tokens = exchange_authorization_code(
                        client_id=settings["client_id"],
                        client_secret=settings["client_secret"],
                        redirect_uri=settings["redirect_uri"],
                        code=code,
                        mode=settings["mode"],
                    )
                    now = int(time.time())
                    access_cipher = encrypt_oauth_token(tokens["access_token"], settings["encryption_key"])
                    refresh_cipher = encrypt_oauth_token(tokens["refresh_token"], settings["encryption_key"])
                    with db_connect() as conn:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                INSERT INTO ghostcap_razorpay_oauth_connection (
                                    singleton_id, razorpay_account_id, access_token_ciphertext,
                                    refresh_token_ciphertext, access_token_expires_at_epoch,
                                    refresh_token_expires_at_epoch, updated_at
                                )
                                VALUES (1, %s, %s, %s, %s, %s, now())
                                ON CONFLICT (singleton_id) DO UPDATE SET
                                    razorpay_account_id = EXCLUDED.razorpay_account_id,
                                    access_token_ciphertext = EXCLUDED.access_token_ciphertext,
                                    refresh_token_ciphertext = EXCLUDED.refresh_token_ciphertext,
                                    access_token_expires_at_epoch = EXCLUDED.access_token_expires_at_epoch,
                                    refresh_token_expires_at_epoch = EXCLUDED.refresh_token_expires_at_epoch,
                                    updated_at = now()
                                """,
                                (
                                    tokens["razorpay_account_id"],
                                    access_cipher,
                                    refresh_cipher,
                                    now + tokens["expires_in"],
                                    now + 180 * 86400,
                                ),
                            )
                    response = _page("Razorpay connected", "Read-only account access was authorised. GHOSTCAP will now start importing payment and refund observations.")
                    logger.info("razorpay_oauth_connected account_id_suffix=%s", tokens["razorpay_account_id"][-6:])
            except RazorpayOAuthError as exc:
                logger.warning("razorpay_oauth_callback_rejected reason=%s", str(exc)[:80])
                response = _page("Razorpay connection failed", "The authorisation response could not be securely processed. Start a new connection attempt.", status_code=400)
            except Exception as exc:
                logger.warning("razorpay_oauth_callback_failed error_type=%s", type(exc).__name__)
                response = _page("Razorpay connection unavailable", "No successful connection was recorded. Check service health and start again.", status_code=503)
        response.delete_cookie("gc_razorpay_oauth_state", path="/oauth/callback")
        return _secure_response(response)

    @router.get("/oauth/status")
    def oauth_status():
        try:
            with db_connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT razorpay_account_id, access_token_expires_at_epoch,
                               refresh_token_expires_at_epoch, updated_at
                          FROM ghostcap_razorpay_oauth_connection
                         WHERE singleton_id = 1
                        """
                    )
                    row = cur.fetchone()
            return {
                "configured": _oauth_configured(_settings()),
                "connected": bool(row),
                "razorpay_account_id": row[0] if row else None,
                "access_token_expires_at_epoch": row[1] if row else None,
                "refresh_token_expires_at_epoch": row[2] if row else None,
                "updated_at": row[3].isoformat() if row and row[3] else None,
                "polling_status": getattr(app.state, "razorpay_oauth_polling_status", "not_started"),
                "scope": "read_only",
                "financial_mutations_enabled": False,
            }
        except Exception:
            return JSONResponse({"error": "oauth_status_unavailable"}, status_code=503)

    app.include_router(router)

    @app.on_event("startup")
    def start_oauth_poller() -> None:
        ensure_oauth_schema(db_connect)
        app.state.razorpay_oauth_polling_status = "not_configured"
        app.state.razorpay_oauth_polling_task = None
        settings = _settings()
        basic_ready = (
            os.environ.get("RAZORPAY_API_KEY_ID", "").startswith("rzp_test_")
            and bool(os.environ.get("RAZORPAY_API_KEY_SECRET", ""))
            and os.environ.get("RAZORPAY_API_POLLING_DISABLED", "false").lower() != "true"
        )
        if _oauth_configured(settings) and not basic_ready:
            app.state.razorpay_oauth_polling_status = "starting"
            app.state.razorpay_oauth_polling_task = asyncio.create_task(
                _run_oauth_poller(
                    db_connect,
                    lambda value: setattr(app.state, "razorpay_oauth_polling_status", value),
                    logger,
                )
            )

    @app.on_event("shutdown")
    async def stop_oauth_poller() -> None:
        task = getattr(app.state, "razorpay_oauth_polling_task", None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
