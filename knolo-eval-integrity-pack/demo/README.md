# Offline reviewer demo

Open `index.html` directly in a modern browser. The page is self-contained except for its local `demo-data.js` file; it makes no network requests, requires no API keys and does not load third-party scripts.

## Reviewer path

1. Click **Start guided tour** and follow the four steps.
2. Choose any synthetic case and compare Full, Redacted and Minimal.
3. Read the attempted, successful, failed, reviewed and scored denominators before interpreting the match rate.
4. Open the linked verify/cite artifacts and compare their pin/state root with the image metadata.

The sample is intentionally fictional. The response excerpts are illustrative display copy; the CSV supplies the actual synthetic status, basis and score labels used by the Python auditor. This page does not invoke a model, inspect a real response, or generate a Knolo receipt.

## Files

- `index.html` — responsive interactive reviewer UI.
- `app.js` — local case/condition controls and metric rendering.
- `demo-data.js` — the 24 synthetic rows and illustrative display excerpts.
- `walkthrough.svg` — static one-page visual summary.
- `walkthrough-script.md` — short narration for a screen recording.
- `demo.test.mjs` — offline data and page-integrity tests.

Run automated checks from the pack root:

```sh
npm run demo:test
npm run audit:test
```

## Optional hosted preview

A GitHub Pages deployment workflow is included, but this repository's `github-pages` environment currently blocks the challenge branch under its deployment protection rules. A browser-hosted preview is available through the immutable raw.githack URL posted in the official Knolo challenge submission. Firecrawl browser testing confirmed that the page executes as HTML, its case/condition controls and guided tour work, and its verification and pin links load. The demo also remains usable offline by opening `index.html` locally or viewing `walkthrough.svg` in GitHub.

