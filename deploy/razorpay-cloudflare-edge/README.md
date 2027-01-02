# GHOSTCAP Razorpay Cloudflare Edge Inbox (staging)

This is a separate edge-ingress candidate for the existing read-only Razorpay observer. It is intentionally not wired to production or to any payment/refund action.

## Why this exists

The current Render Free receiver and public relay can sleep after inactivity. A sleeping receiver is not suitable as the only endpoint for a provider webhook that expects a prompt acknowledgement. This Worker commits each verified webhook into Cloudflare D1 before it returns HTTP 200. A cron retry loop then forwards a *minimised* observation to the existing Neon-backed receiver. If the receiver or Neon is unavailable, the D1 row remains pending and is retried.

The Worker does not store the raw webhook body, customer names, emails, phone numbers, card/bank details, VPA, notes, or other raw entity fields. The retained observation is restricted to IDs, status, amount in paise, currency, receipt, and timestamps already needed by the observer.

## Flow

1. Receive `POST /webhooks/razorpay` at Cloudflare.
2. Verify Razorpay HMAC-SHA256 against the exact raw bytes.
3. Validate the Razorpay event ID and supported event shape.
4. Write a minimal event row to D1 using the provider event ID as the idempotency key.
5. Return 200 only after the D1 write succeeds. Return 503 on durable-write failure so Razorpay can retry.
6. Best-effort sync after commit, then retry pending rows every minute until the Render/Neon observer confirms persistence.
7. The private receiver endpoint requires a separate bearer secret and also deduplicates by event ID.

Event-ID payload conflicts are retained in a separate D1 conflict table and acknowledged only after durable recording. They are not forwarded to Neon automatically.

## Free-tier planning limits

Current official Cloudflare plan pages state Workers Free includes 100,000 requests/day and 10 ms CPU per HTTP request; D1 Free includes 5 million rows read/day, 100,000 rows written/day, and 5 GB total storage. These are account-level/day limits and are enforced; exhausting D1 read/write quotas causes queries to fail until reset. Keep request volume and retries monitored. Sources: Cloudflare Workers pricing and limits, D1 pricing and limit enforcement:
- https://www.cloudflare.com/plans/developer-platform-pricing/
- https://developers.cloudflare.com/workers/platform/limits/
- https://developers.cloudflare.com/d1/platform/pricing/
- https://developers.cloudflare.com/changelog/post/2026-09-01-d1-free-tier-limit-enforcement/

## Provisioning and deploy

Requires a Cloudflare account with Workers/D1 enabled and Wrangler installed.

```bash
cd deploy/razorpay-cloudflare-edge
npx wrangler login
npx wrangler d1 create ghostcap-razorpay-edge
```

Copy the returned database ID into `wrangler.toml` and replace the placeholder. Then:

```bash
npx wrangler d1 migrations apply ghostcap-razorpay-edge --remote
npx wrangler secret put RAZORPAY_WEBHOOK_SECRET
npx wrangler secret put GHOSTCAP_EDGE_SYNC_SECRET
npx wrangler deploy
```

The `RAZORPAY_WEBHOOK_SECRET` value must match the secret configured in Razorpay's webhook settings and the existing Render receiver. The `GHOSTCAP_EDGE_SYNC_SECRET` value must match the `GHOSTCAP_EDGE_SYNC_SECRET` environment variable on the Render receiver. Do not paste either value into Git, an issue, a PR, or a normal chat message.

Before pointing Razorpay to the Worker, set the Render receiver's `GHOSTCAP_EDGE_SYNC_SECRET` using the same generated value and deploy it. Then set the Razorpay webhook URL to the deployed Worker URL plus `/webhooks/razorpay`, select only the required event types, and use the matching webhook secret. Do not remove the current endpoint until at least one verified delivery has been stored in D1 and Neon.

## Safety and operational notes

- The only upstream destination is hard-coded to the existing GHOSTCAP receiver; request data cannot supply a target URL.
- This package does not contain credentials, payment captures, refund creation, order updates, or any financial mutation.
- D1 is the durable acknowledgement boundary. The Neon sync is asynchronous and retryable.
- The Cron Trigger is scheduled every minute. Cloudflare notes that trigger changes can take several minutes to propagate.
- A health check confirms D1 binding availability, not Razorpay Dashboard registration or a real webhook delivery.
- Do not use this as production financial infrastructure without independent load, retry, retention, alerting, and security review.
