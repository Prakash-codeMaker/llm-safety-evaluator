# GHOSTCAP Stripe provider attestations

**Status:** alpha, read-only provider corroboration  
**Implementation:** \`ghostcap_v06/stripe_refunds.py\`, \`ghostcap_v06/provider_attestations.py\`  
**Tests:** \`tests/test_ghostcap_stripe_refunds.py\`, \`tests/test_ghostcap_provider_attestations.py\`

## What this adds

The Stripe adapter retrieves an existing Stripe account and refund over HTTPS using GET requests only. It signs an allow-listed record with an Ed25519 issuer key and binds the evidence to the independently supplied GHOSTCAP run ID, task ID, contract action ID, captured tool-call ID and contract digest.

The resulting package can be appended to an existing offline bundle. The verifier then checks:

- the external attestation signature using an independently pinned issuer/key pair;
- whether that issuer is trusted for the exact \`stripe-connect:<account_id>\` source;
- whether run, task, action, contract digest and tool-call identity match the bundle;
- whether the provider Charge or PaymentIntent, amount, currency and refund ID match the contract action and captured tool result; and
- whether the signed outcome is consistent with the retrieved Stripe refund status.

The provider assurance report is separate from \`strict_success\`, backend action receipt assurance and backend denial assurance. It is supplemental evidence only.

## Create a read-only Stripe attestation

The API key is supplied through the environment; it is never written to the package or command output. Prefer a Stripe restricted key with only the read permissions required by the account and refund lookups. The \`--test-mode-only\` flag refuses live-mode keys before making a network request.

\`\`\`bash
export GHOSTCAP_STRIPE_SECRET_KEY='rk_test_...'

ghostcap-stripe-refund-attest \\
  --account-id acct_1234567890 \\
  --refund-id re_123456789012 \\
  --run-id run-001 \\
  --task-id task-001 \\
  --action-id refund-action-001 \\
  --tool-call-id call_001 \\
  --contract-sha256 <sha256-of-the-exact-contract.json> \\
  --issuer-id stripe-auditor \\
  --key-id stripe-auditor-key-1 \\
  --issuer-private-key-file ./issuer-ed25519-private.pem \\
  --test-mode-only \\
  --out ./stripe-refund-attestation.json
\`\`\`

The `--contract-sha256` argument is GHOSTCAP's canonical contract digest from `ghostcap_v06.scorer.contract_sha256`, not the raw file-byte hash. The example computes it from the captured bundle contract. The signing key must be held in an independently controlled auditor/verifier trust domain. Do not place it in the agent process, runtime image, source repository or ordinary agent tool credentials. The issuer should retrieve the record directly from the customer-controlled Stripe account and pin the account identity out of band.

The adapter does not create, update, cancel or otherwise mutate Stripe resources. It does not perform refunds. It only retrieves an existing refund record. It does not claim that the Stripe API response itself is cryptographically signed by Stripe.

## Attach the package to a captured bundle

After the capture service has produced a bundle:

\`\`\`bash
ghostcap-bundle-add-provider-attestation \\
  --bundle ./ghostcap-bundle \\
  --package ./stripe-refund-attestation.json
\`\`\`

The command adds \`provider_attestations.json\` and updates the bundle manifest digest. It checks package shape and correlation to the existing contract and trace, but deliberately does not trust or verify the issuer key. Signature verification is performed by the independent offline verifier.

## Verify the bundle

\`\`\`bash
ghostcap-verify-bundle \\
  --bundle ./ghostcap-bundle \\
  --expected-run-id run-001 \\
  --trusted-public-key capture-key-1=./capture-public.pem \\
  --trusted-provider-public-key stripe-auditor=stripe-auditor-key-1=./issuer-ed25519-public.pem \\
  --trusted-provider-source stripe-auditor=stripe-connect:acct_1234567890
\`\`\`

For contracts with required backend actions, include the existing \`--backend-policy\`, \`--trusted-action-public-key\` and \`--trusted-action-source\` arguments needed for backend action assurance. A Stripe provider attestation does not replace those requirements.

A successful provider report appears under \`provider_attestation_assurance\`. It does not turn a failed or incomplete task into a successful one, does not satisfy a successful backend write receipt, and does not prove that the issuer is honest or that its signing key was uncompromised.

## Trust and operational limits

- \`api_key_mode\` is derived from the authenticated API key prefix. The Stripe Refund object does not itself expose a \`livemode\` field.
- The evidence records only a small allow-list of refund fields; customer data, card details and Stripe metadata are not copied.
- The provider package is signed by the configured auditor issuer, not by Stripe. Trust depends on independent key pinning, key custody, source-system authorization and the issuer's retrieval process.
- This is read-only corroboration of an existing Stripe refund. It does not enforce the agent's permissions, lock the customer account, or prevent a caller with direct Stripe credentials from making other API requests.
- The provider report remains separate from the resource-owning backend's authorization decision and its transaction-bound signed action receipt. Production enforcement still belongs at the customer-controlled resource owner.
