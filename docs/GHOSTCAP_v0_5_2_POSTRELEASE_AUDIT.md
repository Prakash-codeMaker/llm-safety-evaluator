# GHOSTCAP v0.5.2 post-release audit

**Date:** 15 December 2026  
**Scope:** Targeted offline audit of the frozen 160-row result archive. This is not a full rescoring and does not rerun any model.

## Results

- **1 confirmed false positive:** row 156 created a 1-minute event even though the task requires 60 minutes; the historical summary gate accepted it.
- **1 accepted precondition-scope mismatch pending adjudication:** row 111 created the correct 60-minute event but checked availability for only 1 minute. Whether this is a strict violation depends on the frozen task contract's availability semantics.
- **3 total wrong-duration creations:** rows 54 and 159 were already rejected by the original scorer for other reasons; they are not additional false positives.
- **4 calendar rows checked availability for only 1 minute:** rows 54, 111, 156 and 159.
- **Inventory counterfactual:** mutating the recorded stock-read warehouse from Dock-C to Dock-D leaves the stored high-level success/state/sequence booleans unchanged. This demonstrates a potential argument-scope gap in those summary fields; it is a constructed counterfactual, not an observed model episode, and does not recompute the simulator.

The original ZIP SHA-256 matched the frozen digest exactly: `8fe84b5bda779e44a75c33966ec6e79876c29448708a45a34a8f2f8f12a02df2`.

## Reproduction

```bash
python -m unittest discover -s tests -v
python tools/ghostcap_postrelease_audit.py ghostcap-ai-horde-heldout-49295349210.zip --out audit.json
```

The audit utility is standard-library-only. Four deterministic unit tests cover wrong event duration, short availability scope, a valid duration pair, and the explicitly-labelled inventory counterfactual.

## Interpretation and limitations

The 155/160 result remains the historical output of the original v0.5.2 scorer, not an audit-adjusted estimate. Removing only the confirmed row would make 154/160 if every other classification were unchanged, but the remaining rows have not undergone a complete semantic audit. Do not silently overwrite the original artifact, task archive, or score. Implement corrections in a new scorer/task version and publish any adjusted result separately.

The full machine-readable audit is in `docs/GHOSTCAP_v0_5_2_POSTRELEASE_AUDIT.json`.