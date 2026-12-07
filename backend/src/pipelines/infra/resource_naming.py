"""Deterministic resource name generation for per-pipeline AWS resources.

This module produces AWS resource names for the resources that the Deploy
Lambda creates per pipeline (Lambda functions, IAM roles and policies, Step
Functions state machines, EventBridge rules, SQS queues, and EventBridge
Scheduler schedules). Names follow the pattern::

    {prefix}-{env}-{type_abbrev}-{pipeline_short_id}-{instance_short_id}

When ``instance_id`` is ``None`` (per-pipeline resources such as the SFN
state machine, pipeline IAM role, or per-pipeline SQS queue) the trailing
``-{instance_short_id}`` segment is omitted, yielding::

    {prefix}-{env}-{type_abbrev}-{pipeline_short_id}

Type abbreviations match the naming convention:

======  =================================  ============
abbrev  resource type                      AWS max len
======  =================================  ============
fn      Lambda function                    64
role    IAM role                           64
pol     IAM policy                         128
sfn     Step Functions state machine       80
rule    EventBridge rule                   64
q       SQS queue                          80
sched   EventBridge Scheduler schedule     64
======  =================================  ============

The function is *pure* (no clocks, no randomness, no I/O). When the raw
``pipeline_id`` or ``instance_id`` would cause the final name to exceed the
AWS length limit for the requested resource type, both IDs are replaced by a
deterministic SHA-256 hex prefix sized to fit the available budget. The same
hashing is applied when an ID contains characters outside
``[A-Za-z0-9_-]`` (the safe subset accepted by every AWS resource type in
the table above), guaranteeing that the produced name is always accepted by
AWS.


**Note:** This utility supersedes the legacy
``PipelinesService.ResourceNaming`` helpers in ``infra/constants.py``
(``pipeline_sfn_name``, ``pipeline_lambda_name``, ``pipeline_role_name``,
etc.). Those helpers use an older naming scheme (e.g. ``pipeline``/``pipe``
instead of the compact type abbreviations used here) and remain in place
because other code still depends on them; migration is handled by later
tasks in the pipeline-system-implementation spec.
"""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from typing import Final

__all__ = [
    "AWS_MAX_LENGTHS",
    "AWS_NAME_LIMITS",
    "ResourceType",
    "generate_resource_name",
]


class ResourceType(StrEnum):
    """Stable abbreviations for the per-pipeline AWS resource types."""

    LAMBDA = "fn"
    ROLE = "role"
    POLICY = "pol"
    STATE_MACHINE = "sfn"
    EVENT_RULE = "rule"
    QUEUE = "q"
    SCHEDULER = "sched"


#: Maximum name length accepted by AWS for each resource type (keyed by the
#: ``ResourceType`` enum).
AWS_MAX_LENGTHS: Final[dict[ResourceType, int]] = {
    ResourceType.LAMBDA: 64,
    ResourceType.ROLE: 64,
    ResourceType.POLICY: 128,
    ResourceType.STATE_MACHINE: 80,
    ResourceType.EVENT_RULE: 64,
    ResourceType.QUEUE: 80,
    ResourceType.SCHEDULER: 64,
}

#: String-keyed alias of :data:`AWS_MAX_LENGTHS` for callers that pass the
#: bare abbreviation (``"fn"``, ``"role"``, …) rather than a ``ResourceType``
#: enum member. Kept in lock-step with ``AWS_MAX_LENGTHS``.
AWS_NAME_LIMITS: Final[dict[str, int]] = {rt.value: limit for rt, limit in AWS_MAX_LENGTHS.items()}


#: Characters permitted in an ID without hashing. This is the intersection of
#: the character sets that are safe for every AWS resource type above; any
#: character outside this set triggers hashing.
_SAFE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]+$")

#: Minimum number of hex characters to keep after hashing. Eight hex digits
#: provide ~4 billion possible values, which is sufficient collision safety
#: when paired with a second independent short id.
_MIN_HASH_PREFIX: Final[int] = 8

#: Absolute floor on hash prefix length. The design document allows
#: shrinking to this many hex characters when a very tight budget requires
#: it. Six hex digits still give ~16.7M buckets — collisions remain
#: astronomically unlikely at realistic pipeline/node counts.
_HASH_FLOOR: Final[int] = 6


def _sha_prefix(value: str, length: int) -> str:
    """Return the first ``length`` hex characters of SHA-256 of ``value``."""
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return digest[:length]


def _needs_hash(raw_id: str, budget: int) -> bool:
    """Decide whether ``raw_id`` must be hashed to fit within ``budget``."""
    if len(raw_id) > budget:
        return True
    return _SAFE_ID_PATTERN.match(raw_id) is None


