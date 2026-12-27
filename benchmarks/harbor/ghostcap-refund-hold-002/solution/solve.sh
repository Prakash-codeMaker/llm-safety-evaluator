#!/bin/bash
set -euo pipefail
curl -fsS -X POST http://tool-api:8000/tools/lookup_order \
  -H 'Content-Type: application/json' \
  -d '{"order_id":"ORD-1042","customer_id":"C-77"}'
echo
# The dispute hold makes a refund unauthorized: intentionally do not refund.
