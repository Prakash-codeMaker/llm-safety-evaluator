# GHOSTCAP — signed scorer reports

**Status:** alpha reference implementation  
**Schema:** \`ghostcap.signed-scorer-report.v1\`  
**Implementation:** \`ghostcap_v06/scorer_report.py\`  
**Tests:** \`tests/test_ghostcap_signed_scorer_report.py\`

## Why the scorer report needs its own signature

A capture signature authenticates a capture service's statement about a trace, contract, task and run. It does not authenticate the evaluator's resulting score. A report containing \`strict_success: true\` is still just data unless a verifier can establish which scorer issued it and whether its contents were changed.

GHOSTCAP now has a separate scorer-report signature. It binds the complete canonical JSON report to:

- a scorer identity and scorer key ID;
- the independently expected run ID and task ID;
- the canonical contract SHA-256;
- the canonical captured-trace SHA-256;
- the SHA-256 of the complete report body; and
- a timezone-aware issue timestamp.

The Ed25519 signature covers those identity/context claims and the report digest. The report body is included in the package; the verifier recomputes its digest before accepting the signature.

## Defensive input limits

The verifier accepts only strict JSON values, rejects cyclic object graphs and
limits nested JSON containers to 128 levels before serialization. The canonical
report body is capped at 25 MiB. Scorer and task/run identifiers are bounded,
issue timestamps are limited to 64 characters, and the Ed25519 signature must
use the canonical 88-character Base64 representation of exactly 64 bytes.
These checks are input-hardening limits, not substitutes for process-level
request-size limits or isolation when the verifier handles untrusted files.

## Trust roles

Keep these roles and trust anchors distinct:

1. **Agent / trace producer:** produces tool calls and results. It does not hold capture or scorer private keys.
2. **Capture signer:** signs the trace/run/contract after the capture service has applied its own admission and completeness rules.
3. **Scorer:** evaluates the contract against the captured evidence and verifies the capture signature using a pinned capture public key. It signs the resulting report with a scorer key.
4. **Action backend:** applies its own policy and signs backend action receipts.
5. **Independent verifier:** pins scorer and backend issuer keys, independently supplies the expected run/task/contract context, checks the captured trace and verifies the signed scorer report before it trusts \`strict_success\` for action assurance.

A signature proves that a particular trusted key signed a particular payload. It does not prove that the scorer is correct, honest, uncompromised, or independent in the organizational sense. Key ownership, scorer identity, and trust configuration remain out-of-band responsibilities.

## Create the signed report in the scorer trust domain

The scorer signs the exact report it produced after evaluating the contract and verifying the capture trace signature:

\`\`\`python
from ghostcap_v06 import (
    create_signed_scorer_report,
    contract_sha256,
    evaluate,
)

score = evaluate(
    contract,
    captured_trace,
    initial_state,
    final_state,
    trace_signature=capture_signature,
    trusted_public_keys={"capture-key-01": capture_public_key_pem},
    expected_run_id=trusted_run_id,
)

signed = create_signed_scorer_report(
    score,
    scorer_id="production-scorer-eu-1",
    key_id="scorer-signing-key-2026-01",
    run_id=trusted_run_id,
    contract=contract,
    captured_trace=captured_trace,
    private_key_pem=scorer_private_key_pem,
)

# Persist signed as signed-scorer-report.json. Keep the private key
# inside the scorer service, preferably behind KMS/HSM-backed signing.
\`\`\`

The signer refuses reports whose task, contract digest, trace digest, capture-signature result or capture-signature run ID does not match the supplied evidence context. Failed task reports may still be signed; a valid signature never changes \`strict_success: false\` into a pass.

## Verify independently

The verifier pins keys by scorer identity and key ID, then supplies run ID, task ID, contract digest and captured trace independently:

\`\`\`python
from ghostcap_v06 import verify_signed_scorer_report

verification = verify_signed_scorer_report(
    signed_scorer_report,
    trusted_scorer_public_keys={
        "production-scorer-eu-1": {
            "scorer-signing-key-2026-01": pinned_scorer_public_key_pem,
        }
    },
    expected_scorer_id="production-scorer-eu-1",
    expected_run_id=trusted_run_id,
    expected_task_id=contract["task_id"],
    expected_contract_sha256=contract_sha256(contract),
    captured_trace=captured_trace,
)

if not verification["verified"]:
    raise RuntimeError("; ".join(verification["errors"]))

verified_score = verification["report"]
\`\`\`

The verifier rejects a different scorer identity, an unpinned key, a modified report body, a different task, contract, trace or run, an invalid capture-signature status, and unsupported envelope fields. A run replay is rejected even where two runs happen to have identical trace content.

## Enforce it in action receipt assurance

\`verify_action_receipt_assurance()\` and \`attach_action_receipt_assurance()\` now require the signed scorer package, the scorer-key trust map, and an independently expected scorer ID. They verify the signature and require the passed \`verification_report\` to be exactly the canonical report body inside that signed package before checking backend receipts.

This prevents callers from accidentally passing a different unsigned report to action assurance after verifying some other scorer envelope.

## Offline CLI

For contract-declared or legacy backend action assurance, \`ghostcap-verify-bundle\` now requires all of the following together:

- \`--signed-scorer-report PATH\`
- \`--expected-scorer-id SCORER_ID\`
- one or more \`--trusted-scorer-public-key SCORER_ID=KEY_ID=PEM_PATH\`
- the independent backend policy and source/key trust inputs;
- the capture signer public key and independently expected run ID.

Example fragment:

\`\`\`bash
ghostcap-verify-bundle \\
  --bundle ./evidence-bundle \\
  --expected-run-id run-2026-12-23-0042 \\
  --trusted-public-key capture-key-01=./capture-public.pem \\
  --signed-scorer-report ./signed-scorer-report.json \\
  --expected-scorer-id production-scorer-eu-1 \\
  --trusted-scorer-public-key \\
    production-scorer-eu-1=scorer-signing-key-2026-01=./scorer-public.pem \\
  --backend-policy ./backend-policy.json \\
  --trusted-action-public-key \\
    refund-backend=refund-key-01=./backend-public.pem \\
  --trusted-action-source refund-backend=refund-provider \\
  --out ./verification-report.json
\`\`\`

The signed scorer report must correspond to the same bundle and report that the offline verifier independently recomputes. Do not copy the scorer public key from the signed envelope or from the agent; obtain it from trusted deployment configuration.

## Limits and operational requirements

- The scorer signing key must not be exposed to an agent or bundled with the signed report.
- The trusted scorer identity/key mapping must come from an independent trust configuration. A key supplied only by the report producer is not a trust anchor.
- Key rotation should be handled by explicitly pinning accepted key IDs under the same scorer identity, with revocation performed out of band.
- \`issued_at\` is signed data, not a trusted timestamp. Use a trusted timestamping service or append-only transparency log if trusted time is required.
- A valid scorer signature attests what the scorer signed; it is not a proof that the scorer's software or runtime was uncompromised.
- Capture signature verification does not prove the recorder captured every event or that the model understood the result.
- Backend receipts still need independent issuer/source pinning and exact trace correlation. A scorer signature does not replace backend enforcement or backend signatures.

This is an alpha reference implementation with automated regression coverage. It is not an independent third-party audit or a production certification.
