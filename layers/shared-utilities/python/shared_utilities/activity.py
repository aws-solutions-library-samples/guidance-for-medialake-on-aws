"""Semantic activity envelope for domain events.

Every user-visible domain event carries a first-class ``activity`` block in its
EventBridge detail, declared by the EMITTER rather than reverse-engineered by
the audit service::

    "activity": {
        "actor":    {"id": "user:<sub>", "type": "user", "label": "Jane Doe"},
        "action":   "deleted",
        "resource": {"type": "asset", "id": "01a2...", "label": "clip.mp4"},
        "severity": "info"
    }

A domain event dataclass opts in with one class-level declaration (plain dict,
so ``domain/events.py`` stays import-free)::

    @dataclass
    class TeamCreated:
        team_id: str = ""
        name: str = ""
        created_by: str = ""
        ...
        activity: ClassVar[dict] = {
            "action": "created",
            "resource_type": "team",
            "resource_id": "team_id",      # FIELD NAME holding the resource id
            "resource_label": "name",      # FIELD NAME holding the human label
            # optional:
            # "severity": "warning",       # default "info"
            # "actor_id": "created_by",    # FIELD NAME holding the actor when the
            #                              # request context has no principal (workers)
            # "actor_label": "created_by_name",
            # "actor_type": "user",
        }

An event that is deliberately NOT user-visible activity (internal relays,
realtime envelopes, machine-to-machine facts) declares
``activity: ClassVar[None] = None`` with a comment saying why. The guardrail
test ``backend/tests/guardrails/test_events_declare_activity.py`` refuses an
event that declares neither.

Labels are **denormalized at emit time**: the name at the moment of the act is
the historically correct audit value, and the reader never joins. The actor is
resolved from the request context first (principal + display name from the JWT
claims), falling back to the declared actor field for worker-emitted events.

``shared_utilities.events`` attaches the block automatically for dataclass
events (:func:`attach_activity`); dict-shaped publishers pass
``activity=activity_block(...)`` to ``publish_detail``.

Everything here is fire-and-forget safe: a malformed declaration logs a
warning and the event publishes without an ``activity`` block — it must never
break the request path. Correct declarations are enforced statically by the
guardrail test, not at runtime.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

from shared_utilities.request_context import get_request_context

logger = logging.getLogger(__name__)

#: The four severity levels, lowest to highest. Routine activity is ``info``;
#: authorization denies and other suspicious-but-handled events are
#: ``warning``; security anomalies and integrity failures are ``error``;
#: destructive platform-level operations are ``critical``.
SEVERITIES = ("info", "warning", "error", "critical")

#: Who acted. ``system`` is a deliberate platform action (schedules, seeding) —
#: never a fallback for "we don't know"; an unresolvable actor omits the key.
ACTOR_TYPES = ("user", "service", "api_key", "system")

#: Action verbs and resource types: lowercase snake_case, 1-32 characters.
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

#: Spec keys :func:`attach_activity` understands; anything else is a typo the
#: guardrail test reports.
SPEC_KEYS = frozenset(
    {
        "action",
        "resource_type",
        "resource_id",
        "resource_label",
        "severity",
        "actor_id",
        "actor_label",
        "actor_type",
    }
)


def user_label(ctx: Any) -> str:
    """The acting user's display name, else their email; "" when neither is known.

    For a caller that hands work to a worker with no request context (a deploy
    worker, an async job): send this along so the worker's events name the person.
    """
    return _user_label(ctx)


def _user_label(ctx: Any) -> str:
    """The acting user's display name from the JWT claims, else their email."""
    claims = getattr(ctx, "raw_claims", None) or {}
    # The custom authorizer's context carries the token's ``name`` as ``displayName``.
    display = str(claims.get("displayName") or "").strip()
    if display:
        return display
    given = str(claims.get("given_name") or "").strip()
    family = str(claims.get("family_name") or "").strip()
    name = " ".join(part for part in (given, family) if part)
    return name or str(claims.get("name") or "").strip() or str(getattr(ctx, "email", "") or "")


def context_actor() -> dict[str, str] | None:
    """The request's principal as an actor, or ``None`` outside a request.

    ``id`` is always ``{type}:{bare id}`` so duplicate display names stay
    unambiguous and the bare id never masquerades as a label.
    """
    ctx = get_request_context()
    principal_type = str(getattr(ctx, "principal_type", "user") or "user")
    if principal_type in ("service", "api_key"):
        principal_id = str(getattr(ctx, "principal_id", "") or ctx.user_id or "")
        if not principal_id:
            return None
        return {
            "id": f"{principal_type}:{principal_id}",
            "type": principal_type,
            "label": principal_id,
        }
    if ctx.user_id:
        return {"id": f"user:{ctx.user_id}", "type": "user", "label": _user_label(ctx)}
    return None


