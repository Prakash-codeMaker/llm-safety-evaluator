# GHOSTCAP v0.7→v1.0 capture-to-WAL verification

## Purpose

This milestone adds a single, reproducible verification path that combines
GHOSTCAP's runtime capture, signed gateway audit, durable gateway checkpoint,
and independently signed PostgreSQL source-effect receipt. The final verdict is
produced by the real \`evaluate_capture_v10\` implementation. It does not mock
the v0.7, v0.8, v0.9, or v1.0 validators.

The workflow uses a deterministic synthetic order refund. It is an integration
test, not a live-model or production payment experiment.

## Evidence path

1. **v0.6 contract and trace.** \`TraceRecorder\` records the exact
   \`refund_order\` call, arguments, call-time state, result, and the later model
   turn in which the result is visible. The v0.6 scorer checks the task
   obligation, precondition, goal state, protected currency, and forbidden
   effect paths.

2. **v0.7 runtime capture.** The test reads the initial and final order rows
   from PostgreSQL and produces a complete before/after state observation.
   The gateway effect list is the deterministic state diff. Two captured model
   request records establish the producing call and the next-turn
   \`function_call_output\` visibility. Their payload digests and observer
   boundaries are validated by \`evaluate_capture_v07\`.

3. **v0.8 signed gateway audit.** Model requests, model responses, the tool
   dispatch, and the tool result are serialized into an ordered event chain.
   Every event has a canonical content hash, predecessor hash, Ed25519
   signature, and gateway key identifier. The verifier pins the gateway public
   key and run nonce outside the evidence object.

4. **v0.9 durable gateway checkpoint.** The signed events are appended to the
   filesystem-backed SQLite \`DurableAuditJournal\`. Each event and its signed
   checkpoint are committed atomically. The journal is read back and verified,
   and the final signed checkpoint is supplied to the evaluator. A checkpoint
   from the first event is also used as a stale-checkpoint negative test.

5. **v1.0 independent source-effect receipt.** A separate PostgreSQL pgoutput
   observer decodes the committed source transaction and signs a receipt with
   its own Ed25519 key. The receipt binds the exact dispatch, call ID,
   arguments, tool result, source identity, source boundary and declared scope.
   The source-observer key is pinned separately from the gateway key.

6. **External evidence anchor.** The source receipt and signed checkpoint are
   written to the evidence PostgreSQL endpoint. The test confirms the receipt
   envelope digest in the archive and generation-one monotonic anchor before
   accepting the final result.

7. **Unified verdict.** The test calls the unpatched
   \`evaluate_capture_v10(contract, trace, initial_state, final_state, evidence,
   trust_policy)\`. Strict success requires the complete v0.6 contract,
   v0.7 capture evidence, v0.8 signed gateway chain, v0.9 durable checkpoint,
   v1.0 source receipt verification, and absence of contract-forbidden source
   effects.

## Adversarial checks

The same evaluator is rerun after three independent mutations:

- A gateway event payload is changed without re-signing the event. The signed
  audit verifier must reject the event.
- The latest recovery checkpoint is replaced with the checkpoint for the first
  event. The durable checkpoint verifier must reject the stale sequence/head.
- The source receipt signature is replaced with an invalid Ed25519 signature.
  The source receipt verifier must reject it.

Each negative case must produce \`strict_success: false\` and the relevant
validation flag must be false.

## CI execution

The PostgreSQL WAL workflow runs this test in the PostgreSQL 16, 17 and 18
matrix. Each job starts:

- a source PostgreSQL service on host port 5432; and
- a separate evidence PostgreSQL service on host port 5435.

The dedicated command is:

\`\`\`bash
GHOSTCAP_POSTGRES_EVIDENCE_ADMIN_DSN=postgresql://postgres:postgres@127.0.0.1:5435/postgres
GHOSTCAP_V10_VERTICAL_SLICE_REPORT=artifacts/ghostcap-capture-to-wal-v10.json
python -m unittest tests.test_ghostcap_postgres_capture_to_wal_v10 -v
\`\`\`

A JSON report is uploaded as the \`ghostcap-capture-to-wal-v10\` workflow
artifact.

## Trust boundaries and limitations

- The model requests and responses are synthetic fixture records. No live LLM
  inference or provider API request occurs.
- The business action and order data are synthetic. No payment processor or
  customer refund is contacted.
- v0.7 model-request and state-observation records are assembled by the test
  harness. This validates the format and evaluator logic; it does not establish
  a separately administered runtime-capture service.
- The gateway signing key and SQLite journal live in the CI test process. The
  test proves cryptographic verification and durable journal behavior, not
  organizational independence between gateway operator and verifier.
- The source observer uses a different key and a separate PostgreSQL evidence
  endpoint. Both PostgreSQL services run on the same CI host/network trust
  domain, so this is not proof of independent physical hosting or independent
  administration.
- The PostgreSQL observer covers only its declared publication scope. It does
  not observe effects in email, external payment systems, queues, webhooks, or
  other services.
- Key separation does not by itself establish independent control of signing
  keys, observer software, build pipeline, hosts, operators, or backups.
- Passing this test is integration evidence for this bounded synthetic path.
  It is not production readiness, end-to-end live-agent assurance, HA
  certification, complete side-effect coverage, or an independent security
  audit.
