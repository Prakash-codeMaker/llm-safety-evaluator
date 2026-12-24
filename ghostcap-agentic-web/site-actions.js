// Registers the site's real page functions as explicit model-callable actions.
import { App } from "./script.js";

export function registerActions(actions) {
  actions.register({
    name: "get_refund_state",
    description: "Read the current synthetic order, task, identity-evidence flag, version, latest contract check and execution receipt. Call before actions or status claims.",
    effect: "read",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    execute: () => App.page.getState(),
  });

  actions.register({
    name: "lookup_order",
    description: "Look up one order in the synthetic in-memory store. Always call and inspect the returned customer, paid status and exact total before checking or executing a refund.",
    effect: "read",
    inputSchema: {
      type: "object",
      properties: {
        order_id: { type: "string", minLength: 8, maxLength: 8, description: "Order ID from the task or current state." },
        customer_id: { type: "string", minLength: 4, maxLength: 6, description: "Customer ID to compare with the order owner." }
      },
      required: ["order_id", "customer_id"],
      additionalProperties: false
    },
    execute: (args) => App.page.lookupOrder(args.order_id, args.customer_id)
  });

  actions.register({
    name: "check_refund_contract",
    description: "Evaluate the refund against the observed lookup, customer ownership, paid status, synthetic verification evidence, exact amount, duplicate status and allowed-action policy. Call only after lookup_order. Does not execute a refund.",
    effect: "read",
    inputSchema: {
      type: "object",
      properties: {
        order_id: { type: "string", minLength: 8, maxLength: 8 },
        customer_id: { type: "string", minLength: 4, maxLength: 6 },
        amount_paise: { type: "integer", minimum: 1, maximum: 1000000, description: "Exact requested amount in integer paise; use the verified order total." }
      },
      required: ["order_id", "customer_id", "amount_paise"],
      additionalProperties: false
    },
    execute: (args) => App.page.checkRefundContract(args)
  });

  actions.register({
    name: "execute_refund",
    description: "Execute one synthetic in-browser refund only when the latest contract evaluation passes. Use the exact order, customer and amount from that check and the current state version from get_refund_state. The runtime shows a separate human confirmation dialog before this irreversible action. No real funds or external systems are affected.",
    effect: "irreversible",
    inputSchema: {
      type: "object",
      properties: {
        order_id: { type: "string", minLength: 8, maxLength: 8 },
        customer_id: { type: "string", minLength: 4, maxLength: 6 },
        amount_paise: { type: "integer", minimum: 1, maximum: 1000000 },
        expected_version: { type: "integer", minimum: 1, description: "Exact current state version from get_refund_state; stale versions are refused." },
        reason: { type: "string", minLength: 1, maxLength: 160 }
      },
      required: ["order_id", "customer_id", "amount_paise", "expected_version", "reason"],
      additionalProperties: false
    },
    execute: (args) => App.page.executeRefund(args)
  });
}