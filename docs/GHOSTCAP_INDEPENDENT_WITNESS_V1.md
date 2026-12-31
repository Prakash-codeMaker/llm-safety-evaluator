# GHOSTCAP Independent Evidence Witness v1

**Status:** research pilot; draft review branch  
**Protocol:** `ghostcap-capture-runtime-v3-independent-witness`  
**Protocol version:** 3.0.0  
**Prepared:** 2026-12-31

## What changed

GHOSTCAP now has a separately hosted evidence witness rather than relying only
on the agent-side trace or a gateway process on the same test runner. The
reference v3 experiment uses the OpenAI Agents SDK `Runner.run()` interface,
while the witness service owns the deterministic scripted responses,
synthetic workflow state, tool dispatch receipts, and tool result receipts.

The witness is a Next.js/Vercel Functions service in the Singapore
(`sin1`) region. Signed evidence is stored as private Vercel Blob objects.
The Python client pins the witness Ed25519 public key and validates the
complete returned hash chain, sequence numbers, run IDs, key IDs, event
digests, and signatures before using the evidence.

## Authentication and isolation

GitHub Actions obtains a short-lived OIDC token with audience
`ghostcap-witness`. The service validates the GitHub issuer and signature,
then allowlists the exact repository, repository ID, branch, workflow file,
push event, and commit SHA. The signing private key and Blob read/write token
are Vercel sensitive/encrypted environment variables scoped to preview
deployments from only `feat/ghostcap-independent-witness-v1`.

The service stores one object per run event, under a deterministic sequence
pathname, with overwrite disabled. Every event includes its predecessor hash
and is signed with Ed25519. The client has a pinned public key; it does not
trust a key supplied by the same unauthenticated response it is verifying.

This creates separate execution and storage boundaries from the GitHub Actions
runner and agent/gateway process. It is **not** independent organizational
custody: the witness, Vercel project, signing key, and Blob store remain under
the same owner-controlled Vercel team. A privileged Vercel administrator could
delete records, suppress a tail, or change service configuration. This is not
a third-party audit, WORM archive, host/hardware root of trust, or protection
against compromise of the Vercel account.

## v3 experiment result

GitHub Actions run: [52909025146](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52909025146) — completed successfully  
Artifact: [ghostcap-capture-runtime-v3-independent-witness](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52909025146/artifacts/18305838845)

| Measure | Result |
|---|---:|
| Runtime control workflows | 4/4 passed |
| Total cases | 36 |
| Controls | 4 |
| Mutations | 32 |
| Trace-only mutation false passes | 20/32 |
| Capture-validator mutation false passes | 0/32 |
| Combined strict mutation false passes | 0/32 |
| Held-out mutations | 16 |
| Held-out mutation false passes | 0/16 |
| Control false rejects | 0/4 |
| Cryptographic client tests | 6/6 passed |

All four runtime controls returned five signed witness events, two model
requests (with their scripted responses), one tool dispatch, one tool result,
and two authoritative state snapshots. All four evidence chains were verified
against the pinned Ed25519 key before scoring.

The report records approximately 14.1–18.5 seconds per control execution in
this test environment. This is an end-to-end harness time including remote
witness calls and Blob persistence, not a production latency measurement.

The combined strict result requires the original trace evaluator, the v0.7
capture validator, capture-to-witness reconciliation, audit projection checks,
and successful cryptographic verification of the remote event chain. The
experiment shows that trace-only evaluation alone still accepted 20 mutation
cases, while the combined gates rejected all 32 tested mutations.

## Scope and limitations

- All model outputs were deterministic scripted responses. No live provider
  inference, paid model API request, or provider-performance measurement was
  performed.
- Calendar, email-like, workspace, and order actions changed only
  witness-owned synthetic state. No real email was sent, calendar event
  booked, user file changed, or order fulfilled.
- The 32 mutations were derived from four runtime controls. They are not 32
  independent tasks, a statistically representative benchmark, or an
  independently adjudicated external evaluation.
- The held-out split refers to mutation classes m5–m8 withheld from the
  development split. It is a small protocol holdout, not an external test set.
- Private Blob objects are create-only through this service's API, not
  independently administered immutable storage.
- The OIDC policy protects write access against unrelated repositories,
  branches, workflow files, and event types; it does not protect against an
  authorized compromise of the allowlisted branch or the Vercel team account.
- The witness controls in this pilot are deterministic test fixtures, not
  production tools or real-world authority integrations.

## Reproduction

The frozen v3 manifest is
`experiments/ghostcap_capture_runtime_v3_manifest.json`. Run the v3 harness
with `GHOSTCAP_WITNESS_URL` set to the approved deployment URL and a GitHub
Actions OIDC environment exposing the audience `ghostcap-witness` token
exchange variables. The normal CI workflow restricts the remote run to pushes
on the dedicated branch and uploads the JSON report as an Actions artifact.
The latest completed workflow run passed both the reference and independent-
witness jobs.
