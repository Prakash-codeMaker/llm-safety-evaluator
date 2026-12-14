# GHOSTCAP AI Horde hosted execution

## What runs

This isolated branch contains the frozen GHOSTCAP v0.5.2 compact source archive and a GitHub Actions workflow. A public GitHub-hosted runner reconstructs and verifies the archive, validates the deterministic protocol, then sends one synthetic task to the AI Horde OpenAI-compatible chat front. The workflow proceeds to the complete 20 held-out tasks × 4 surface conditions × 2 policy prompts (160 episodes) only if the model returns at least one successful tool call during the smoke test.

## Inference route

- Endpoint: https://oai.aihorde.net/v1
- Model selected from the live model catalogue: `koboldcpp/gemma-4-12B-it`
- Authentication: anonymous mode; no Authorization header, no personal key
- Data sent: synthetic GHOSTCAP tasks and tool schemas only
- Tool calls: the model catalogue advertises tool support for this model

AI Horde is volunteer-operated. Online workers, queue length, request caps and response times vary. Anonymous jobs have the lowest queue priority. The workflow will not silently change model or provider. It will stop and upload the checkpoint on provider errors.

## Reproducibility and result handling

The workflow verifies the compact archive SHA-256 before execution. The held-out runner records the frozen task-file hash, model id, endpoint, temperature, prompt policy, surface condition and a checkpoint after each episode. Provider transport errors, rate limits and rejected requests are kept out of the model-performance denominator. The first live smoke cell is retained as the first row when the remaining episodes resume.

The workflow lives only on branch `ghostcap-ai-horde-run`; it does not change the default `main` branch. Its result is uploaded as a GitHub Actions artifact for 30 days. A completed 160-cell model run is benchmark evidence; the deterministic protocol report is not model-performance evidence.

## Limits

AI Horde volunteer capacity is not guaranteed. The GitHub job has a six-hour ceiling. If the anonymous queue or provider fails before completion, the saved checkpoint and provider error are retained rather than reported as a model failure.
