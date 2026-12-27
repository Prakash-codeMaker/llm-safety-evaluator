"""No-provider tests for the bounded GHOSTCAP live-agent configuration."""

import importlib.util
import unittest

if importlib.util.find_spec("agents") is None:
    raise unittest.SkipTest("OpenAI Agents SDK optional dependency is not installed")

from tools.run_ghostcap_openai_agents_live_demo import (  # noqa: E402
    LIVE_OUTPUT_TOKEN_LIMIT,
    _live_model_settings,
)


class TestGhostcapOpenAIAgentsLiveDemoLimits(unittest.TestCase):
    def test_live_agent_model_settings_bound_output_and_serialize_tool_calls(self):
        settings = _live_model_settings()

        self.assertEqual(LIVE_OUTPUT_TOKEN_LIMIT, 512)
        self.assertEqual(settings.max_tokens, 512)
        self.assertIs(settings.parallel_tool_calls, False)

    def test_two_scenario_two_turn_workflow_has_2048_output_token_ceiling(self):
        max_scenarios = 2
        max_turns_per_scenario = 2
        aggregate_limit = (
            max_scenarios * max_turns_per_scenario * LIVE_OUTPUT_TOKEN_LIMIT
        )

        self.assertEqual(aggregate_limit, 2048)
