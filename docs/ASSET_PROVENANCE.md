# Asset Provenance and Licence Scope

**Checked:** 12 December 2026

## First-party assets

The current repository contains the following first-party project assets:

- Python source for the local FastAPI/Streamlit prototype.
- Python source for the paired context-ablation and blinded-annotation tooling.
- The 20-case synthetic network-support corpus and the small red-team prompt sample.
- Unit/API/UI tests, CI workflow definitions and project configuration.
- README, architecture, experiment protocol, dataset/evaluator cards, contribution and support documentation, showcase materials, and research notes.

These first-party assets are identified as part of the Apache-2.0-licensed project in `LICENSE` and `NOTICE`, subject to the maintainer completing the rights/provenance checks in the release checklist.

## Third-party components

Python dependencies are declared in the requirements files. They are dependencies, not vendored source. Each package's own licence and notices continue to apply. The repository does not grant a new licence to OpenAI, Anthropic, Google, DeepSeek, xAI, LiteLLM, Streamlit, FastAPI or other third-party trademarks or services.

Model names and provider names are used only to describe integrations. This project is not affiliated with or endorsed by those providers.

## Visual and event assets

The current Git tree does not include third-party event logos, Google/GDG/DevFest branding, vendor product logos, stock photography, externally sourced screenshots or copied slide decks. Do not add event or vendor logos to the project branding without checking the applicable brand guidelines and obtaining permission where required.

No reviewed screenshot or screen recording of a locally executed application is currently included. The headless Streamlit test is automated test evidence, not a user-interface screenshot. Capture real screenshots/video only after running the app locally with synthetic data and remove tokens, personal details and environment-specific information before publishing.

## Required maintainer checks before a tagged release

- Confirm that no employer, university, client, collaboration or funding agreement restricts redistribution of first-party code or documentation.
- Review the entire Git history for copied code, images, data, credentials, personal information and third-party notices.
- Review each dependency's licence and generate a versioned SBOM for the tagged release.
- Preserve third-party licences and attributions when adding future assets.
