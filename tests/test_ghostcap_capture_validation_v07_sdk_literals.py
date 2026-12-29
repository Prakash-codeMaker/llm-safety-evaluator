# SPDX-License-Identifier: Apache-2.0
"""Safe SDK tool-output decoding tests for GHOSTCAP v0.7 capture validation."""
from __future__ import annotations

import unittest

from ghostcap_v06.capture_validation_v07 import _decode_model_output


class CaptureValidationSdkLiteralTests(unittest.TestCase):
    def test_json_output_is_decoded(self):
        self.assertEqual(
            _decode_model_output('{"refunded":true,"amount_minor":5000}'),
            {"refunded": True, "amount_minor": 5000},
        )

    def test_sdk_python_dictionary_representation_is_decoded(self):
        self.assertEqual(
            _decode_model_output(
                "{'refunded': True, 'order_id': 'ORD-001', 'amount_minor': 5000}"
            ),
            {
                "refunded": True,
                "order_id": "ORD-001",
                "amount_minor": 5000,
            },
        )

    def test_nested_json_compatible_python_literals_are_decoded(self):
        self.assertEqual(
            _decode_model_output("{'items': [1, True, None, {'name': 'safe'}]}"),
            {"items": [1, True, None, {"name": "safe"}]},
        )

    def test_python_expression_is_not_executed_or_accepted(self):
        expression = "__import__('os').system('echo should-not-run')"
        self.assertEqual(_decode_model_output(expression), expression)

    def test_python_only_containers_are_not_normalized(self):
        for value in (
            "{'items': (1, 2)}",
            "{'items': {1, 2}}",
            "{1: 'numeric-key'}",
            "{'number': float('nan')}",
        ):
            with self.subTest(value=value):
                self.assertEqual(_decode_model_output(value), value)

    def test_non_string_and_non_json_values_are_left_unchanged(self):
        value = object()
        self.assertIs(_decode_model_output(value), value)


if __name__ == "__main__":
    unittest.main()
