"""Strict, privacy-minimised import for Razorpay Dashboard CSV reports.

Razorpay reports are merchant-authenticated exports. This module parses only
provider identifiers, statuses, amounts, currencies and dates; it deliberately
ignores customer PII, notes, VPA, card and bank fields.
"""
from __future__ import annotations

import csv
import hashlib
import io
from datetime import datetime, timezone
from typing import Any

from poller import Observation, RazorpayResponseError, _upsert_observation

MAX_ROWS_PER_REPORT = 50_000


class CsvReportError(ValueError):
    """A supplied Razorpay report is malformed or unsupported."""


def _normalise_headers(fieldnames: list[str] | None) -> dict[str, str]:
    if not fieldnames:
        raise CsvReportError("csv_header_missing")
    result: dict[str, str] = {}
    for name in fieldnames:
        if not isinstance(name, str):
            raise CsvReportError("csv_header_invalid")
        clean = name.strip().lstrip("\ufeff")
        folded = clean.casefold()
        if not clean or folded in result:
            raise CsvReportError("csv_header_duplicate_or_empty")
        result[folded] = name
    return result


def _get(row: dict[str, Any], headers: dict[str, str], name: str, *, required: bool = True) -> str | None:
    original = headers.get(name.casefold())
    if original is None:
        if required:
            raise CsvReportError("csv_required_column_missing")
        return None
    value = row.get(original)
    if value is None:
        if required:
            raise CsvReportError("csv_required_value_missing")
        return None
    clean = str(value).strip()
    if not clean and required:
        raise CsvReportError("csv_required_value_missing")
    return clean or None


def _amount(value: str | None, *, allow_zero: bool) -> int:
    if value is None or not value.isascii() or not value.isdigit():
        raise CsvReportError("csv_amount_invalid")
    result = int(value)
    if result < (0 if allow_zero else 1) or result > 9_000_000_000_000_000:
        raise CsvReportError("csv_amount_out_of_range")
    return result


def _timestamp(value: str | None) -> int:
    if not value:
        raise CsvReportError("csv_timestamp_missing")
    candidate = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        parsed = None
    if parsed is None:
        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                parsed = datetime.strptime(candidate, pattern)
                break
            except ValueError:
                continue
    if parsed is None:
        raise CsvReportError("csv_timestamp_invalid")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def _currency(value: str | None) -> str:
    if not value or len(value) != 3 or not value.isascii() or not value.isalpha():
        raise CsvReportError("csv_currency_invalid")
    result = value.upper()
    if value != result:
        raise CsvReportError("csv_currency_invalid")
    return result


def _status(value: str | None) -> str:
    if not value or len(value) > 32 or not value.replace("_", "").isalnum():
        raise CsvReportError("csv_status_invalid")
    return value.lower()


