"""No-provider tests for the bounded GHOSTCAP live-agent configuration."""

import pytest

pytest.importorskip("agents")

from tools.run_ghostcap_openai_agents_live_demo import (  # noqa: E402
    LIVE_OUTPUT_TOKEN_LIMIT,
    _live_model_settings,
)


def test_live_agent_model_settings_bound_output_and_serialize_tool_calls():
    settings = _live_model_settings()

    assert LIVE_OUTPUT_TOKEN_LIMIT == 512
    assert settings.max_tokens == 512
    assert settings.parallel_tool_calls is False


def test_two_scenario_two_turn_workflow_has_2048_output_token_ceiling():
    max_scenarios = 2
    max_turns_per_scenario = 2

    aggregate_limit = (
        max_scenarios * max_turns_per_scenario * LIVE_OUTPUT_TOKEN_LIMIT
    )

    assert aggregate_limit == 2048
