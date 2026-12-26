# GHOSTCAP external-attestation independent review packet

## Review scope

This packet narrows the review to the external-action attestation verifier and its local replay store:

- `ghostcap_v06/external_attestations.py`
- `tests/test_ghostcap_external_attestations.py`
- `ghostcap_v06/README.md`
- `docs/GHOSTCAP_INDEPENDENT_EVIDENCE_NETWORK.md`

The related provider adapter is Stage D2:

- `ghostcap_v06/stripe_refunds.py`
- `tests/test_ghostcap_stripe_refunds.py`

The Stripe adapter is read-only and uses mocked provider transport in CI. No live Stripe request is part of the test suite.

## Security claims and boundaries

A valid v2 attestation demonstrates that a private Ed25519 key corresponding to an independently pinned issuer/key pair signed a domain-separated payload containing the canonical envelope metadata and the exact canonical strict-JSON evidence bytes. The detached v1 evidence-digest format is no longer accepted; legacy packages must be reissued by the signing issuer.

- issuer and key identity;
- source-system identity authorized for that issuer;
- attestation and source-record identifiers;
- expected run, task and action identifiers;
- source timestamp plus explicit timestamp semantics;
- normalized outcome; and
- the exact canonical strict-JSON evidence bytes, directly covered by the Ed25519 signature (no public evidence digest is emitted).

The verifier does **not** prove that the issuer is honest, that the provider record is true, that an external action happened, or that the source clock is trustworthy. The expected run/task/action IDs and issuer/source allow-list must be supplied independently of the package.

## Persistent replay-store behavior

The CLI accepts an optional `--replay-db PATH`. With that option, the verifier:

1. Opens a local SQLite database after checking that the path is a regular non-symlink file, its parent exists and is not group/world writable, and the database file has private permissions on POSIX.
2. Checks SQLite integrity and validates the versioned table, uniqueness constraints and append-only triggers. Unknown/corrupt schemas fail closed. The v1 replay-store migration validates the old schema and guards, preserves consumed issuer/attestation and source/source-record identifiers, and drops the legacy digest column when rebuilding the v2 table.
3. Starts `BEGIN IMMEDIATE`, loads previously observed attestation IDs for the issuer and source-record IDs for the source system, verifies the package, and inserts replay identifiers only after successful verification.
4. Commits verification and replay-ID consumption in one transaction. Failed verification does not consume IDs; concurrent local verifications serialize through SQLite's write lock.

The store is local verifier state, not a replicated/global replay service. It does not protect against a privileged operator who can replace, edit or restore the database file or its backups. Operators must retain and protect the DB as part of verifier state. Reinitializing from an older backup can reopen a replay window.

The CLI refuses an output path that aliases the attestation package, trusted public-key files or replay database. This avoids accidental overwriting of trust inputs or resetting replay state.

## Adversarial cases covered

The focused tests cover:

- direct evidence/envelope tampering, unsupported legacy v1 packages, invalid signatures, unknown or wrongly scoped issuer keys, and run/task/action mismatch;
- caller-supplied replay sets and persistent replay across verifier restarts;
- repeated source-record IDs under a new attestation ID;
- failed verification not consuming replay identifiers;
- concurrent duplicate verification accepting exactly one submission;
- replay DB update/delete guards, missing uniqueness constraints, v1-to-v2 migration and replay-ID preservation, unsupported/corrupt schema, symlink/non-regular paths, weak permissions and unsafe parent-directory permissions;
- CLI replay database behavior and output-path collision protection; and
- negative/conflicting external outcomes remaining separate from `strict_success`.

Run the focused suite:

```bash
python -m unittest discover -s tests -p "test_ghostcap_external_attestations.py" -v
```

Run the full project suite:

```bash
python -m unittest discover -s tests -v
```

## Questions for an independent reviewer

1. Are the replay namespaces appropriate: attestation ID per issuer and source-record ID per source system? Are there source identity aliasing or key-rotation cases that require different scoping?
2. Does `BEGIN IMMEDIATE` plus the unique constraints provide the intended at-most-once behavior for concurrent verifier processes on a local filesystem?
3. Are the filesystem, schema-version, integrity-check and append-only guard checks sufficient for the stated local-host threat model?
4. Are any crash/restart, corrupted-backup, interrupted-write or output-failure cases missing?
5. Are there JSON parsing/canonicalization or envelope-validation cases that could cause false acceptance?
6. Does the documentation accurately distinguish signed issuer statements from independently proven provider truth and trusted time?

Please report findings by severity with exact file/line references and a minimal reproducer for any suspected false acceptance. A brief critique is valuable; approval or certification is not being requested.

## Validation boundary

Hosted CI results are recorded in [PR #38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38). Model-specific optional jobs may be skipped. A live Stripe test-mode retrieval remains a separate operator-controlled validation step requiring a Stripe sandbox key and existing test refund. Use `--test-mode-only` for that first test so a live-mode key is refused before any request.

This packet is a review aid, not an independent review or certification.
