# GHOSTCAP LangGraph integration smoke

## Purpose and evidence boundary

This optional integration exercises the actual LangGraph `StateGraph` builder and compiled graph invocation with GHOSTCAP's `InstrumentedToolExecutor`. It runs one deterministic valid task in each existing synthetic task family: calendar booking, inventory transfer and support-ticket escalation.

Graph nodes are used for the agent request, tool execution, next-turn context construction, dependent tool execution and completion. The tool nodes call local in-memory Python functions through the real GHOSTCAP executor. The next-turn node reads the completed result from graph state, builds a model-context object, and only then marks the read result visible to the recorder.

The integration deliberately uses scripted graph nodes, not an LLM. It does not test prompt serialization, provider response parsing, model-selected tool calls, retries, checkpoints, streaming, parallel branches, or external integrations. It is framework plumbing evidence, not a live-agent benchmark.

## Version and installation

LangGraph 1.3.5 is pinned in `requirements-langgraph-test.txt`. The release published on 18 December 2026 requires Python 3.11 or later, so this optional integration is isolated in CI on Python 3.12; GHOSTCAP's core Python 3.10 support remains unchanged. See the [PyPI package metadata](https://pypi.org/project/langgraph/).

```bash
python -m pip install -r requirements-test.txt -r requirements-langgraph-test.txt
python -m pip install .
python tools/run_ghostcap_v06_langgraph_demo.py --output-dir artifacts/ghostcap_v06_langgraph_demo
python -m unittest discover -s tests -p "test_ghostcap_v06_langgraph_integration.py" -v
```

## Integration rule: mark only actual model-visible results

LangGraph state can contain a tool result that was not actually serialized into the next model request. A production integration must call `begin_turn(..., visible_call_ids=[...])` only after the framework adapter has constructed the actual model input and can identify the tool results included in it. Do not infer visibility from node order, a state key existing, or a tool server returning successfully.

The smoke demo's deterministic `agent_request_write` node explicitly reads the previous tool result from graph state to construct its `model_context` object, then marks that result visible. In a live model integration, the corresponding hook belongs immediately after request-message construction and before dispatch to the provider.

## How to extend this pilot safely

1. Replace scripted graph nodes with the selected agent's model node while keeping the actual prompt/message assembly visible to the recorder adapter.
2. Preserve stable call IDs across framework tool-call and tool-result events.
3. Record tool call arguments before execution, tool results after execution, and real pre-call state snapshots.
4. Mark visibility only for call IDs included in the actual model request; test omitted, truncated and transformed result cases.
5. Add integration tests for retries, graph resume/checkpoint, parallel tool calls, exceptions and partial failures before using the adapter with external tools.
6. Add a sandboxed state/effect observer that is appropriate for the actual backing system, and document which side effects it cannot see.

Neither the demo nor its CI job invokes a model or accesses customer systems. The full instrumented multi-family runtime suite remains separate from this three-case framework integration smoke.