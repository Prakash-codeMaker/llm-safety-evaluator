import unittest

from tools.check_workflow_action_pins import check_workflow_text


class WorkflowActionPinTests(unittest.TestCase):
    def test_full_commit_sha_is_accepted(self):
        count, violations = check_workflow_text(
            "      uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
        )
        self.assertEqual(count, 1)
        self.assertEqual(violations, [])

    def test_mutable_tag_is_rejected(self):
        count, violations = check_workflow_text("      uses: actions/checkout@v7")
        self.assertEqual(count, 1)
        self.assertEqual(len(violations), 1)
        self.assertIn("full 40-character commit SHA", violations[0])

    def test_local_action_reference_is_accepted(self):
        count, violations = check_workflow_text("      uses: ./.github/actions/check")
        self.assertEqual(count, 0)
        self.assertEqual(violations, [])

    def test_container_action_requires_sha256_digest(self):
        good = "      uses: docker://ghcr.io/example/action@sha256:" + ("a" * 64)
        bad = "      uses: docker://ghcr.io/example/action:latest"
        self.assertEqual(check_workflow_text(good)[1], [])
        self.assertEqual(len(check_workflow_text(bad)[1]), 1)

    def test_dynamic_reference_is_rejected(self):
        count, violations = check_workflow_text(
            "      uses: actions/checkout@\u0024{{ inputs.ref }}"
        )
        self.assertEqual(count, 1)
        self.assertEqual(len(violations), 1)

    def test_comments_are_not_treated_as_action_calls(self):
        count, violations = check_workflow_text(
            "      # uses: actions/checkout@v7\n"
            "      run: echo 'uses: actions/setup-python@v7'"
        )
        self.assertEqual(count, 0)
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
