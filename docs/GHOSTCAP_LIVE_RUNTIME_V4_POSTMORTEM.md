# GHOSTCAP Live Runtime v4 — one-shot attempt and postmortem

**Date:** 2026-12-31  
**Protocol:** `ghostcap-live-runtime-v4`  
**Status:** one provider request executed; proposal rejected before tool dispatch; no retry.

## Scope

The pilot used one Groq chat-completion request with `openai/gpt-oss-20b`, a 128-token completion cap, one forced function tool (`apply_workflow_action`), one synthetic calendar fixture, and no external calendar integration. A deterministic local finalizer was configured for the second SDK turn so it would not require a second provider inference.

Groq's current model reference lists tool use/function calling for this model and pricing of $0.17 per million input tokens and $0.36 per million output tokens. The API reference describes `max_completion_tokens` as the current completion limit parameter. See [model page](https://console.groq.com/docs/model/openai/gpt-oss-20b), [tool-use support](https://console.groq.com/docs/tool-use/overview), and [API reference](https://console.groq.com/docs/api-reference).

## What happened

The single provider request completed and returned a function-call proposal. Render's proxy parsed the proposal and accepted the fixed workflow, record ID, and nested calendar values. The Vercel witness then applied a stricter final comparison against the canonical JSON string and rejected the proposal with HTTP 422:

`live model proposal differed from the locked synthetic calendar fixture`

This comparison treated the serialized `value_json` string as byte-exact, so JSON formatting or key-order differences could fail even after the nested JSON values had passed Render's semantic check. No tool dispatch was accepted by the witness, and no synthetic state transition occurred.

The one-shot Vercel Blob marker had already been reserved before the provider request, and the Render process-level quota was also consumed. The attempt was **not retried**. The provider usage metadata was not persisted because the Vercel layer rejected the response before appending the model-request/response event; the exact token usage and cost therefore cannot be recovered from this run.

## Independent postmortem anchor

The witness's actual persisted chain contained only the signed `run_started` genesis event. No model request, model response, tool dispatch, or tool result was present. That exact stored state was committed to Sigstore Rekor using the separate ECDSA-P256 checkpoint key.

- Public Rekor entry: https://rekor.sigstore.dev/api/v1/log/entries/3f28651b144fe93c87f9d850b3a654cb9e917835aaeec94f5ddae630a0ea8572d670e0a2449ce1ee
- Rekor log index: `4663374352`
- Integrated time: `2026-12-31T06:00:49Z`
- Checkpoint SHA-256: `5dad27386fe88cf5d2b24914b009966e22bed1f99ce1b63ef976ef48b8ea6206`
- Anchored event count: `1`
- Anchored Ed25519 chain head: `69ade7983cca27bc5dfd7d997ee1b472eb647acbb2a263ffe6ee14d9f804f31a`

The public entry was independently fetched from Rekor. The client verified the ECDSA signature over the checkpoint, matched the checkpoint digest to the public `hashedrekord` body, and confirmed that the response included Rekor inclusion-proof and signed-entry-timestamp fields. **The current client does not yet cryptographically verify Rekor's Merkle inclusion proof or signed-entry-timestamp signature**; a separate Rekor verifier should be used for that final log-proof validation.

The postmortem CI artifact is [`ghostcap-live-runtime-v4-postmortem-anchor`](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52912338275/artifacts/18308735261). Its ZIP digest is `sha256:c639c14484b55a76228301f54550a2066264c109e619dc1b971b39fb112b9d50`.

## CI outcome

- The live-pilot attempt is recorded in [workflow run 52911594436](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52911594436). The v3 and baseline jobs passed; the live-pilot job failed closed at the fixture-comparison gate.
- The follow-up [workflow run 52912338275](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52912338275) passed the baseline and v3 jobs and successfully completed the read-only postmortem Rekor anchor. The live-pilot job was skipped.
- The live-pilot workflow condition is pinned to the original attempt commit, so subsequent pushes cannot automatically issue another provider request.

## Fix prepared for review

The witness route in this branch now parses `value_json`, validates the exact expected object keys and values, and then normalizes the JSON string before creating the SDK tool-call receipt. This preserves the fixture boundary while allowing harmless whitespace/key-order differences. It is committed in the review branch but **not deployed**: the Vercel Hobby deployment/sandbox daily cap prevented another deployment on 2026-12-31. The current deployed witness remains the earlier route version until the quota resets or the plan is changed.

## Safety and evidence limits

- Exactly one Groq provider request was made; usage tokens and exact cost were not persisted.
- The model proposal was rejected; no tool dispatch, synthetic calendar mutation, or external calendar access occurred.
- The one-shot marker remains consumed; this attempt cannot be replayed.
- The Rekor checkpoint attests only to the one genesis event actually stored. It does not attest to the discarded provider proposal or token usage.
- The public Rekor entry contains a digest and signature, not the prompt or model output.

See [GHOSTCAP Live Runtime v5](GHOSTCAP_LIVE_RUNTIME_V5.md) for the rotated signing key, full Rekor proof checks, and fresh one-shot pilot gate.

## Follow-up Rekor field verification and v5 rotation

A follow-up decoding of the v4 Rekor `hashedrekord` record confirmed its `publicKey.content` field contains a PEM **public key**, not private-key material. The earlier interpretation as a private-key exposure was incorrect; no private key exposure was established by that record. The ECDSA key was rotated for v5 as defense-in-depth while the verifier was expanded to validate Rekor's signed-entry timestamp, signed checkpoint and Merkle inclusion path. The old public key remains visible in its historical append-only Rekor entry. No v5 live run is enabled until the replacement Vercel route is deployed.

