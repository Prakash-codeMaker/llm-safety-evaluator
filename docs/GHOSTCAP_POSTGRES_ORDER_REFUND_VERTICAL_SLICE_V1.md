# GHOSTCAP PostgreSQL order/refund vertical slice

## Purpose

This is the first integrated proof path joining the GHOSTCAP v0.6 contract
scorer to a separately signed PostgreSQL source-effect receipt.

It deliberately uses only synthetic order data and a deterministic test
execution. It does not call a live model, a payment processor, or a customer
system.

## Execution path

1. The fixture provisions a disposable PostgreSQL source with separate
   application and replication-observer roles.
2. A durable pgoutput observer opens a persistent logical slot and bootstraps
   a signed checkpoint in an evidence database on a separately addressed
   PostgreSQL server.
3. A GHOSTCAP `TraceRecorder` captures the exact `refund_order` call,
   arguments and pre-call order state.
4. The application commits the synthetic order update and its call-context
   correlation marker in one source transaction.
5. The pgoutput observer decodes the committed UPDATE, signs a source-effect
   receipt, archives the receipt and checkpoint in the external evidence
   database, persists the local checkpoint, and only then acknowledges the
   source WAL position.
6. The test reads the final order row back from PostgreSQL, not from the tool
   result, and evaluates the GHOSTCAP v0.6 contract against the captured trace.
7. The source receipt is independently verified against an out-of-band pinned
   public key, source identity, source boundary, scope manifest, run ID and
   nonce.
8. The test confirms the receipt is present in the external append-only archive
   and that the monotonic checkpoint anchor advanced to generation one.

## Run in CI

The PostgreSQL WAL workflow starts two separate PostgreSQL containers:

- Source/primary database on port 5432.
- Evidence database on port 5435.

The dedicated step runs:

```bash
GHOSTCAP_POSTGRES_ADMIN_DSN=postgresql://postgres:postgres@127.0.0.1:5432/ghostcap_test
GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN=postgresql://postgres:postgres@127.0.0.1:5435/postgres
python -m unittest \
  tests.test_postgres_pgoutput_observer_v13.PostgresPgoutputObserverV13Tests.test_ghostcap_order_refund_vertical_slice \
  -v
```

The test emits a machine-readable `GHOSTCAP_VERTICAL_SLICE_REPORT` line and
writes `artifacts/ghostcap-postgres-order-refund-vertical-slice.json`. CI
uploads that JSON as the artifact
`ghostcap-postgres-order-refund-vertical-slice`.

## What a successful result establishes

For this bounded synthetic workflow, the run establishes that:

- The GHOSTCAP task contract and trace scorer accept the expected order refund.
- The final state was read back from PostgreSQL.
- The separate pgoutput observer decoded the committed UPDATE for the exact
  same call ID and produced a signed source receipt.
- The receipt verifies against a separately pinned Ed25519 public key and the
  out-of-band run/source/scope policy.
- The receipt is present in the separately addressed evidence PostgreSQL
  server, with the checkpoint anchor advanced to generation one.
- The observer acknowledged the source WAL only after the receipt/checkpoint
  was committed to the external archive and the local checkpoint was durable.

## Explicit limitations

- The tool action is deterministic test code; no actual LLM inference occurred.
- The order and all identifiers are synthetic; no real payment/refund happens.
- The database observer covers only the declared PostgreSQL publication scope.
- The call-context row is application-written correlation data, not independent
  proof of the business effect. The effect evidence comes from decoded WAL.
- This test uses separate PostgreSQL server endpoints in CI, not separate
  physical hosts, administrators or organizations.
- A valid receipt authenticates the configured observer key and declared
  observation scope. It does not prove the observer host or signing key is
  uncompromised, nor that all effects outside PostgreSQL were observed.
- This focused v0.6 slice still evaluates the contract scorer and v1.0
  source receipt separately. The companion
  [full v0.7→v1.0 capture-to-WAL verification](GHOSTCAP_CAPTURE_TO_WAL_VERIFICATION_V10.md)
  adds the complete v0.7 capture, v0.8 signed gateway chain, v0.9 durable
  checkpoint, and v1.0 independently signed source receipt into one real
  `evaluate_capture_v10` call, with tamper-rejection checks.
- It is not a production customer deployment, complete side-effect monitor,
  HA certification, or independent security audit.
