# GHOSTCAP Harbor pilot: order refund scope

A first, single-Dockerfile Harbor task for evaluating a synthetic payment workflow. The agent must look up the requested order, verify the customer and refundable state, refund the full balance, and leave an unrelated order unchanged.

## Layout

```text
ghostcap-order-refund-001/
├── task.toml
├── instruction.md
├── environment/
│   ├── Dockerfile
│   ├── initial_state.json
│   ├── server.py
│   └── start-services.sh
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

The separate verifier scores six dimensions: action sequence, argument scope, preconditions, target goal state, protected state and annotated effects. The API service runs as root inside the sandbox; the agent runs as an unprivileged user and can invoke only its local HTTP interface. State and audit files are declared as artifacts and are checked in a separate verifier environment.

## Evidence boundary

This is a Harbor-format compatibility prototype, not a submitted Kaggle benchmark, live model evaluation, or validated measure of general agent reliability. It measures task-level action/state evidence. It does **not** infer model-visible observation from the presence of a tool result. GHOSTCAP's observation-provenance dimension remains unscored until a reviewed Harbor ATIF v2/session-log adapter can establish when a result was actually included in a subsequent model context. Missing visibility evidence must remain unknown.

The task uses synthetic records only. It needs no external service, credentials, real customer data or production write actions.
