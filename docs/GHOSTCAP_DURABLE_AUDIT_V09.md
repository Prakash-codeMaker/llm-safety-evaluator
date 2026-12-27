# GHOSTCAP durable audit journal and recovery checkpoints v0.9.0

**Status:** experimental durability hardening for the synthetic reference gateway.  
**Depends on:** v0.8 signed observer audit.  
**Storage:** SQLite WAL with synchronous=FULL, an immutable-by-API event table, and a signed checkpoint for every committed event.  
**Cryptography:** existing Ed25519 event signatures plus Ed25519 signatures over canonical checkpoint records.

## What v0.9 adds

### Durable event and checkpoint transaction

When durable mode is enabled, each gateway audit event and its corresponding signed checkpoint are inserted in one SQLite BEGIN IMMEDIATE transaction. The connection uses SQLite WAL mode and synchronous=FULL. A checkpoint binds:

- schema version (0.9.0);
- run ID and the run nonce;
- the latest contiguous event sequence;
- the SHA-256 head hash of the signed event chain;
- the Ed25519 key fingerprint; and
- a local UTC creation timestamp.

The checkpoint signature covers the canonical JSON representation of those fields. The private key is never written to SQLite or included in returned evidence. Checkpoints are retained per event, not just as a mutable latest-row value.

The database is created with owner-only permissions on POSIX systems. Existing database files with group/world permissions and symbolic-link paths are rejected.

### Restart recovery and fail-closed handling

At gateway startup, every persisted run is loaded and checked before the HTTP server begins accepting requests. Recovery verifies each stored event's sequence, previous hash, canonical event hash, Ed25519 signature, run ID and run-nonce continuity. It also verifies that every event has a matching signed checkpoint and that no orphaned checkpoint exists.

The gateway reconstructs model requests, model responses, tool dispatches, tool results, and the latest gateway-owned synthetic state from the authenticated journal.

A tool dispatch that has no completed result when the gateway restarts is marked as interrupted. The gateway refuses to execute it automatically after restart. This avoids silently replaying a possibly completed operation without reconciliation. The reference harness does not implement an external transaction coordinator or real-service reconciliation protocol.

A journal write failure poisons the running store and causes subsequent evidence/state operations to fail closed. Restarting is required; a partially updated in-memory state is not served as trusted evidence.

### Checkpoint verification

verify_signed_checkpoint verifies the checkpoint signature against the independently pinned public key, and checks the expected run ID, expected out-of-band nonce, expected event count and expected verified event-chain head.

evaluate_capture_v09 requires:
1. the existing v0.7 capture-validation verdict;
2. the v0.8 signed audit chain; and
3. a v0.9 checkpoint matching that verified chain head.

The gateway adds recovery_checkpoint to evidence and exposes an authenticated GET /v1/checkpoint?run_id=... endpoint so a controller or separate archival service can retain the checkpoint outside the gateway database.

## Enable durable mode

Generate and protect the Ed25519 key as described in the v0.8 setup (GHOSTCAP_SIGNED_OBSERVER_AUDIT_V08.md). Keep the database and key outside the repository and use a directory accessible only to the gateway service identity.

Set the existing v0.8 variables plus:

- GHOSTCAP_JOURNAL_DB — filesystem path for the SQLite journal.

Or pass --journal-db /secure/local/path/ghostcap-audit.sqlite3 to the gateway. For example:

    export GHOSTCAP_GATEWAY_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    export GHOSTCAP_SIGNING_KEY_FILE="$HOME/.local/share/ghostcap/observer-ed25519-private.pem"
    export GHOSTCAP_JOURNAL_DB="$HOME/.local/share/ghostcap/ghostcap-audit.sqlite3"
    python -m integrations.openai_agents_sdk_reference.gateway \
      --host 127.0.0.1 --port 8765

The gateway's /health response advertises durable schema 0.9.0 only when a journal path is active. A missing journal setting preserves the v0.8 in-memory mode for backward compatibility; it does not silently claim durability.

Fetch the latest signed checkpoint with the same bearer token used by the reference client:

    curl -H "Authorization: Bearer $GHOSTCAP_GATEWAY_TOKEN" \
      "http://127.0.0.1:8765/v1/checkpoint?run_id=YOUR_RUN_ID"

The endpoint returns the signed checkpoint object. A controller should copy it to a separate system with independent access controls and retention. Merely storing the checkpoint beside the SQLite database does not create an independent trust anchor.

## What this does and does not establish

v0.9 demonstrates process-restart recovery for this local synthetic reference gateway, and detects event/checkpoint modification or partial deletion relative to the retained checkpoint rows. It improves crash durability; it does **not** create a complete hostile-host tamper-proof archive.

Important remaining limits:

- SQLite is a local database, not WORM storage. An attacker with sufficient database access can replace rows.
- Event and checkpoint signatures use the same observer signing key. A compromised gateway process or stolen private key can forge a replacement history and checkpoints.
- The checkpoint timestamp comes from the gateway host clock. It is not a trusted timestamp.
- The checkpoint must be retained independently by a controller/archive to detect replacement or truncation of the whole local database. The verifier must pin the public key, run nonce, expected run ID, sequence and head outside producer-controlled evidence.
- The journal records this reference gateway's synthetic state only. It is not a transaction log for real email, calendar, filesystem, commerce or payment providers.
- The model remains a deterministic SDK-boundary stub, not a live model or provider-wire observer.
- The HTTP gateway remains loopback-only and bearer-authenticated, but its HTTP transport is not TLS-encrypted and the bearer token is shared with the producer.
- External security review remains outstanding under Issue #76.

Do not describe v0.9 as WORM storage, a trusted timestamp service, production security boundary, complete external side-effect observer, external audit, or safety certification.

## Regression coverage

tests/test_durable_audit_v09.py covers successful state/evidence recovery after constructing a new gateway store, checkpoint verification with the pinned key, wrong-key rejection, refusing automatic replay of an interrupted dispatch, event tampering detection at restart, missing checkpoint detection, and owner-only database permissions.
