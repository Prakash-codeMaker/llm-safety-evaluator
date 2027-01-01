# GHOSTCAP Razorpay — Neon-backed staging receiver

This directory contains an isolated, public webhook **intake** service intended for a free Render web-service deployment with a Neon PostgreSQL database.

## Safety boundary

- Verifies Razorpay's HMAC-SHA256 signature against the exact raw request body before parsing JSON.
- Rejects duplicate JSON object keys.
- Requires the Razorpay event ID header and stores a SHA-256 digest for deterministic duplicate handling.
- Persists only event metadata and a payload digest; it does not retain raw webhook bodies.
- Refund events are **quarantined** with `authoritative_order_binding_required`. This receiver is not connected to GHOSTCAP's authoritative order/outbox database.
- Does not initiate refunds, mutate payment/order balances, or claim a refund is final.
- No live credentials are required. Configure only a Razorpay **Test Mode webhook secret**.

## Deploy on Render (free plan)

Create a new Render Web Service from this repository:

- Runtime: Python
- Branch: `feat/ghostcap-razorpay-neon-render-free`
- Root Directory: `deploy/razorpay-neon-stage`
- Build Command: `pip install -r requirements.txt`
- Start Command: `uvicorn app:app --host 0.0.0.0 --port $PORT`
- Plan: Free
- Region: Singapore (or nearest available)
- Health Check Path: `/healthz`

Set these environment variables in the Render service:

- `DATABASE_URL`: Neon connection string for the `ghostcap_webhooks` database and `ghostcap_app` role. Use the pooled connection string and retain its SSL query parameters.
- `RAZORPAY_WEBHOOK_SECRET`: create a webhook in Razorpay **Test Mode** and paste its webhook secret here. Do not commit or send the secret in chat.

After the first successful deploy, verify:

- `GET /` returns service identity and confirms financial mutations are disabled.
- `GET /healthz` returns database reachable.
- Set the Razorpay Test Mode webhook URL to `https://<your-render-host>/webhooks/razorpay`.
- Subscribe to `refund.processed` and `refund.failed`.

## Responses

- `200 recorded`: signature valid and event persisted.
- `200 duplicate`: same event ID and same body digest previously received.
- `409 event_id_payload_conflict`: same event ID arrived with a different body digest.
- `401 invalid_signature`: signature verification failed.
- `400`: invalid event ID, duplicate JSON key, or malformed supported refund event.
- `503`: secret/database not configured or inbox unavailable.

Render's free service may sleep while idle. The webhook sender may need to retry during cold starts; Neon provides the durable event store independently of the web service filesystem.

**Not production refund processing.** Production use requires a separately reviewed, atomic connection to the authoritative GHOSTCAP order and outbox state machine, including tenant/order/payment/amount/currency/receipt binding and finalization-race handling.
