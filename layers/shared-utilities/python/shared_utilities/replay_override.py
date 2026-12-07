"""Modify-and-replay override mechanism — pure, no I/O, domain-agnostic.

An operator inspecting a failed message can correct a bad field and replay it,
rather than being limited to "retry the same thing that already failed twice" or
"discard it". That single capability is what makes a failed-message inbox useful
instead of merely informative — a batch that failed on one truncated id needs one
correction applied, not 44 manual re-uploads.

**This module owns the mechanism, not the vocabulary.** The generic parts are:

* a validated, bounded override — never free-form JSON editing, because an
  operator hand-editing an event envelope during an incident is how a bad replay
  corrupts good data;
* embedding the result under a single ``_overrides`` envelope key so the consuming
  worker has exactly one place to look;
* preserving the original event untouched for audit.

The *allowed values* are domain knowledge and stay in the owning domain. A media
classification vocabulary has no business living in a platform-wide layer, so a
domain declares its own :class:`OverrideSpec` and calls :func:`validate_overrides`
with it. New override kinds slot into the same envelope without touching this file.

Originally the connector-local ``connectors/domain/replay_override.py``; the
mechanism was lifted here when replay became a platform capability, and the
connector module now declares its vocabulary and delegates.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "OVERRIDES_KEY",
    "FieldSpec",
    "OverrideError",
    "OverrideSpec",
    "apply_overrides_to_event",
    "merge_fields",
    "validate_overrides",
]

#: The single envelope key a replayed event carries its overrides under.
OVERRIDES_KEY = "_overrides"


class OverrideError(ValueError):
    """Raised when a modify-replay override is outside the allowed bounds."""


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """One overridable field within an override group.

    ``allowed=None`` marks an **open** field — any non-empty string passes. That is
    correct for genuinely open axes (a file format nobody has seen yet) and wrong
    for closed ones, where an unconstrained value would be accepted here and then
    rejected deep inside a worker with a far worse error message.
    """

    name: str
    allowed: frozenset[str] | None = None
    required: bool = False


@dataclass(frozen=True, slots=True)
class OverrideSpec:
    """A named group of overridable fields, declared by the owning domain."""

    name: str
    fields: tuple[FieldSpec, ...] = field(default_factory=tuple)

    def field_names(self) -> tuple[str, ...]:
        return tuple(spec.name for spec in self.fields)


def _validate_group(spec: OverrideSpec, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalise one override group against its spec."""
    normalized: dict[str, Any] = {}

    for field_spec in spec.fields:
        value = payload.get(field_spec.name)
        # Errors name both the group and the field. An operator seeing
        # "invalid strategy override" has to guess which group it came from; a
        # replay rejection during an incident should not need guessing.
        if value is None:
            if field_spec.required:
                raise OverrideError(f"invalid {spec.name}.{field_spec.name} override: required")
            continue
        if field_spec.allowed is not None and value not in field_spec.allowed:
            raise OverrideError(f"invalid {spec.name}.{field_spec.name} override: {value}")
        normalized[field_spec.name] = value

    # Unknown keys are dropped rather than rejected: an older service replaying an
    # override authored by a newer UI should apply what it understands instead of
    # failing the whole replay. Dropping is visible in the stored override; a hard
    # failure would just strand the message.
    return normalized


def validate_overrides(
    specs: tuple[OverrideSpec, ...] | list[OverrideSpec],
    payloads: dict[str, dict[str, Any] | None],
) -> dict[str, Any]:
    """Validate and normalise a set of override groups.

    Args:
        specs: The override groups this domain accepts.
        payloads: Group name → the operator-supplied values for it (``None`` or an
            empty mapping means "not overridden").

    Returns:
        The normalised override envelope contents, containing only the groups and
        fields that were actually supplied and valid.

    Raises:
        OverrideError: If a value is outside its closed vocabulary, a required
            field is missing, or nothing at all was supplied. Replaying with an
            empty override is a no-op dressed up as an action, so it is rejected
            rather than silently degrading to a plain replay.
    """
    by_name = {spec.name: spec for spec in specs}
    result: dict[str, Any] = {}

    for group_name, payload in payloads.items():
        if not payload:
            continue
        spec = by_name.get(group_name)
        if spec is None:
            raise OverrideError(f"unknown override group: {group_name}")
        normalized = _validate_group(spec, payload)
        if normalized:
            result[group_name] = normalized

    if not result:
        supported = ", ".join(sorted(by_name)) or "none"
        raise OverrideError(f"at least one override is required (supported groups: {supported})")
    return result


def apply_overrides_to_event(original_event: Any, overrides: dict[str, Any]) -> dict[str, Any]:
    """Embed a validated override into a **copy** of the original event.

    The original is never mutated: it is the audit record of what actually failed,
    and a replay that rewrites history makes the failure impossible to diagnose if
    the replay also fails.

    Accepts the stored event as a dict or a JSON string, since the failed-message
    store keeps the raw message body as text.

    Raises:
        OverrideError: If the event is absent or not parseable as an object.
    """
    if isinstance(original_event, str):
        try:
            event = json.loads(original_event)
        except (json.JSONDecodeError, TypeError) as exc:
            raise OverrideError("original event is not valid JSON") from exc
        if not isinstance(event, dict):
            raise OverrideError("original event must decode to an object")
    elif isinstance(original_event, dict):
        event = dict(original_event)
    else:
        raise OverrideError("original event is missing or not replayable")

    event[OVERRIDES_KEY] = overrides
    return event


def merge_fields(
    base: dict[str, Any],
    override: dict[str, Any] | None,
    fields: tuple[str, ...],
) -> dict[str, Any]:
    """Apply an override on top of a base mapping for the named fields only.

    Restricting to ``fields`` is the point: a worker merging an operator-supplied
    mapping wholesale would let an override introduce keys the base never had.
    """
    if not override:
        return base
    merged = dict(base)
    for name in fields:
        if override.get(name) is not None:
            merged[name] = override[name]
    return merged
