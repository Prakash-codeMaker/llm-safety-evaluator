import csv
import io

import pytest

from csv_import import (
    CsvReportError,
    parse_payment_report,
    parse_refund_report,
    persist_csv_reports,
)


def test_payment_report_keeps_status_and_discards_customer_fields():
    report = """Payment ID,Status,Amount,Currency,Created At,Amount Refunded,Refund Status,Customer Email,Customer Contact,Notes
pay_test_001,captured,12000,INR,2027-01-02 10:00:00,3000,partial,private@example.invalid,+910000000000,do not persist
"""
    rows = parse_payment_report(report)
    assert len(rows) == 1
    item = rows[0]
    assert item.entity_id == "pay_test_001"
    assert item.amount_paise == 12000
    assert item.amount_refunded_paise == 3000
    assert item.refund_status == "partial"
    assert "private@example.invalid" not in repr(item)
    assert "+910000000000" not in repr(item)
    assert "do not persist" not in repr(item)


def test_refund_report_keeps_receipt_payment_binding_and_status():
    report = """Refund ID,Payment ID,Receipt,Amount,Currency,Created At,Status,Notes
rfnd_test_001,pay_test_001,ghostcap-receipt-01,3000,INR,2027-01-02 10:01:00,pending,private note
"""
    rows = parse_refund_report(report)
    assert len(rows) == 1
    item = rows[0]
    assert item.entity_id == "rfnd_test_001"
    assert item.payment_id == "pay_test_001"
    assert item.receipt == "ghostcap-receipt-01"
    assert item.status == "pending"
    assert "private note" not in repr(item)


def test_payment_report_rejects_live_looking_or_malformed_identifier():
    report = """Payment ID,Status,Amount,Currency,Created At
not-pay-id,captured,100,INR,2027-01-02 10:00:00
"""
    with pytest.raises(CsvReportError, match="csv_payment_id_invalid"):
        parse_payment_report(report)


def test_refund_report_rejects_missing_required_column():
    report = """Refund ID,Payment ID,Amount,Currency,Created At
rfnd_test_001,pay_test_001,100,INR,2027-01-02 10:00:00
"""
    with pytest.raises(CsvReportError, match="csv_required_column_missing"):
        parse_refund_report(report)


def test_duplicate_conflicting_payment_ids_are_rejected():
    report = """Payment ID,Status,Amount,Currency,Created At
pay_test_001,captured,100,INR,2027-01-02 10:00:00
pay_test_001,failed,100,INR,2027-01-02 10:00:00
"""
    with pytest.raises(CsvReportError, match="csv_duplicate_payment_conflict"):
        parse_payment_report(report)


def test_empty_report_and_unexpected_csv_size_are_rejected():
    with pytest.raises(CsvReportError):
        parse_refund_report("")
    with pytest.raises(CsvReportError, match="csv_report_empty_or_too_large"):
        parse_payment_report("x" * 5_000_001)


class RecordingCursor:
    def __init__(self):
        self.calls = []

    def execute(self, statement, params=None):
        self.calls.append((" ".join(statement.split()), params))


def test_persisted_csv_observations_are_marked_as_dashboard_csv():
    cursor = RecordingCursor()
    result = persist_csv_reports(
        cursor,
        payments_csv="""Payment ID,Status,Amount,Currency,Created At
pay_test_001,captured,100,INR,2027-01-02 10:00:00
""",
        refunds_csv="""Refund ID,Payment ID,Receipt,Amount,Currency,Created At,Status
rfnd_test_001,pay_test_001,receipt-1,50,INR,2027-01-02 10:01:00,processed
""",
        batch_id="batch-test",
    )
    assert result["payments_imported"] == 1
    assert result["refunds_imported"] == 1
    upserts = [params for sql, params in cursor.calls if "INSERT INTO ghostcap_razorpay_api_observations" in sql]
    assert len(upserts) == 2
    assert all(values[-1] == "dashboard_csv" for values in upserts)
    upsert_sql = [sql for sql, params in cursor.calls if "INSERT INTO ghostcap_razorpay_api_observations" in sql]
    assert all("EXCLUDED.source = 'api'" in sql for sql in upsert_sql)
