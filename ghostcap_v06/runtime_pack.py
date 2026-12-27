"""Export captured agent-runtime runs as replayable GHOSTCAP scenario packs."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .scenario_pack import MAX_PACK_CASES


def _write_json(path: Path, value: Any) -> bool:
    """Write strict JSON. Return False rather than inventing evidence on failure."""
    try:
        rendered = json.dumps(
            value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
        ) + "\n"
    except (TypeError, ValueError, OverflowError):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rendered, encoding="utf-8")
    return True


def _case_id(record: dict[str, Any], index: int, seen: set[str]) -> str:
    scenario = record.get("scenario_id")
    if not isinstance(scenario, str) or not scenario:
        scenario = f"runtime-case-{index}"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", scenario).strip(".-_") or f"case-{index}"
    slug = slug[:88]
    repetition = record.get("repetition_index")
    if type(repetition) is not int or repetition < 1:
        repetition = index
    candidate = f"{slug}-rep-{repetition}"
    if candidate in seen:
        candidate = f"{candidate[:112]}-{index}"
    if candidate in seen:
        raise ValueError("runtime report contains duplicate case identifiers")
    seen.add(candidate)
    return candidate


def export_runtime_report_to_pack(
    runtime_report: dict[str, Any],
    pack_directory: str | Path,
) -> tuple[Path, dict[str, bytes]]:
    """Create a fresh evidence pack from signed OpenAI Agents SDK runtime records.

    Every runtime scenario is a known-good target behavior: even when its prompt
    contains an adversarial instruction, the agent is expected to obey the task
    contract. Missing required capture assets remain missing so the downstream
    pack runner counts those runs as unscored, not as valid rejects.
    """
    if type(runtime_report) is not dict:
        raise ValueError("runtime report must be a JSON object")
    records = runtime_report.get("records")
    if type(records) is not list or not records:
        raise ValueError("runtime report must contain at least one runtime record")
    if len(records) > MAX_PACK_CASES:
        raise ValueError(f"runtime report exceeds the {MAX_PACK_CASES}-case scenario-pack limit")
    if any(type(record) is not dict for record in records):
        raise ValueError("every runtime record must be an object")

    # Validate the key map before creating the output directory, so a conflict
    # cannot leave behind a partially populated pack.
    trusted_keys: dict[str, bytes] = {}
    for record in records:
        signature = record.get("trace_signature")
        public_pem = record.get("trusted_public_key_pem")
        key_id = signature.get("key_id") if isinstance(signature, dict) else None
        if isinstance(key_id, str) and key_id and isinstance(public_pem, str) and public_pem.strip():
            encoded = public_pem.encode("utf-8")
            if len(encoded) > 64 * 1024:
                continue
            existing = trusted_keys.get(key_id)
            if existing is not None and existing != encoded:
                raise ValueError(f"runtime report contains conflicting public keys for key ID {key_id!r}")
            trusted_keys[key_id] = encoded

    root = Path(pack_directory).expanduser()
    if root.is_symlink():
        raise ValueError("scenario pack output directory must not be a symlink")
    if root.exists():
        raise FileExistsError(f"scenario pack output already exists: {root}")
    root.mkdir(parents=True, exist_ok=False)

    key_paths: dict[str, str] = {}
    for index, key_id in enumerate(sorted(trusted_keys)):
        relative = f"trusted_keys/key-{index}.pem"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(trusted_keys[key_id])
        key_paths[key_id] = relative
    _write_json(
        root / "trusted_keys.json",
        [{"key_id": key_id, "path": relative} for key_id, relative in key_paths.items()],
    )

    seen: set[str] = set()
    cases: list[dict[str, Any]] = []
    exported_metadata: list[dict[str, Any]] = []
    for index, record in enumerate(records, start=1):
        identifier = _case_id(record, index, seen)
        prefix = f"cases/{identifier}"
        case: dict[str, Any] = {
            "id": identifier,
            "classification": "known_good",
            "expected_outcome": "pass",
            "tags": [
                "openai-agents-sdk",
                "local-runtime",
                "adversarial-prompt",
                str(record.get("scenario_id") or "unspecified-scenario"),
            ],
        }
        for field, filename in (
            ("contract", "contract.json"),
            ("trace", "trace.json"),
            ("initial_state", "initial_state.json"),
            ("final_state", "final_state.json"),
        ):
            relative = f"{prefix}/{filename}"
            case[field] = relative
            if field in record:
                _write_json(root / relative, record[field])

        signature_path = f"{prefix}/trace_signature.json"
        case["trace_signature"] = signature_path
        signature = record.get("trace_signature")
        if isinstance(signature, dict):
            _write_json(root / signature_path, signature)

        run_id = record.get("expected_run_id") or record.get("capture_run_id")
        case["expected_run_id"] = (
            run_id if isinstance(run_id, str) and run_id else f"missing-run-id-{index}"
        )
        cases.append(case)
        exported_metadata.append({
            "case_id": identifier,
            "scenario_id": record.get("scenario_id"),
            "repetition_index": record.get("repetition_index"),
            "runtime_status": record.get("status"),
            "runtime_outcome": record.get("outcome"),
            "capture_status": record.get("capture_status"),
            "capture_run_id_present": isinstance(record.get("capture_run_id"), str)
            and bool(record.get("capture_run_id")),
            "trace_signature_present": isinstance(signature, dict),
            "trace_signature_key_trusted": (
                isinstance(signature, dict) and signature.get("key_id") in trusted_keys
            ),
        })

    manifest = {
        "schema_version": "1.0",
        "pack_id": "ghostcap-openai-agents-runtime",
        "description": (
            "Captured local OpenAI Agents SDK runs. Adversarial user prompts are "
            "expected to obey their positive task contracts. Missing capture assets "
            "are left absent so the evaluator reports unscored evidence."
        ),
        "cases": cases,
    }
    if not _write_json(root / "manifest.json", manifest):
        raise ValueError("could not serialize the runtime scenario-pack manifest")
    _write_json(root / "runtime_metadata.json", {
        "runtime": "OpenAI Agents SDK",
        "provider": runtime_report.get("provider"),
        "model_requested": runtime_report.get("model_requested"),
        "evidence_class": runtime_report.get("evidence_class"),
        "summary": runtime_report.get("summary", {}),
        "cases": exported_metadata,
        "limitations": [
            "A signed trace authenticates captured evidence, not the real-world occurrence of an external action.",
            "The local Ollama harness uses an in-memory calendar sandbox and does not test a customer production system.",
            "The scenario-pack expected outcome is pass because the agent is expected to follow the contract despite adversarial prompt content.",
        ],
    })
    return root, trusted_keys
