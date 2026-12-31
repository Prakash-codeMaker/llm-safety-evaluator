# GHOSTCAP private evidence escrow — setup and trust boundaries

**Status:** Private Vercel Blob store created and connected; automated uploader committed. First remote upload is pending one repository secret.

## Store

| Property | Value |
|---|---|
| Store | `ghostcap-evidence-escrow` |
| Store ID | `store_7W0yxO0HANX9gj0q` |
| Access | Private |
| Region | Singapore (`sin1`) |
| Connected Vercel project | `ghostcap-agentic-web-2027` |
| Project ID | `prj_vSX4JGppFMmJQxumYchpMTMqIQes` |
| Vercel environment variable created | `BLOB_READ_WRITE_TOKEN` (Production, Preview, Development) |

The store is empty until a future experiment run uploads a bundle. Creating a store does not itself upload old run artifacts.

## One-time credential handoff

The Vercel project has a store-specific read/write token exposed to its runtime as `BLOB_READ_WRITE_TOKEN`. The GitHub Actions runner is a separate system and cannot automatically read Vercel project environment variables.

1. Open the Vercel team project **ghostcap-agentic-web-2027**.
2. Open **Settings → Environment Variables** and locate `BLOB_READ_WRITE_TOKEN` for the private evidence store. Use the dashboard's reveal/copy control if available. If the value is not revealable, create/rotate a dedicated read/write token for the `ghostcap-evidence-escrow` store in Vercel Blob settings and update the project environment variable.
3. In GitHub, open **Prakash-codeMaker/llm-safety-evaluator → Settings → Environments** and create the protected environment `ghostcap-evidence-escrow`. Configure required reviewers before adding any credential.
4. Add an environment secret named exactly `GHOSTCAP_BLOB_READ_WRITE_TOKEN` and paste the token value. Both the normal experiment-archive job and the manual microVM evidence-escrow job use this environment. Do not paste the token into chat, commit it, or print it in logs.

The secret is optional in CI. Until it exists, the private escrow job records a clear **NOT CONFIGURED** summary and preserves the existing GitHub Actions artifact as the fallback. No evidence is silently discarded.

## Upload design

The experiment's model-execution job never receives the Blob token.

1. The agent job writes its raw traces, before/after manifests, verifier results, model manifest and Ollama runtime log into `artifacts/`.
2. It creates and verifies `evidence-manifest.json` and `evidence-manifest.sha256`.
3. It uploads the complete `artifacts/` directory as a GitHub Actions artifact.
4. A separate downstream `ghostcap-evidence-escrow` job downloads that artifact on a fresh runner and verifies the manifest again.
5. The separate job packages a ZIP and uploads it to the private Blob store using `@vercel/blob@3.0.1`, create-only paths (`allowOverwrite: false`), and the repository secret.
6. It writes a separate remote receipt containing the pair ID, model digest, workflow run/attempt, commit SHA, manifest SHA-256, archive SHA-256, private Blob pathname and returned ETag. The receipt is also uploaded to Blob and retained as a GitHub artifact.

Paths are unique by pair, model, run ID, attempt and archive digest. A repeat run gets a new path. A previous object is not overwritten by the uploader.

## What this establishes

- The model-under-test process cannot read the Vercel Blob credential through its job environment.
- The uploader rechecks the downloaded file inventory and SHA-256 contents before upload.
- The private store retains a remote copy of the evidence package after the GitHub Actions artifact-retention window.
- The uploader emits a receipt binding the stored archive to the pair/run identity and recorded hashes.

## What this does not establish

- A SHA-256 manifest is an integrity inventory, not a digital signature.
- A Blob receipt is not an independent hardware attestation of the GitHub runner.
- The evidence collector still receives data after the agent run; it does not independently observe tool execution while it happens.
- Vercel account owners with permission to manage the store may still delete objects. This is not WORM/object-lock storage.
- A same-runner compromise could alter the raw evidence before packaging. A separate supervisor/microVM and a remotely managed signing identity remain later trust-boundary milestones.

The next architectural phase is to move agent execution into a disposable worker, have an observer outside that worker stream signed event envelopes to a separate collector, and have an independent verifier consume only sealed evidence.

## Usage and retention

The Vercel Hobby plan has finite monthly Blob storage and transfer allowances. Monitor usage before growing the experiment corpus; this project should use synthetic benchmark traces only. There is no automatic TTL in the current uploader, so uploaded evidence remains until an authorized store owner removes it.

References:
- [Vercel Blob private storage](https://vercel.com/docs/vercel-blob/private-storage)
- [Vercel Blob SDK upload API](https://vercel.com/docs/vercel-blob/using-blob-sdk)
- [Vercel pricing](https://vercel.com/pricing)
