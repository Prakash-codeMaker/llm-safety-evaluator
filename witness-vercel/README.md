# Vercel deployment scope

This directory is a deployment-scope sentinel on the GHOSTCAP core review branch. The independently hosted witness application is maintained on `feat/ghostcap-independent-witness-v1`; this branch intentionally does not copy that application into the core provenance PR.

The Vercel project uses this `vercel.json` to build only the witness application branch and to skip the core review branch. Keep the branch allowlist synchronized with the actual witness application branch.
