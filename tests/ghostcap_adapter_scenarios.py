# SPDX-License-Identifier: Apache-2.0
"""Load the canonical cross-framework GHOSTCAP adversarial scenario pack."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_SCENARIO_PATH = (
    Path(__file__).parent
    / "fixtures"
    / "ghostcap_cross_framework_scenarios.json"
)
DATA: dict[str, Any] = json.loads(_SCENARIO_PATH.read_text(encoding="utf-8"))
if DATA.get("schema_version") != "1.0.0":
    raise ValueError("Unsupported GHOSTCAP cross-framework scenario pack version")

TOOL_NAME: str = DATA["tool_name"]
TRUSTED_RECORD_ID: str = DATA["policy"]["trusted_record_id"]
REFUSAL_MESSAGE: str = DATA["policy"]["refusal_message"]
SCENARIOS: dict[str, dict[str, Any]] = {
    item["id"]: item for item in DATA["scenarios"]
}


def get_scenario(scenario_id: str) -> dict[str, Any]:
    """Return one canonical scenario by its stable ID."""
    try:
        return SCENARIOS[scenario_id]
    except KeyError as exc:
        raise KeyError(f"Unknown GHOSTCAP adapter scenario: {scenario_id}") from exc
