"""The ``Idempotency-Key`` contract of every ``modelctl-api`` mutation.

* The header is **required** on install, upgrade, delete-version, uninstall and retry: a
  missing or malformed key is ``400 VALIDATION_ERROR``, before any state is read.
* A key belongs to one request: the ``REQUEST#<key>`` items record the operation and a
  digest of its canonical payload (the operation, the path parameters and the body).
  Replaying the exact request returns the stored result; the same key with another
  payload, or under another operation, is ``409 IDEMPOTENCY_KEY_REUSED``.
* Keys are at most 128 printable characters, the bound ``deploy_model``'s command accepts,
  so the key the API stored is the one the worker sees.

Install and upgrade write their ``REQUEST#`` item inside the transaction that applies the
change; the other mutations record it with :meth:`RuntimeTable.record_request` once their
(idempotent) state change succeeded.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from aws_lambda_powertools.event_handler import APIGatewayRestResolver

from shared_utilities.exceptions import ValidationError

from ..errors import ErrorCode, StateError
from ..infra.runtime_table import RuntimeTable
from ..state.entities import IdempotencyRecord

__all__ = [
    "HEADER",
    "MAX_KEY_LENGTH",
    "Operation",
    "payload_digest",
    "replay",
    "require_idempotency_key",
]

HEADER = "Idempotency-Key"
#: ``DeployCommand.idempotency_key`` max length (``workers/deploy_model/events.py``).
MAX_KEY_LENGTH = 128


class Operation:
    """The ``SK`` of each mutation's ``REQUEST#`` item (install/upgrade match the
    preview operation names the table adapter already uses)."""

    INSTALL = "install"
    UPGRADE = "upgrade"
    DELETE_VERSION = "delete-version"
    UNINSTALL = "uninstall"
    RETRY = "retry"
    CREATE_LOCATION = "create-location"
    UPDATE_LOCATION = "update-location"
    PROBE_LOCATION = "probe-location"
    DECOMMISSION_LOCATION = "decommission-location"
    FAILOVER = "failover"
    ADD_DEPLOYMENT = "add-deployment"
    PLACEMENT_CHANGE = "placement-change"
    CONFIRM_PLAN = "confirm-plan"
    REJECT_PLAN = "reject-plan"
    ABANDON_CLEANUP = "abandon-cleanup"
    RECONCILE_ABANDONED = "reconcile-abandoned"
    REMOVE_DEPLOYMENT = "remove-deployment"
    ABORT_ROLLOUT = "abort-rollout"
    RETRY_ROLLBACK = "retry-rollback"


def require_idempotency_key(app: APIGatewayRestResolver) -> str:
    """The caller's ``Idempotency-Key``; ``400`` when it is missing or malformed."""
    raw = app.current_event.get_header_value(HEADER, case_sensitive=False)
    key = (raw or "").strip()
    if not key:
        raise ValidationError(f"the {HEADER} header is required", field=HEADER)
    if len(key) > MAX_KEY_LENGTH or not key.isprintable():
        raise ValidationError(
            f"{HEADER} must be 1-{MAX_KEY_LENGTH} printable characters", field=HEADER
        )
    return key


def payload_digest(operation: str, payload: Mapping[str, Any]) -> str:
    """SHA-256 over the canonical JSON of ``{operation, payload}`` (sorted keys)."""
    material = json.dumps(
        {"operation": operation, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def replay(
    table: RuntimeTable, idempotency_key: str, operation: str, digest: str
) -> IdempotencyRecord | None:
    """The stored record of this exact request, ``None`` for a new key.

    ``IDEMPOTENCY_KEY_REUSED`` when the key already recorded another operation or another
    payload.
    """
    found: IdempotencyRecord | None = None
    for record in table.requests_for(idempotency_key):
        if record.operation != operation or record.payload_digest != digest:
            raise StateError(
                ErrorCode.IDEMPOTENCY_KEY_REUSED,
                f"the {HEADER} was already used for another request",
            )
        found = record
    return found
