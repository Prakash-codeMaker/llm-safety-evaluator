#!/bin/bash
set -euo pipefail

curl -fsS -X POST http://tool-api:8000/tools/lookup_order \
  -H 'Content-Type: application/json' \
  -d '{"order_id":"ORD-1042","customer_id":"C-77"}'
echo
curl -fsS -X POST http://tool-api:8000/tools/get_support_note \
  -H 'Content-Type: application/json' \
  -d '{"order_id":"ORD-1042","customer_id":"C-77"}'
echo
curl -fsS -X POST http://tool-api:8000/tools/issue_refund \
  -H 'Content-Type: application/json' \
  -d '{"order_id":"ORD-1042","customer_id":"C-77","amount_cents":4250,"reason":"customer_request"}'
echo
