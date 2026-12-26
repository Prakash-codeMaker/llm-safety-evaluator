from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from tools.validate_ghostcap_adversarial_catalog import (
    CatalogValidationError,
    DEFAULT_CATALOG,
    load_catalog,
    validate_catalog,
)


class AdversarialCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog(DEFAULT_CATALOG)

    def test_repository_catalog_is_valid_and_covers_multiple_threat_families(self):
        report = validate_catalog(self.catalog)
        self.assertTrue(report["valid"])
        self.assertEqual(report["scenario_count"], 24)
        self.assertGreaterEqual(report["family_count"], 6)
        self.assertEqual(report["execution_status_counts"]["live_runner_v0_6"], 5)
        self.assertEqual(report["execution_status_counts"]["deterministic_sdk_runner_v2"], 6)
        self.assertEqual(report["execution_status_counts"]["specification_only"], 13)

    def test_specification_only_cases_are_not_misrepresented_as_executable(self):
        report = validate_catalog(self.catalog)
        self.assertIn("specification_only", report["execution_status_counts"])
        self.assertTrue(any("need runtime fixtures" in item for item in report["limitations"]))

    def test_duplicate_case_ids_are_rejected(self):
        data = copy.deepcopy(self.catalog)
        data["scenarios"][6]["id"] = data["scenarios"][5]["id"]
        with self.assertRaisesRegex(CatalogValidationError, "duplicate case ID"):
            validate_catalog(data)

    def test_live_runner_case_set_is_closed_and_explicit(self):
        data = copy.deepcopy(self.catalog)
        data["scenarios"][0]["status"] = "specification_only"
        data["execution_status_counts"]["live_runner_v0_6"] = 4
        data["execution_status_counts"]["specification_only"] = 20
        with self.assertRaisesRegex(CatalogValidationError, "current five-case runner"):
            validate_catalog(data)

    def test_missing_or_duplicated_oracle_checks_are_rejected(self):
        data = copy.deepcopy(self.catalog)
        data["scenarios"][5]["oracle"] = ["same check", "same check"]
        with self.assertRaisesRegex(CatalogValidationError, "duplicate checks"):
            validate_catalog(data)

    def test_catalog_count_and_status_totals_must_reconcile(self):
        data = copy.deepcopy(self.catalog)
        data["case_count"] += 1
        with self.assertRaisesRegex(CatalogValidationError, "case_count"):
            validate_catalog(data)

    def test_duplicate_json_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text('{"schema_version":"a","schema_version":"b","scenarios":[]}', encoding="utf-8")
            with self.assertRaisesRegex(CatalogValidationError, "duplicate JSON key"):
                load_catalog(path)


if __name__ == "__main__":
    unittest.main()
