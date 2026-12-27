# GHOSTCAP standalone capture service

**Status:** alpha reference service. This document describes the repository's optional local capture/signing service; it is not a production SaaS deployment guide.

## What it does

The capture service is a separate process that records a run's task contract and runtime events, assigns server-side sequence numbers, derives model-result visibility from explicit model-input events, seals the evidence once, and signs the exact trace/contract pair with Ed25519.

The ledger uses SQLite, an append-only event table, a one-time consume state transition, and a shared bearer token for its HTTP API. The signature envelope includes the schema version, algorithm, key ID, run ID, SHA-256 hashes of the trace and contract, signing time, and detached signature.

Each run is also bounded to 64 MiB of captured event JSON (with existing per-event and event-count limits). Older SQLite ledgers are migrated in place, preserving events while backfilling the byte total.


## Install

From the repository root:

```bash
python -m pip install ".[capture-service]"
```

The extra installs the optional cryptography, FastAPI and Uvicorn dependencies. The regular scorer remains dependency-free.

## Configure and run locally

Create a private Ed25519 key and restrict its permissions:

```bash
mkdir -p var
python - <<'PY'
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

key = Ed25519PrivateKey.generate()
pem = key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
)
with open("var/ghostcap-ed25519.pem", "wb") as handle:
    handle.write(pem)
PY
```

On POSIX systems:

```bash
chmod 600 var/ghostcap-ed25519.pem
```

Set the service configuration in the process environment; do not commit these values:

```bash
export GHOSTCAP_CAPTURE_SIGNING_KEY_FILE="$PWD/var/ghostcap-ed25519.pem"
export GHOSTCAP_CAPTURE_KEY_ID="local-dev-key-1"
export GHOSTCAP_CAPTURE_BEARER_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m ghostcap_v06.capture_service --database var/ghostcap-capture.sqlite3
```

The HTTP layer rejects write-request bodies larger than 4 MiB plus a small JSON envelope allowance before FastAPI parses them. It checks both declared `Content-Length` and streamed chunks, so the limit also applies when `Content-Length` is absent.

The service binds to loopback by default. The health endpoint is `GET /health`. Authenticated run endpoints are:

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/v1/runs` | Validate and allocate a run for a pinned contract |
| POST | `/v1/runs/{run_id}/events` | Append one runtime event; sequence is server-derived |
| POST | `/v1/runs/{run_id}/seal` | Validate, freeze and sign the completed trace |
| POST | `/v1/runs/{run_id}/consume` | Atomically consume sealed evidence once |
| GET | `/v1/runs/{run_id}` | Read run status |

## Verify evidence independently

The public key can be exported from the private key and distributed through a trusted channel:

```python
from pathlib import Path
from ghostcap_v06.provenance import export_public_key_pem

private_key = Path("var/ghostcap-ed25519.pem").read_bytes()
Path("var/ghostcap-ed25519.pub.pem").write_bytes(
    export_public_key_pem(private_key)
)
```

After consuming evidence, verify it before scoring:

```python
from ghostcap_v06.provenance import verify_trace_signature

is_valid = verify_trace_signature(
    evidence["trace"],
    evidence["contract"],
    evidence["trace_signature"],
    trusted_public_key_pem,
    expected_run_id=evidence["expected_run_id"],
)
if not is_valid:
    raise RuntimeError("GHOSTCAP evidence signature verification failed")
```

Resolve the envelope's `key_id` against a trusted key registry. A public key supplied only alongside an untrusted envelope does not prove who signed it. Verification checks both the exact trace and the exact contract; changing either invalidates the signature.

## Security and deployment boundary

The bundled HTTP client rejects remote plaintext HTTP, URL-embedded credentials, query strings and fragments, invalid timeouts, and redirects. Use a trusted HTTPS endpoint for remote transport; loopback HTTP is permitted for local development only.


This service is **not multi-tenant**. It currently uses one configured bearer token for all clients, a local SQLite ledger, and one signing key per service process. It does not provide tenant-scoped authorization, customer-managed keys, key rotation/registry management, automatic retention/deletion, encrypted database storage, HSM/KMS integration, backup/recovery guarantees, billing, monitoring or an SLA.

Keep it on loopback or inside a customer-controlled private network. The `--allow-remote-bind` flag only permits binding beyond loopback; it does not add TLS or mTLS. Remote access requires a correctly configured TLS/mTLS reverse proxy and network controls. Do not expose this alpha API directly to the public internet or use a shared bearer token as enterprise tenant isolation.

The append-only SQLite triggers protect against ordinary application-level update/delete operations, not a privileged database administrator or filesystem compromise. The signing key must be kept outside the database and source repository. Apply customer-specific data minimisation, redaction, retention, deletion and access policies before handling real customer traces.