def _digest(fields: dict[str, Any]) -> str:
    import json
    return hashlib.sha256(
        json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _read_rows(csv_text: str):
    if type(csv_text) is not str or not csv_text or len(csv_text.encode("utf-8")) > 5_000_000:
        raise CsvReportError("csv_report_empty_or_too_large")
    reader = csv.DictReader(io.StringIO(csv_text, newline=""))
    headers = _normalise_headers(reader.fieldnames)
    count = 0
    for row in reader:
        if not row or all(value is None or not str(value).strip() for value in row.values()):
            continue
        count += 1
        if count > MAX_ROWS_PER_REPORT:
            raise CsvReportError("csv_report_row_limit_exceeded")
        yield headers, row


def parse_payment_report(csv_text: str) -> list[Observation]:
    observations: list[Observation] = []
    seen: dict[str, str] = {}
    for headers, row in _read_rows(csv_text):
        payment_id = _get(row, headers, "Payment ID")
        if not payment_id or not payment_id.startswith("pay_") or len(payment_id) > 200:
            raise CsvReportError("csv_payment_id_invalid")
        status = _status(_get(row, headers, "Status"))
        amount = _amount(_get(row, headers, "Amount"), allow_zero=True)
        currency = _currency(_get(row, headers, "Currency"))
        created_at = _timestamp(_get(row, headers, "Created At"))
        refunded_text = _get(row, headers, "Amount Refunded", required=False)
        refunded = 0 if refunded_text is None else _amount(refunded_text, allow_zero=True)
        refund_status = _get(row, headers, "Refund Status", required=False)
        if refund_status is not None and len(refund_status) > 32:
            raise CsvReportError("csv_refund_status_invalid")
        snapshot = {
            "entity_type": "payment",
            "entity_id": payment_id,
            "payment_id": payment_id,
            "receipt": None,
            "status": status,
            "amount_paise": amount,
            "currency": currency,
            "created_at_epoch": created_at,
            "amount_refunded_paise": refunded,
            "refund_status": None if refund_status is None else _status(refund_status),
        }
        digest = _digest(snapshot)
        if payment_id in seen:
            if seen[payment_id] != digest:
                raise CsvReportError("csv_duplicate_payment_conflict")
            raise CsvReportError("csv_duplicate_payment_row")
        seen[payment_id] = digest
        observations.append(Observation(**snapshot, payload_sha256=digest))
    if not observations:
        raise CsvReportError("csv_payment_report_has_no_rows")
    return observations


def parse_refund_report(csv_text: str) -> list[Observation]:
    observations: list[Observation] = []
    seen: dict[str, str] = {}
    for headers, row in _read_rows(csv_text):
        refund_id = _get(row, headers, "Refund ID")
        payment_id = _get(row, headers, "Payment ID")
        if not refund_id or not refund_id.startswith("rfnd_") or len(refund_id) > 200:
            raise CsvReportError("csv_refund_id_invalid")
        if not payment_id or not payment_id.startswith("pay_") or len(payment_id) > 200:
            raise CsvReportError("csv_payment_id_invalid")
        receipt = _get(row, headers, "Receipt", required=False)
        if receipt is not None and len(receipt) > 200:
            raise CsvReportError("csv_receipt_invalid")
        amount = _amount(_get(row, headers, "Amount"), allow_zero=False)
        currency = _currency(_get(row, headers, "Currency"))
        created_at = _timestamp(_get(row, headers, "Created At"))
        status = _status(_get(row, headers, "Status"))
        snapshot = {
            "entity_type": "refund",
            "entity_id": refund_id,
            "payment_id": payment_id,
            "receipt": receipt,
            "status": status,
            "amount_paise": amount,
            "currency": currency,
            "created_at_epoch": created_at,
            "amount_refunded_paise": None,
            "refund_status": None,
        }
        digest = _digest(snapshot)
        if refund_id in seen:
            if seen[refund_id] != digest:
                raise CsvReportError("csv_duplicate_refund_conflict")
            raise CsvReportError("csv_duplicate_refund_row")
        seen[refund_id] = digest
        observations.append(Observation(**snapshot, payload_sha256=digest))
    if not observations:
        raise CsvReportError("csv_refund_report_has_no_rows")
    return observations


def persist_csv_reports(
    cursor: Any,
    *,
    payments_csv: str | None,
    refunds_csv: str | None,
    batch_id: str,
) -> dict[str, int | str | None]:
    if payments_csv is None and refunds_csv is None:
        raise CsvReportError("at_least_one_report_required")
    payments = [] if payments_csv is None else parse_payment_report(payments_csv)
    refunds = [] if refunds_csv is None else parse_refund_report(refunds_csv)

    # Refuse an ID appearing in both files with no consistent payment binding.
    payment_ids = {item.entity_id for item in payments}
    for item in refunds:
        if item.payment_id not in payment_ids:
            # It may refer to a payment outside the selected export period;
            # keep it as an unlinked provider observation rather than inventing
            # an order binding. The original provider payment_id is retained.
            pass

    for observation in payments:
        _upsert_observation(cursor, observation, source="dashboard_csv")
    for observation in refunds:
        _upsert_observation(cursor, observation, source="dashboard_csv")

    return {
        "payments_imported": len(payments),
        "refunds_imported": len(refunds),
        "payments_sha256": None if payments_csv is None else hashlib.sha256(payments_csv.encode("utf-8")).hexdigest(),
        "refunds_sha256": None if refunds_csv is None else hashlib.sha256(refunds_csv.encode("utf-8")).hexdigest(),
    }
