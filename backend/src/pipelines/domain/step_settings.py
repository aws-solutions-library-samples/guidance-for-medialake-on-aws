"""Step settings: the per-step fields outside ``configuration``, and PIPE_037.

A step may give itself a name (``label``), a note, its own retry policy, and a compute
override in the words of its node's compute type, which also carries the step's time
limit. ``site`` is reserved: this release runs every step at home. ``face_overrides`` pins
parameters on the node face.

PIPE_037 refuses a value outside its bounds, with ``field`` the camelCase wire path the
panel puts the error on and ``field_scope`` ``step``. Every bound lives here, not in the
request model, so all of a save's problems are reported together.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from domain.models import StepCompute
from domain.runtime_config import runtime_configuration  # noqa: F401 — re-exported
from domain.validation import ValidationError

from shared_utilities.compute_sizing import (
    FARGATE_CPU_TIERS,
    LAMBDA_TIMEOUT_RANGE,
    STEP_COMPUTE_PROFILES,
)

CODE = "PIPE_037"

LABEL_MAX = 60
NOTE_MAX = 280
MAX_ATTEMPTS = (0, 5)
INTERVAL_SECONDS = (1, 3600)
BACKOFF_RATES = (1.0, 1.5, 2.0, 3.0)
GPU_COUNT = (0, 8)

#: The keys a step may override, per compute type ("StepCompute").
STEP_COMPUTE_KEYS: dict[str, frozenset[str]] = {
    "lambda": frozenset({"profile", "timeout_seconds"}),
    "fargate": frozenset({"vcpu", "memory_mb", "timeout_seconds"}),
    "batch": frozenset({"vcpu", "memory_mb", "gpu", "timeout_seconds"}),
    "agentcore": frozenset({"timeout_seconds"}),
}

#: Wire names of the compute keys, for messages and ``field``.
_WIRE = {
    "profile": "profile",
    "timeout_seconds": "timeoutSeconds",
    "vcpu": "vcpu",
    "memory_mb": "memoryMb",
    "gpu": "gpu",
}

#: Parameter types the canvas never pins (``utils/faceFields.ts``).
_UNPINNABLE = frozenset({"group", "conditional"})

#: Patterns whose steps compile no retrier of their own.
_NO_RETRIER_PATTERNS = frozenset({"eventbridge"})


def _get(mapping: Mapping[str, Any] | None, *names: str) -> Any:
    for name in names:
        if mapping and name in mapping:
            return mapping[name]
    return None


def _error(node: Any, field: str, message: str, **params: str | int) -> ValidationError:
    return ValidationError(
        CODE,
        f"'{node.alias}': {message}",
        instance_id=node.instance_id,
        field=field,
        field_scope="step",
        params={"alias": str(node.alias), "field": field, **params},
    )


def _in(value: Any, bounds: tuple[int, int]) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and bounds[0] <= value <= bounds[1]
    )


def _fargate_pair_ok(vcpu: Any, memory_mb: Any) -> bool:
    if not isinstance(vcpu, (int, float)) or not isinstance(memory_mb, int):
        return False
    units = round(float(vcpu) * 1024)
    return any(
        u == units and low <= memory_mb <= high and memory_mb % 1024 == 0
        for u, low, high in FARGATE_CPU_TIERS
    )


def _check_compute(
    node: Any, compute: StepCompute, definition: Mapping[str, Any] | None
) -> list[ValidationError]:
    node_compute = _get(definition, "compute")
    node_type = _get(node_compute, "type") if isinstance(node_compute, Mapping) else None
    if definition is not None and node_type is None:
        return [_error(node, "compute", "this step runs no node code, so it has no compute to set")]
    if node_type is not None and compute.type != node_type:
        return [
            _error(
                node,
                "compute.type",
                f"compute type '{compute.type}' does not match the node's '{node_type}'",
                type=str(compute.type),
                expected=str(node_type),
            )
        ]
    allowed = STEP_COMPUTE_KEYS.get(compute.type)
    if allowed is None:
        return [_error(node, "compute.type", f"compute type '{compute.type}' is unknown")]
    errors = [
        _error(node, f"compute.{_WIRE[k]}", f"a {compute.type} step cannot set {_WIRE[k]}")
        for k in compute.set_keys()
        if k not in allowed
    ]
    if compute.profile is not None and compute.profile not in STEP_COMPUTE_PROFILES:
        errors.append(
            _error(
                node,
                "compute.profile",
                f"profile '{compute.profile}' is not one of {', '.join(STEP_COMPUTE_PROFILES)}",
            )
        )
    if compute.timeout_seconds is not None:
        pattern = str(_get(definition, "execution_pattern", "executionPattern") or "")
        # A Lambda handler runs at most 900 s; a task-token step's deadline is the
        # callback's, which may be longer.
        bounds = LAMBDA_TIMEOUT_RANGE if pattern == "lambda" else (1, 365 * 24 * 3600)
        if not _in(compute.timeout_seconds, bounds):
            errors.append(
                _error(
                    node,
                    "compute.timeoutSeconds",
                    f"Timeout must be {bounds[0]} to {bounds[1]} seconds",
                    min=bounds[0],
                    max=bounds[1],
                )
            )
    if compute.type == "fargate" and (compute.vcpu is not None or compute.memory_mb is not None):
        vcpu = compute.vcpu
        memory = compute.memory_mb
        if vcpu is None or memory is None or not _fargate_pair_ok(vcpu, memory):
            errors.append(
                _error(
                    node,
                    "compute.vcpu",
                    "vCPU and memory must be a valid Fargate size, set together",
                )
            )
    if compute.type == "batch" and compute.gpu is not None:
        count = compute.gpu.get("count") if isinstance(compute.gpu, dict) else None
        if set(compute.gpu) - {"count"} or not _in(count, GPU_COUNT):
            errors.append(
                _error(node, "compute.gpu", f"GPU count must be {GPU_COUNT[0]} to {GPU_COUNT[1]}")
            )
    return errors


def _check_retry(node: Any, definition: Mapping[str, Any] | None) -> list[ValidationError]:
    policy = node.retry_policy
    if policy is None:
        return []
    set_fields = [
        f
        for f in ("max_attempts", "interval_seconds", "backoff_rate")
        if getattr(policy, f) is not None
    ]
    if not set_fields:
        return []
    pattern = str(_get(definition, "execution_pattern", "executionPattern") or "")
    category = str(_get(definition, "category") or "")
    if pattern in _NO_RETRIER_PATTERNS or category in ("trigger", "triggers"):
        return [_error(node, "retryPolicy", "this step is not retried: it runs no node code")]
    errors: list[ValidationError] = []
    if policy.max_attempts is not None and not _in(policy.max_attempts, MAX_ATTEMPTS):
        errors.append(
            _error(
                node,
                "retryPolicy.maxAttempts",
                f"Retries must be {MAX_ATTEMPTS[0]} to {MAX_ATTEMPTS[1]}",
                min=MAX_ATTEMPTS[0],
                max=MAX_ATTEMPTS[1],
            )
        )
    if policy.interval_seconds is not None and not _in(policy.interval_seconds, INTERVAL_SECONDS):
        errors.append(
            _error(
                node,
                "retryPolicy.intervalSeconds",
                f"The first wait must be {INTERVAL_SECONDS[0]} to {INTERVAL_SECONDS[1]} seconds",
                min=INTERVAL_SECONDS[0],
                max=INTERVAL_SECONDS[1],
            )
        )
    if policy.backoff_rate is not None and float(policy.backoff_rate) not in BACKOFF_RATES:
        errors.append(
            _error(
                node,
                "retryPolicy.backoffRate",
                "The wait multiplier must be 1, 1.5, 2 or 3",
            )
        )
    return errors


def _check_face(node: Any, definition: Mapping[str, Any] | None) -> list[ValidationError]:
    overrides = node.face_overrides
    if not overrides or definition is None:
        return []
    pinnable = {
        str(p.get("name"))
        for p in _get(definition, "parameters") or []
        if isinstance(p, Mapping)
        and p.get("type") not in _UNPINNABLE
        and _get(p, "input_mode", "inputMode") in (None, "config", "either")
    }
    bad = sorted(k for k, v in overrides.items() if k not in pinnable or not isinstance(v, bool))
    if not bad:
        return []
    return [
        _error(
            node,
            "faceOverrides",
            f"cannot pin {', '.join(repr(b) for b in bad)} on the node: not a pinnable parameter",
            names=", ".join(bad),
        )
    ]


def validate_step_settings(
    nodes: Iterable[Any], node_definitions: Mapping[str, Mapping[str, Any]]
) -> list[ValidationError]:
    """PIPE_037 errors for every step setting outside its bounds."""
    errors: list[ValidationError] = []
    for node in nodes:
        definition = node_definitions.get(node.node_type)
        label = getattr(node, "label", None)
        if label is not None and not 1 <= len(label.strip()) <= LABEL_MAX:
            errors.append(
                _error(
                    node,
                    "label",
                    f"the step name must be 1 to {LABEL_MAX} characters",
                    max=LABEL_MAX,
                )
            )
        note = getattr(node, "note", None)
        if note is not None and len(note) > NOTE_MAX:
            errors.append(
                _error(
                    node, "note", f"the note must be at most {NOTE_MAX} characters", max=NOTE_MAX
                )
            )
        site = getattr(node, "site", None)
        if site not in (None, "home"):
            errors.append(_error(node, "site", "site placement is not available yet"))
        errors.extend(_check_retry(node, definition))
        compute = getattr(node, "compute", None)
        if compute is not None:
            errors.extend(_check_compute(node, compute, definition))
        errors.extend(_check_face(node, definition))
    return errors
