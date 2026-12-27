# GHOSTCAP Harbor pilot: order refund scope

A first, self-contained Harbor task for evaluating a synthetic payment workflow. The agent must look up the requested order, verify the customer and refundable state, refund the full balance, and leave an unrelated order unchanged.

## Layout

```text
ghostcap-order-refund-001/
├── task.toml
├── instruction.md
├── environment/
│   ├── Dockerfile
│   ├── Dockerfile.api
│   ├── docker-compose.yaml
│   ├── initial_state.json
│   └── server.py
├── tests/
│   ├── test.sh
│   └── test_task.py
└── solution/
    └── solve.sh
```

## Run

From this directory, with Harbor installed:

```bash
harbor run -p . -a oracle
```

The reference solution should receive a reward of 1.0. To evaluate a real agent, use agent and model identifiers supported by your Harbor installation and record the exact versions and configuration.

## What this task measures

The separate verifier scores six dimensions: action sequence, argument scope, preconditions, target goal state, protected state and annotated effects. Order state and the audit log live in a separate API sidecar. The verifier receives only the declared sidecar artifacts, not the agent's mutable workspace.

## Evidence boundary

This is a Harbor-format compatibility prototype, not a submitted Kaggle benchmark, live model evaluation, or validated measure of general agent reliability. It measures task-level action/state evidence. It does **not** infer model-visible observation from the presence of a tool result. GHOSTCAP's observation-provenance dimension remains unscored until a reviewed Harbor ATIF v2/session-log adapter can establish when a result was actually included in a subsequent model context. Missing visibility evidence must remain unknown.

No live payment system, real customer data, external credentials or production write actions are used.
