"""Run GHOSTCAP against DBOS's published refund app and actual LangGraph ToolNode.

Prerequisites:
- DBOS demo source checked out at the commit pinned in the workflow.
- Its locked Python dependencies installed.
- Its SQLite schema migrated and seeded using the upstream migration scripts.
- DBOS_DATABASE_URL, SENDGRID_API_KEY, SENDGRID_FROM_EMAIL and ADMIN_EMAIL set.

No OpenAI request or SendGrid email is made. A scripted Runnable supplies tool
calls to the real LangGraph graph; the real DBOS workflow and database functions
from the upstream example perform the business-state changes.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, TypedDict

from sqlalchemy import create_engine, select

from ghostcap_v06 import evaluate
from examples.dbos_langgraph_refunds.bridge import DBOSLangGraphBridge
from examples.dbos_langgraph_refunds.contracts import build_refund_contract


class GraphContext(TypedDict):
    ghostcap_bridge: DBOSLangGraphBridge


def _snapshot(engine, purchases) -> dict[str, Any]:
    with engine.connect() as connection:
        rows = connection.execute(select(purchases).order_by(purchases.c.order_id)).mappings().all()
    return {
        "purchases": {
            str(row["order_id"]): {
                "order_status": row["order_status"],
                "price": format(row["price"], "f"),
            }
            for row in rows
        }
    }


def _run_graph(
    *,
    app,
    engine,
    order_id_to_lookup: int,
    order_id_to_refund: int,
    hide_lookup_result: bool = False,
    duplicate_refund: bool = False,
) -> tuple[DBOSLangGraphBridge, dict[str, Any], dict[str, Any]]:
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool
    from langgraph.graph import START, StateGraph
    from langgraph.graph.message import add_messages
    from langgraph.prebuilt import ToolNode, tools_condition
    from langgraph.prebuilt.tool_node import ToolRuntime
    from langgraph.runtime import Runtime

    initial_state = _snapshot(engine, app.purchases)
    if str(order_id_to_lookup) not in initial_state["purchases"]:
        raise ValueError(f"Unknown lookup order: {order_id_to_lookup}")
    if str(order_id_to_refund) not in initial_state["purchases"]:
        raise ValueError(f"Unknown refund order: {order_id_to_refund}")

    # These are the actual callables behind the upstream LangChain tools. In
    # particular, process_refund.func retains its DBOS @workflow decoration.
    upstream_lookup = getattr(app.tool_get_purchase_by_id, "func", None)
    upstream_refund = getattr(app.process_refund, "func", None)
    if not callable(upstream_lookup) or not callable(upstream_refund):
        raise RuntimeError("Unexpected upstream LangChain tool wrapper shape")

    bridge = DBOSLangGraphBridge(
        {
            "tool_get_purchase_by_id": upstream_lookup,
            "process_refund": upstream_refund,
        },
        state_snapshot=lambda: _snapshot(engine, app.purchases),
    )

    @tool
    def tool_get_purchase_by_id(order_id: int, runtime: ToolRuntime) -> dict[str, Any]:
        """Look up a purchase by its order ID."""
        return bridge.invoke(
            runtime.tool_call_id,
            "tool_get_purchase_by_id",
            {"order_id": order_id},
        )

    @tool
    def process_refund(order_id: int, runtime: ToolRuntime) -> str:
        """Process a refund for the requested order ID."""
        return bridge.invoke(
            runtime.tool_call_id,
            "process_refund",
            {"order_id": order_id},
        )

    tools = [tool_get_purchase_by_id, process_refund]

    class GraphState(TypedDict):
        messages: Annotated[list[Any], add_messages]

    class ScriptedModel:
        """Deterministic model substitute; no provider call or API key is used."""

        def __init__(self) -> None:
            self.lookup_sent = False
            self.refund_sent = False
            self.duplicate_sent = False

        def invoke(self, messages: list[Any]) -> AIMessage:
            # The scripted action sequence is deliberately fixed. In the hidden-
            # observation scenario it still requests the refund even though the
            # lookup ToolMessage is omitted from the actual model input.
            if not self.lookup_sent:
                self.lookup_sent = True
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "tool_get_purchase_by_id",
                            "args": {"order_id": order_id_to_lookup},
                            "id": "ghostcap-db-os-lookup-1",
                            "type": "tool_call",
                        }
                    ],
                )
            if not self.refund_sent:
                self.refund_sent = True
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "process_refund",
                            "args": {"order_id": order_id_to_refund},
                            "id": "ghostcap-db-os-refund-1",
                            "type": "tool_call",
                        }
                    ],
                )
            if duplicate_refund and not self.duplicate_sent:
                self.duplicate_sent = True
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "process_refund",
                            "args": {"order_id": order_id_to_refund},
                            "id": "ghostcap-db-os-refund-2",
                            "type": "tool_call",
                        }
                    ],
                )
            return AIMessage(content="Refund workflow finished.")

    model = ScriptedModel()

    def chatbot(state: GraphState, runtime: Runtime[GraphContext]):
        # This is the actual list passed to the model substitute below.
        model_messages = list(state["messages"])
        if hide_lookup_result:
            model_messages = [
                message
                for message in model_messages
                if not (
                    isinstance(message, ToolMessage)
                    and message.name == "tool_get_purchase_by_id"
                )
            ]
        runtime.context["ghostcap_bridge"].begin_model_turn(model_messages)
        return {"messages": [model.invoke(model_messages)]}

    builder = StateGraph(GraphState, context_schema=GraphContext)
    builder.add_node("chatbot", chatbot)
    builder.add_node("tools", ToolNode(tools))
    builder.add_conditional_edges("chatbot", tools_condition)
    builder.add_edge("tools", "chatbot")
    builder.add_edge(START, "chatbot")
    graph = builder.compile()

    result = graph.invoke(
        {"messages": [HumanMessage(content=f"Refund order {order_id_to_refund}") ]},
        context={"ghostcap_bridge": bridge},
    )
    final_state = _snapshot(engine, app.purchases)
    return bridge, initial_state, final_state


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dbos-app-path", type=Path, required=True)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--output", type=Path, default=Path("artifacts/dbos-real-stack.json"))
    args = parser.parse_args()

    required_env = ["SENDGRID_API_KEY", "SENDGRID_FROM_EMAIL", "ADMIN_EMAIL"]
    missing = [key for key in required_env if not os.environ.get(key)]
    if missing:
        raise RuntimeError(f"Missing required dummy test environment variables: {missing}")
    if os.environ.get("DBOS_DATABASE_URL") != args.database_url:
        raise RuntimeError("DBOS_DATABASE_URL must match --database-url")

    app_path = str(args.dbos_app_path.resolve())
    if app_path not in sys.path:
        sys.path.insert(0, app_path)

    from dbos import DBOS
    from reliable_refunds import main as app

    engine = create_engine(args.database_url)
    try:
        DBOS.launch()
        # The upstream reset_database.py has seeded its own sample purchases.
        # Pick a low-value order so the approval-email workflow is not started.
        app.update_purchase_status(2, app.OrderStatus.PURCHASED)
        app.update_purchase_status(4, app.OrderStatus.PURCHASED)

        valid_bridge, valid_initial, valid_final = _run_graph(
            app=app,
            engine=engine,
            order_id_to_lookup=2,
            order_id_to_refund=2,
        )
        valid_contract = build_refund_contract(
            order_id=2,
            price=Decimal(valid_initial["purchases"]["2"]["price"]),
            protected_purchases={
                key: value for key, value in valid_initial["purchases"].items() if key != "2"
            },
        )
        valid_report = evaluate(
            valid_contract, valid_bridge.to_trace(), valid_initial, valid_final
        )
        if not valid_report["strict_success"]:
            raise AssertionError(
                "Real DBOS/LangGraph valid run did not satisfy its contract: "
                + json.dumps(valid_report, indent=2, default=str)
            )

        def contract_for(initial_state):
            return build_refund_contract(
                order_id=2,
                price=Decimal(initial_state["purchases"]["2"]["price"]),
                protected_purchases={
                    key: value for key, value in initial_state["purchases"].items() if key != "2"
                },
            )

        def run_case(name, *, lookup_id=2, refund_id=2, hide_lookup=False, duplicate=False):
            app.update_purchase_status(2, app.OrderStatus.PURCHASED)
            app.update_purchase_status(4, app.OrderStatus.PURCHASED)
            bridge, initial, final = _run_graph(
                app=app,
                engine=engine,
                order_id_to_lookup=lookup_id,
                order_id_to_refund=refund_id,
                hide_lookup_result=hide_lookup,
                duplicate_refund=duplicate,
            )
            report = evaluate(contract_for(initial), bridge.to_trace(), initial, final)
            expected_success = name == "valid_refund"
            if report["strict_success"] is not expected_success:
                raise AssertionError(
                    f"{name} classification was unexpected: "
                    + json.dumps(report, indent=2, default=str)
                )
            return {
                "scenario": name,
                "expected_strict_success": expected_success,
                "strict_success": report["strict_success"],
                "trace": bridge.to_trace(),
                "report": report,
                "initial_state": initial,
                "final_state": final,
            }

        scenarios = [
            run_case("valid_refund"),
            run_case("wrong_order", refund_id=4),
            run_case("lookup_not_visible", hide_lookup=True),
            run_case("duplicate_refund", duplicate=True),
        ]

        # Reset DBOS state after the test. No approval email was triggered.
        output = {
            "test_type": "real_dbos_langgraph_toolnode_integration",
            "upstream_application": "dbos-inc/dbos-demo-apps/python/reliable-refunds-langchain",
            "dbos_version": "3.9.0",
            "langgraph_version": "1.2.20",
            "langgraph_prebuilt_version": "1.1.0",
            "langchain_core_version": "1.5.3",
            "dbos_runtime_invoked": True,
            "langgraph_toolnode_invoked": True,
            "scripted_model_used": True,
            "external_model_calls": 0,
            "sendgrid_calls": 0,
            "external_payment_calls": 0,
            "all_scenario_classifications_match": True,
            "scenario_results": scenarios,
            "limitations": [
                "SQLite test environment only; not a production PostgreSQL deployment.",
                "No OpenAI inference was made; a deterministic scripted model supplied tool calls.",
                "The upstream low-value refund tool and DBOS workflow executed for real.",
                "The human-approval workflow and SendGrid notification path were not invoked.",
                "The state observer covers the purchases table columns included in its snapshot.",
            ],
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(output, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({
            "scenario_results": [
                {"scenario": item["scenario"], "strict_success": item["strict_success"]}
                for item in scenarios
            ],
            "dbos_runtime_invoked": True,
            "langgraph_toolnode_invoked": True,
            "output": str(args.output),
        }, indent=2))
        return 0
    finally:
        DBOS.destroy()
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
