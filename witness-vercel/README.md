# GHOSTCAP Independent Evidence Witness

This is a separate Vercel Functions project used by the capture-to-verdict
runtime experiment. It is not part of the agent/gateway process.

## Trust boundary

- GitHub Actions obtains short-lived OIDC tokens with audience
  `ghostcap-witness`.
- The witness verifies the JWT against GitHub's published signing keys and
  allowlists one repository, one branch, one workflow, and push events.
- The witness owns the authoritative synthetic workflow state and executes
  the fixed local-test actions itself. The SDK gateway cannot submit its own
  claimed before/after state as the source of truth.
- Every event is stored as a private Vercel Blob object at a deterministic
  per-run sequence pathname with overwrite disabled.
- Each event is hash-chained and signed with an Ed25519 key held only in this
  Vercel project's encrypted environment variables.
- The client pins the public key in the repository and independently verifies
  the chain, each digest, and each signature before accepting the evidence.

The witness is controlled in the same Vercel team as the project owner, so this
is a separate hosting and execution boundary—not independent organizational
administration or external audit. Vercel Hobby Blob limits apply. The store is
private, and the included free allowance is 1 GB storage, 2,000 advanced
operations, 10,000 simple operations, and 10 GB transfer per month. The
experiment must remain within that allowance.

## Environment

- `WITNESS_SIGNING_PRIVATE_KEY_B64`: Ed25519 PKCS#8 PEM encoded as base64.
- A private Vercel Blob store is connected to the project and supplies the
  Blob OIDC/storage environment automatically.

## API

- `GET /api/witness`: service identity and signing public key.
- `GET /api/witness-key`: signing key material for key pinning.
- `GET /health`: liveness.
- `POST /api/witness`: requires a GitHub Actions OIDC token and supports
  `record_model_request`, `prepare_tool`, `execute_tool`,
  `get_tool_event`, and `evidence`.

The witness only executes synthetic calendar, email-like, workspace, and order
record changes. It cannot send email, book calendar events, alter real files, or
fulfil real orders.