def _field_actor(spec: Mapping[str, Any], detail: Mapping[str, Any]) -> dict[str, str] | None:
    """An actor from the event's own fields, for emits outside a request context."""
    field_name = spec.get("actor_id")
    if not field_name:
        return None
    value = str(detail.get(field_name) or "").strip()
    if not value:
        return None
    actor_type = str(spec.get("actor_type") or "user")
    prefix, _, bare = value.partition(":")
    if bare and prefix in ACTOR_TYPES:
        actor_id, actor_type = value, prefix
    else:
        actor_id = f"{actor_type}:{value}"
    label_field = spec.get("actor_label")
    label = str(detail.get(label_field) or "") if label_field else ""
    return {"id": actor_id, "type": actor_type, "label": label}


def build_activity(
    spec: Mapping[str, Any],
    detail: Mapping[str, Any],
    *,
    prefer_field_actor: bool = False,
) -> dict[str, Any] | None:
    """The ``activity`` block for one event, or ``None`` when the spec is unusable.

    ``spec`` is the class-level declaration (field NAMES); ``detail`` is the
    enveloped payload the field values are read from. The request context's
    principal wins over the declared actor field (it carries the display name)
    unless ``prefer_field_actor`` — used when the caller passed an explicit
    actor VALUE and means it. Never raises.
    """
    action = str(spec.get("action") or "")
    resource_type = str(spec.get("resource_type") or "")
    if not NAME_PATTERN.match(action) or not NAME_PATTERN.match(resource_type):
        logger.warning(
            "Activity declaration has an invalid action or resource_type; block omitted",
            extra={"action": action, "resource_type": resource_type},
        )
        return None
    severity = str(spec.get("severity") or "info")
    if severity not in SEVERITIES:
        logger.warning(
            "Activity declaration has an unknown severity; using info",
            extra={"severity": severity},
        )
        severity = "info"

    resource: dict[str, str] = {"type": resource_type}
    id_field = spec.get("resource_id")
    if id_field:
        resource["id"] = str(detail.get(id_field) or "")
    label_field = spec.get("resource_label")
    if label_field:
        resource["label"] = str(detail.get(label_field) or "")

    block: dict[str, Any] = {"action": action, "resource": resource, "severity": severity}
    if prefer_field_actor:
        actor = _field_actor(spec, detail) or context_actor()
    else:
        actor = context_actor() or _field_actor(spec, detail)
    if actor:
        block["actor"] = actor
    return block


def attach_activity(event: Any, detail: dict[str, Any]) -> None:
    """Attach the declared ``activity`` block to an enveloped dataclass event.

    Reads the ``activity`` ClassVar from the event's class. Absent or ``None``
    (deliberately exempt) leaves the detail untouched. Never raises.
    """
    spec = getattr(type(event), "activity", None)
    if not isinstance(spec, Mapping):
        return
    try:
        block = build_activity(spec, detail)
    except Exception:  # pragma: no cover - publishing must not break on bookkeeping
        logger.warning("Could not build the activity block", exc_info=True)
        return
    if block:
        detail["activity"] = block


def activity_block(
    action: str,
    resource_type: str,
    *,
    resource_id: str = "",
    resource_label: str = "",
    severity: str = "info",
    actor_id: str = "",
    actor_type: str = "user",
    actor_label: str = "",
) -> dict[str, Any] | None:
    """A ready ``activity`` block for dict-shaped publishers (``publish_detail``).

    Unlike the ClassVar spec, every argument here is a VALUE, not a field name.
    The actor falls back to the request context when ``actor_id`` is empty.
    Returns ``None`` (and logs) on an unusable action or resource type.
    """
    spec: dict[str, Any] = {
        "action": action,
        "resource_type": resource_type,
        "severity": severity,
    }
    values: dict[str, Any] = {}
    if resource_id:
        spec["resource_id"] = "resource_id"
        values["resource_id"] = resource_id
    if resource_label:
        spec["resource_label"] = "resource_label"
        values["resource_label"] = resource_label
    if actor_id:
        spec["actor_id"] = "actor_id"
        spec["actor_type"] = actor_type
        values["actor_id"] = actor_id
        if actor_label:
            spec["actor_label"] = "actor_label"
            values["actor_label"] = actor_label
    return build_activity(spec, values, prefer_field_actor=bool(actor_id))
