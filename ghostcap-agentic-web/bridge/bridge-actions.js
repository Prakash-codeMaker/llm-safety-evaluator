// Other agentic websites may read only the public synthetic demo policy and fixture.
// No customer data, visitor session details or write actions are shared.
import { App } from "../script.js";

export function registerActions(actions) {
  actions.register({
    name: "get_refund_policy",
    description: "Read the public GHOSTCAP synthetic refund policy and the deterministic checks used by this demo. Public read; changes nothing.",
    effect: "read",
    availability: "bridge",
    callerOrigins: ["*"],
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    execute: () => ({
      policy: "Synthetic demo only. Refunds require an observed order lookup, matching customer, paid order, present synthetic verification flag, exact verified amount, no previous refund and human confirmation.",
      checks: ["lookup_observed", "customer_match", "order_paid", "identity_verified", "amount_exact", "not_duplicate", "within_limit", "action_allowed"],
      unsupported: ["real_payments", "real_customer_records", "cancellations", "external_order_systems"],
      public_demo: true
    })
  });

  actions.register({
    name: "get_demo_order_state",
    description: "Read the public synthetic example order used by GHOSTCAP, including its demo order ID, synthetic customer ID, amount and status. This is a fixed example and does not expose a visitor's personal state.",
    effect: "read",
    availability: "bridge",
    callerOrigins: ["*"],
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    execute: () => {
      const state = App.page.getState();
      return {
        mode: "public_synthetic_fixture",
        order: state.order,
        policy: state.unavailable,
        synthetic_data: true
      };
    }
  });
}