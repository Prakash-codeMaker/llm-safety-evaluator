# GHOSTCAP targeted assurance review — 25 December 2026

## Purpose and review boundary

This is a maintainer-led, source-level engineering review of selected GHOSTCAP assurance boundaries. It is a second review route in addition to CI, CodeQL, secret scanning, the synthetic trace pack and the regression suite. It is **not** an independent third-party security assessment, penetration test, customer validation or certification.

The review focused on:

- detached trace/evidence signature verification in `ghostcap_v06/provenance.py`;
- offline evidence-bundle validation and verifier-signed receipts in `ghostcap_v06/verification_bundle.py`;
- capture-ledger input and lifecycle handling in `ghostcap_v06/capture_service.py`;
- local SDK instrumentation and model-visible result capture in `ghostcap_v06/openai_agents.py`;
- optional in-process pre-execution guard boundaries in `ghostcap_v06/pre_execution_guard.py`;
- backend action receipt correlation and the local refund reference backend in `ghostcap_v06/action_receipt_assurance.py` and `ghostcap_v06/action_gateway.py`;
- existing tests and evidence-boundary documentation for those components.

## Finding: optional bundle member prevented verifier-receipt round-trip

**Severity:** functional correctness / integration defect (not a demonstrated authorization bypass).

**Affected path:** `create_verification_receipt()` and `verify_verification_receipt()`.

The bundle schema permits the optional `action_receipts.json` member. When present, `verify_bundle()` hashes it and places its digest in `report["offline_bundle"]["file_sha256"]`. `create_verification_receipt()` signs that complete digest map. However, `verify_verification_receipt()` previously required the digest map to contain exactly the five mandatory bundle members. It therefore rejected a correctly created verifier receipt whenever the supported optional action-receipt member was included.

### Correction

Receipt verification now requires all five mandatory bundle-member digests, permits only explicitly supported optional bundle-member digests, and validates every supplied digest as lowercase 64-character SHA-256. Unknown file names remain rejected.

New tests in `tests/test_ghostcap_verification_bundle.py` cover:

1. a verifier-signed receipt round-trip with an embedded optional `action_receipts.json` member;
2. rejection of an unknown optional digest name.

The fix does not alter task-scoring rules, backend action policy, receipt trust anchors or the balanced 16-case fixture metrics.

## Remaining assurance boundaries

This targeted pass does not close the following gates:

- The OpenAI Agents SDK adapter is observational instrumentation; it does not itself authorize or prevent tool execution.
- The in-process `PreExecutionGuard` is a scoped wrapper and must not be represented as an operating-system, remote-service or universal tool boundary.
- A capture-service signature authenticates events received by the signer. It does not prove that a compromised or dishonest producer reported every event or that an external resource actually changed.
- The local refund backend is a reference sandbox implementation, not a production payment integration.
- The capture service remains alpha and single-tenant; production deployment still needs an independent architecture review, hardened secret/key management, tenant isolation, rate limiting, retention/deletion controls, operations and incident response.
- The balanced calendar pack remains a small, hand-authored synthetic control set; its scores are not field rates or customer evidence.
- The previously disclosed Pillow dependency advisory exception remains open and is not fixed by this review.

## Validation record

The optional-member round-trip tests are part of the normal Python unit-test workflow. The exact commit and hosted workflow links are recorded in PR #38 after CI completes.

Reproduce the focused tests locally:

```bash
python -m unittest tests.test_ghostcap_verification_bundle -v
python -m unittest tests.test_ghostcap_trace_mutation_invariants -v
```

## Conclusion

The targeted review found and corrected one concrete receipt-verification integration defect. The change improves consistency between the bundle schema, receipt creation and receipt verification. It does **not** establish that GHOSTCAP is production-ready or independently reviewed. The independent engineering review and customer-specific sandbox validation remain separate, outstanding requirements.
