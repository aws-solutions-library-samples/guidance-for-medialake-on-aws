"""OpenSearch adapter for audit events — one write to the activity-events index.

The document is the event envelope plus the EMITTER-declared semantics: every
user-visible event carries an ``activity`` block in its detail
(``shared_utilities.activity``), and this gateway flattens it onto the
top-level keyword fields the read gateway filters and facets on. Nothing is
guessed here any more — the former suffix-map action taxonomy, source→resource
table and 14-key actor fallback chain are gone with the write-only
``activity-logs`` projection they fed.

Deprecation fallback (kept for one phase): an event with no ``activity`` block
still ingests — the actor falls back to the envelope's ``performed_by`` and the
severity to ``info``; its action/resource fields stay unset, so it is listable
and readable but not facetable. The guardrail test
``backend/tests/guardrails/test_events_declare_activity.py`` is what shrinks
this set to zero.
"""

import os
from datetime import UTC, datetime
from typing import Any

from domain.exceptions import FgacDenialError, OpenSearchError

try:
    from .models import IntegrationAuditRecord
except ImportError:
    from models import IntegrationAuditRecord  # type: ignore[no-redef]

from opensearchpy.exceptions import AuthorizationException, OpenSearchException

ACTIVITY_EVENTS_WRITE_ALIAS = os.environ.get("ACTIVITY_EVENTS_WRITE_ALIAS", "activity-events-write")

#: Severities the index accepts; anything else clamps to ``info``.
_SEVERITIES = frozenset({"info", "warning", "error", "critical"})


def _get_client():
    from opensearch_client import get_client

    return get_client()


def _flatten_activity(detail: dict[str, Any]) -> dict[str, Any]:
    """The top-level semantic fields from the event's ``activity`` block.

    Omits what the emitter did not declare — a `dynamic: strict` mapping is
    fine with absent fields, and an absent field is honest where a guessed
    value was not.
    """
    activity = detail.get("activity")
    fields: dict[str, Any] = {}
    if isinstance(activity, dict):
        actor = activity.get("actor")
        if isinstance(actor, dict) and actor.get("id"):
            fields["actor_id"] = str(actor["id"])
            fields["actor_type"] = str(actor.get("type") or "user")
            if actor.get("label"):
                fields["actor_label"] = str(actor["label"])
        action = activity.get("action")
        if action:
            fields["action_type"] = str(action)
        resource = activity.get("resource")
        if isinstance(resource, dict):
            if resource.get("type"):
                fields["resource_type"] = str(resource["type"])
            if resource.get("id"):
                fields["resource_id"] = str(resource["id"])
            if resource.get("label"):
                fields["resource_label"] = str(resource["label"])
        severity = str(activity.get("severity") or "")
        fields["severity"] = severity if severity in _SEVERITIES else "info"
    else:
        # Deprecation fallback for an un-annotated event.
        performed_by = detail.get("performed_by")
        if performed_by:
            fields["actor_id"] = str(performed_by)
        fields["severity"] = "info"
    return fields


def _summary(fields: dict[str, Any], detail_type: str) -> str:
    """One free-text line for the list route's ``q`` filter."""
    parts = [
        str(fields.get("actor_label") or fields.get("actor_id") or ""),
        str(fields.get("action_type") or ""),
        str(fields.get("resource_type") or ""),
        str(fields.get("resource_label") or fields.get("resource_id") or ""),
    ]
    text = " ".join(part for part in parts if part)
    return f"{text} {detail_type}".strip() if text else detail_type


def index_activity_event(record: IntegrationAuditRecord) -> None:
    """Index one event into the activity-events write alias.

    Uses ``record.event_id`` as the document ID (idempotent).
    """
    detail = record.detail if isinstance(record.detail, dict) else {}
    fields = _flatten_activity(detail)
    try:
        body: dict[str, Any] = {
            "event_id": record.event_id,
            "tenant_id": record.tenant_id,
            "source": record.source,
            "detail_type": record.detail_type,
            **fields,
            "summary": _summary(fields, record.detail_type),
            "detail": record.detail,
            "timestamp": record.timestamp,
            "ingested_at": datetime.now(UTC).isoformat(),
            "source_region": record.source_region,
            "source_account_id": record.source_account_id,
        }
        _get_client().index(
            index=ACTIVITY_EVENTS_WRITE_ALIAS,
            id=record.event_id,
            body=body,
        )
    except AuthorizationException as e:
        raise FgacDenialError(str(e)) from e
    except OpenSearchException as e:
        raise OpenSearchError(str(e)) from e
