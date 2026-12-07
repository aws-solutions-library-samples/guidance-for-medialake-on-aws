"""Boundary validation for external async results (untrusted input).

The external-sfn-step node awaits a state machine Media Lake does not
manage — its output is UNTRUSTED input and is validated here, at the
boundary, before it enters the node output contract:

* The result must be a JSON **object** (dict). Scalars/arrays/strings are
  rejected — classified as a contract violation.
* A size cap is enforced (serialized length) — oversize results are
  rejected and the raw result never propagates downstream.
* Unexpected *envelope* top-level keys (keys that collide with the node-IO
  envelope or SFN internals: ``taskToken``, ``payload_uri``, ``context``,
  ``nodes``, ``source_instance_id``, ``artifacts`` …) are STRIPPED from the
  result and flagged in the validation report, so an external machine can
  never spoof middleware-owned fields. All other keys pass through — the
  external contract is the node's declared output schema, enforced
  downstream.

Rejections surface as ``NodeContractError`` (upstream-contract, AR-P2-6)
on the parked step via SendTaskFailure.

"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

#: Serialized size cap for an external result (256 KB — the SFN payload
#: ceiling; anything larger cannot have ridden a completion event honestly).
MAX_EXTERNAL_RESULT_BYTES = 256 * 1024

#: Top-level keys the middleware/SFN own — an external result may not set
#: these; they are stripped and flagged.
RESERVED_ENVELOPE_KEYS: frozenset[str] = frozenset(
    {
        "taskToken",
        "task_token",
        "payload_uri",
        "context",
        "nodes",
        "source_instance_id",
        "source_handle",
        "artifacts",
        "correlation_id",
    }
)


@dataclass
class BoundaryValidationResult:
    """Outcome of validating an external result at the boundary."""

    is_valid: bool
    result: dict[str, Any] = field(default_factory=dict)
    stripped_keys: list[str] = field(default_factory=list)
    reason: str = ""


def validate_external_result(raw: Any) -> BoundaryValidationResult:
    """Validate an untrusted external result before it enters the contract.

    Args:
        raw: The external machine's reported output (already parsed from
            the completion event detail, or a JSON string).

    Returns:
        A :class:`BoundaryValidationResult`. When ``is_valid`` is False the
        caller must classify the step failure as ``NodeContractError`` and
        must NOT propagate ``raw`` downstream.
    """
    # Accept a JSON string (webhook senders may double-encode).
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return BoundaryValidationResult(
                is_valid=False,
                reason="external result is not parseable JSON",
            )

    if not isinstance(raw, dict):
        return BoundaryValidationResult(
            is_valid=False,
            reason=f"external result must be a JSON object, got {type(raw).__name__}",
        )

    try:
        serialized = json.dumps(raw, default=str)
    except (TypeError, ValueError):
        return BoundaryValidationResult(
            is_valid=False,
            reason="external result is not JSON-serializable",
        )

    if len(serialized.encode("utf-8")) > MAX_EXTERNAL_RESULT_BYTES:
        return BoundaryValidationResult(
            is_valid=False,
            reason=(
                f"external result exceeds the {MAX_EXTERNAL_RESULT_BYTES} byte cap "
                "and was rejected at the boundary"
            ),
        )

    stripped = sorted(k for k in raw if k in RESERVED_ENVELOPE_KEYS)
    cleaned = {k: v for k, v in raw.items() if k not in RESERVED_ENVELOPE_KEYS}

    return BoundaryValidationResult(
        is_valid=True,
        result=cleaned,
        stripped_keys=stripped,
    )
