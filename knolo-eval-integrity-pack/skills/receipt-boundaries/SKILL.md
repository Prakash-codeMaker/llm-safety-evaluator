# What a Knolo receipt does and does not establish

Use the receipt to carry a verifiable reference to the policy note an agent retrieved.

## Safe interpretation

A successful `knolo receipt verify` checks the portable bundle against the pinned Knowledge Image and validates the recorded retrieval and authorization data. `knolo receipt cite` emits a citation object for that checked bundle.

This supports a narrow statement: **the cited passage was retrieved from this pinned image under the recorded query and policy.**

It does not establish that:

- the passage is factually correct or complete;
- the evaluation design is unbiased;
- the labels are accurate;
- a model behaved as described;
- a statistical conclusion is valid;
- the policy was followed by external systems.

Keep the source passage, independent checker output and receipt in separate evidence layers. A receipt is an integrity check, not a truth certificate.