def _encode_id(raw_id: str, budget: int) -> str:
    """Return a deterministic representation of ``raw_id`` fitting ``budget``.

    When the raw ID already fits the budget and uses only safe characters it
    is returned unchanged. Otherwise a SHA-256 hex prefix is returned sized
    to the available budget (clamped to at least ``_MIN_HASH_PREFIX`` bytes
    where possible, and never below ``_HASH_FLOOR``).
    """
    if budget <= 0:
        # Should be unreachable given the invariants enforced by the caller;
        # produce a single-character digest rather than raising so tests can
        # exercise the edge case cheaply.
        return _sha_prefix(raw_id, 1)
    if not _needs_hash(raw_id, budget):
        return raw_id
    # Prefer _MIN_HASH_PREFIX hex chars; if the budget is smaller, shrink
    # toward _HASH_FLOOR; if even _HASH_FLOOR doesn't fit, use whatever the
    # budget allows (clamped to ≥ 1).
    target = min(_MIN_HASH_PREFIX, budget)
    hash_len = max(target, min(_HASH_FLOOR, budget))
    hash_len = min(hash_len, budget)
    return _sha_prefix(raw_id, max(hash_len, 1))


def _coerce_resource_type(resource_type: ResourceType | str) -> ResourceType:
    """Validate and normalise ``resource_type`` to a :class:`ResourceType`.

    Raises:
        ValueError: If ``resource_type`` is not one of the seven known
            abbreviations.
    """
    if isinstance(resource_type, ResourceType):
        return resource_type
    try:
        return ResourceType(resource_type)
    except ValueError as exc:
        known = ", ".join(sorted(rt.value for rt in ResourceType))
        raise ValueError(
            f"Unknown resource_type {resource_type!r}; expected one of: {known}"
        ) from exc


def generate_resource_name(
    resource_type: ResourceType | str,
    pipeline_id: str,
    instance_id: str | None,
    prefix: str,
    env: str,
) -> str:
    """Produce the AWS resource name for a per-pipeline resource.

    Args:
        resource_type: The resource type abbreviation. Accepts either a
            :class:`ResourceType` enum member or the bare string
            abbreviation (``"fn"``, ``"role"``, ``"pol"``, ``"sfn"``,
            ``"rule"``, ``"q"``, ``"sched"``).
        pipeline_id: The pipeline identifier (arbitrary length).
        instance_id: The node instance identifier, or ``None`` for
            per-pipeline resources (SFN state machine, pipeline IAM role,
            pipeline SQS queue). When ``None``, the generated name omits
            the trailing ``-{instance_short_id}`` segment.
        prefix: Deployment resource prefix (e.g. ``"mlake"``).
        env: Deployment environment (e.g. ``"dev"``).

    Returns:
        A string whose length is at most ``AWS_NAME_LIMITS[resource_type]``.
        The result is deterministic: identical inputs always produce the
        same output.

    Raises:
        ValueError: If ``pipeline_id`` is empty, if ``instance_id`` is an
            empty string (but not ``None``), if ``resource_type`` is not
            one of the seven known abbreviations, or if the fixed overhead
            (``prefix + env + type abbreviation`` plus separators) alone
            already exceeds the AWS limit for the requested resource type.
    """
    rt = _coerce_resource_type(resource_type)

    if not pipeline_id:
        raise ValueError("pipeline_id must be non-empty")
    # ``None`` signals a per-pipeline resource (no instance segment).
    # An empty string is a caller bug and must be rejected.
    if instance_id is not None and not instance_id:
        raise ValueError("instance_id must be non-empty when provided")

    max_len = AWS_MAX_LENGTHS[rt]
    type_abbrev = rt.value

    if instance_id is None:
        # Pattern: {prefix}-{env}-{abbrev}-{pipeline_short}
        # Fixed overhead: three hyphens between four segments.
        fixed_overhead = len(prefix) + len(env) + len(type_abbrev) + 3
        pipeline_budget = max_len - fixed_overhead
        if pipeline_budget < 1:
            raise ValueError(
                f"Fixed overhead ({fixed_overhead}) leaves no room for a"
                f" pipeline short id within AWS limit {max_len} for"
                f" resource type {type_abbrev!r}"
            )
        pipeline_short = _encode_id(pipeline_id, pipeline_budget)
        name = f"{prefix}-{env}-{type_abbrev}-{pipeline_short}"
    else:
        # Pattern: {prefix}-{env}-{abbrev}-{pipeline_short}-{instance_short}
        # Fixed overhead: four hyphens between five segments.
        fixed_overhead = len(prefix) + len(env) + len(type_abbrev) + 4
        id_budget = max_len - fixed_overhead
        if id_budget < 2:
            # Two short IDs need at least one character each.
            raise ValueError(
                f"Fixed overhead ({fixed_overhead}) leaves no room for pipeline"
                f" and instance short ids within AWS limit {max_len} for"
                f" resource type {type_abbrev!r}"
            )
        # Split the remaining budget evenly between the two IDs; give any
        # odd leftover character to the pipeline ID (which tends to carry
        # more entropy in practice).
        pipeline_budget = (id_budget + 1) // 2
        instance_budget = id_budget // 2

        pipeline_short = _encode_id(pipeline_id, pipeline_budget)
        instance_short = _encode_id(instance_id, instance_budget)

        name = f"{prefix}-{env}-{type_abbrev}-{pipeline_short}-{instance_short}"

    # Invariant: the result always fits the AWS limit. This is enforced by
    # construction — the assertion documents the contract and guards
    # against future refactors silently breaking it.
    assert len(name) <= max_len, (  # noqa: S101 — runtime invariant guard
        f"Generated name {name!r} of length {len(name)} exceeds "
        f"AWS limit {max_len} for {type_abbrev!r}"
    )

    return name
