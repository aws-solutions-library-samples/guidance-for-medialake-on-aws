"""The rules of a connector's store-webhook lifecycle that need no AWS to decide.

A live-source connector in webhook mode (``ingestMode: webhook``, a type declaring
``notify``) has a store webhook that posts to a Media Lake endpoint, which enqueues on
the connector's own hooks queue. The connectors service activates and deactivates
that subscription off the request path, in the provisioning worker
(the design notes). This module
holds what both the routes and the worker decide the same way:

* the record's ``webhook`` block: its states, when a transition still blocks other
  changes (:func:`transition_in_progress`) and when an attempt is too old to start a
  run (:func:`attempt_expired`);
* which path a connector delete takes (:func:`delete_path`);
* what the connector read reports (:func:`read_block`);
* the record fields, the worker's environment variables, the hooks queue's visibility
  timeout, and the key secret's resource policy.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

# --------------------------------------------------------------------------- states

ACTIVATING = "activating"
ACTIVATION_FAILED = "activation_failed"
ACTIVE = "active"
REPAIRING = "repairing"
DEGRADED = "degraded"
DEACTIVATING = "deactivating"
#: Only ever on the ``WEBHOOK#`` row: the worker registered the store webhook and the
#: provisioning worker has not committed it yet. Never reported (it reads as activating).
PENDING = "pending"

#: The record states in which a transition is running ("No settings or
#: status change during a transition").
TRANSITION_STATES = frozenset({ACTIVATING, DEACTIVATING})
#: The states in which the subscription is committed and the worker is in webhook mode.
EFFECTIVE_STATES = frozenset({ACTIVE, REPAIRING, DEGRADED})

#: Why a deactivation runs.
REASON_MODE_SWITCH = "mode_switch"
REASON_DELETE = "delete"

# ------------------------------------------------------------------------ timings

#: No provisioning-worker run of an attempt starts after this age (worker step 1).
WEBHOOK_ATTEMPT_MAX_START_SECONDS = 240
#: A run lease older than this is taken over: the 300 s function timeout + 30 s.
WEBHOOK_RUN_LEASE_SECONDS = 330
#: A transition at least this old no longer blocks: no run of it is still going.
WEBHOOK_TRANSITION_STALE_SECONDS = 600

# -------------------------------------------------------------------------- codes

WEBHOOK_TRANSITION_IN_PROGRESS = "WEBHOOK_TRANSITION_IN_PROGRESS"
WEBHOOKS_UNAVAILABLE = "WEBHOOKS_UNAVAILABLE"
WEBHOOK_NOT_ACTIVE = "WEBHOOK_NOT_ACTIVE"
WEBHOOK_ACTIVATION_FAILED = "WEBHOOK_ACTIVATION_FAILED"
ACTIVATION_TIMED_OUT = "ACTIVATION_TIMED_OUT"
DISPATCH_FAILED = "DISPATCH_FAILED"
QUEUE_RECENTLY_DELETED = "QUEUE_RECENTLY_DELETED"
WEBHOOK_KEY_NAME_IN_USE = "WEBHOOK_KEY_NAME_IN_USE"
WORKER_UPDATE_TIMEOUT = "WORKER_UPDATE_TIMEOUT"
WEBHOOK_WORKER_UNCONFIGURED = "WEBHOOK_WORKER_UNCONFIGURED"
WEBHOOK_ENDPOINT_FAILED = "WEBHOOK_ENDPOINT_FAILED"
#: The integration the endpoint's keys live on could not be resolved to its secret.
WEBHOOK_INTEGRATION_UNAVAILABLE = "WEBHOOK_INTEGRATION_UNAVAILABLE"
#: The key of a type whose keys are on its integration is rotated there, not here.
WEBHOOK_KEY_ON_INTEGRATION = "WEBHOOK_KEY_ON_INTEGRATION"
#: A type with a ``setup`` block has no key this route rotates: its sender is proven by a
#: signed token, or its key is made on the setup route (``POST .../setup/secret``).
WEBHOOK_KEY_IN_SETUP = "WEBHOOK_KEY_IN_SETUP"
#: A step failed for a reason no other code names (an AWS error, say).
WEBHOOK_PROVISIONING_FAILED = "WEBHOOK_PROVISIONING_FAILED"

# ---------------------------------------------------------------- record and worker

#: The ``SK`` of the worker's row for its store webhook, in the connector's partition.
WEBHOOK_ROW_SK = "WEBHOOK#"

#: Where activation records each resource it creates, on the connector record (step 4). Never ``event_source_mapping_uuid``, ``sqs_queue_url`` or
#: ``dlq_tier*_url``: the pause toggle, the connectivity gate, the concurrency cap and
#: the plain delete read only those, so none of them ever touches the hooks resources.
HOOKS_QUEUE_URL_FIELD = "hooks_queue_url"
HOOKS_DLQ_URL_FIELD = "hooks_dlq_url"
HOOKS_MAPPING_FIELD = "hooks_event_source_mapping_uuid"
KEY_SECRET_ARN_FIELD = "webhook_key_secret_arn"
ENDPOINT_ID_FIELD = "webhook_endpoint_id"
ENDPOINT_URL_FIELD = "webhook_endpoint_url"
RECORD_FIELDS = (
    HOOKS_QUEUE_URL_FIELD,
    HOOKS_DLQ_URL_FIELD,
    HOOKS_MAPPING_FIELD,
    KEY_SECRET_ARN_FIELD,
    ENDPOINT_ID_FIELD,
    ENDPOINT_URL_FIELD,
)

#: The worker's environment in webhook mode (merged in, never a new map).
HOOKS_QUEUE_URL_VARIABLE = "HOOKS_QUEUE_URL"
KEY_SECRET_ARN_VARIABLE = "WEBHOOK_KEY_SECRET_ARN"
ENDPOINT_URL_VARIABLE = "WEBHOOK_ENDPOINT_URL"
WORKER_VARIABLES = (HOOKS_QUEUE_URL_VARIABLE, KEY_SECRET_ARN_VARIABLE, ENDPOINT_URL_VARIABLE)

#: Hooks queue settings.
MIN_VISIBILITY_TIMEOUT_SECONDS = 120
VISIBILITY_TIMEOUT_FACTOR = 6
DEFAULT_WORKER_TIMEOUT_SECONDS = 60
HOOKS_QUEUE_RETENTION_SECONDS = 86_400
HOOKS_DLQ_RETENTION_SECONDS = 1_209_600
HOOKS_MAX_RECEIVE_COUNT = 5
HOOKS_BATCH_SIZE = 10

DeletePath = Literal["refuse", "webhook", "plain"]


class WebhookStepFailed(Exception):
    """An activation step failed for a reason the connector read shows (``reason``)."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason = reason


def queue_arn_from_url(queue_url: str) -> str:
    """``https://sqs.{region}.amazonaws.com/{account}/{name}`` → the queue's ARN ("" if not)."""
    parts = (queue_url or "").split("/")
    if len(parts) != 5 or not parts[2].startswith("sqs."):
        return ""
    region = parts[2].split(".")[1]
    return f"arn:aws:sqs:{region}:{parts[3]}:{parts[4]}"


def iso(moment: datetime) -> str:
    """A timestamp as the ``webhook`` block stores it: UTC, always with microseconds.

    One fixed width, so the conditions that compare these strings in DynamoDB
    (``requested_at < :stale``) order them as times.
    """
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def webhook_block(connector: Mapping[str, Any] | None) -> dict[str, Any]:
    """The record's ``webhook`` block, or an empty one."""
    block = (connector or {}).get("webhook")
    return dict(block) if isinstance(block, Mapping) else {}


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def age_seconds(webhook: Mapping[str, Any], now: datetime) -> float | None:
    """How long ago the block's ``requested_at`` was; ``None`` when it has none."""
    requested = _parse(webhook.get("requested_at"))
    return None if requested is None else (now - requested).total_seconds()


def is_stale(webhook: Mapping[str, Any], now: datetime) -> bool:
    """Whether the block's transition is at least 10 minutes old (or has no start)."""
    age = age_seconds(webhook, now)
    return age is None or age >= WEBHOOK_TRANSITION_STALE_SECONDS


def transition_in_progress(connector: Mapping[str, Any] | None, now: datetime) -> bool:
    """Whether settings, status, rotate, activate and delete must answer ``409``.

    ``activating`` or ``deactivating`` with ``requested_at`` under 10 minutes old.
    """
    webhook = webhook_block(connector)
    return webhook.get("state") in TRANSITION_STATES and not is_stale(webhook, now)


def attempt_expired(webhook: Mapping[str, Any], now: datetime) -> bool:
    """Whether a provisioning-worker run of this attempt must stop at step 1.

    More than :data:`WEBHOOK_ATTEMPT_MAX_START_SECONDS` since ``requested_at``; a block
    without one cannot be dated and is treated as expired (the run never starts late).
    """
    age = age_seconds(webhook, now)
    return age is None or age > WEBHOOK_ATTEMPT_MAX_START_SECONDS


def stale_before(now: datetime) -> str:
    """The ``requested_at`` below which a transition no longer blocks (condition value)."""
    return iso(now - timedelta(seconds=WEBHOOK_TRANSITION_STALE_SECONDS))


def lease_stale_before(now: datetime) -> str:
    """The ``run_started_at`` below which a run lease may be taken over."""
    return iso(now - timedelta(seconds=WEBHOOK_RUN_LEASE_SECONDS))


def is_landing_connector(connector: Mapping[str, Any] | None) -> bool:
    """Whether the record is a landing connector: one the platform built a landing bucket
    and an ingest function for.

    It has an ingest function and a control worker, so pause and resume turn the ingest
    trigger, the tick and, when it has one, the endpoint together. Whether its endpoint
    is made by the create run or follows the ingest-mode store-webhook lifecycle is the
    type's declaration (:func:`domain.declaration.endpoint_made_at_create`), not the
    record's.
    """
    record = connector or {}
    return bool(record.get("landing_bucket_name") and record.get("ingest_function_name"))


def delete_path(connector: Mapping[str, Any] | None, now: datetime) -> DeletePath:
    """Which path ``DELETE /connectors/{id}`` takes ("Which path").

    A landing connector never takes the ``webhook`` path: the platform removes its
    endpoint, hooks queues, key and mapping itself, with the rest of its resources, and
    its worker's own clean-up removes the store webhook. It is still ``refuse``d while a
    store-webhook transition is running, as any connector is.
    """
    state = webhook_block(connector).get("state")
    if state in TRANSITION_STATES and not is_stale(webhook_block(connector), now):
        return "refuse"
    if is_landing_connector(connector):
        return "plain"
    if state in TRANSITION_STATES or state in EFFECTIVE_STATES:
        return "webhook"
    return "plain"


def needs_deactivation(connector: Mapping[str, Any] | None, now: datetime) -> bool:
    """Whether a switch to poll must run the deactivation (else it only clears the block).

    A committed subscription, or a transition old enough that its leftovers may remain.
    Landing connectors included: the deactivation removes the hooks resources and puts
    the worker and the tick back, and leaves the landing shape's own resources alone.
    """
    state = webhook_block(connector).get("state")
    if state in EFFECTIVE_STATES:
        return True
    return state in TRANSITION_STATES and is_stale(webhook_block(connector), now)


def can_activate(connector: Mapping[str, Any] | None, now: datetime) -> bool:
    """Whether an activation may be requested now: no subscription, a failed one, or a
    stale transition (whose leftovers the new attempt cleans up)."""
    webhook = webhook_block(connector)
    state = webhook.get("state")
    if state is None or state == ACTIVATION_FAILED:
        return True
    return state in TRANSITION_STATES and is_stale(webhook, now)


def read_block(
    connector: Mapping[str, Any] | None,
    row: Mapping[str, Any] | None,
    now: datetime,
) -> dict[str, Any] | None:
    """The connector read's ``webhook`` block (wire, camelCase), or ``None``.

    The record's state while ``activating``, ``activation_failed`` or ``deactivating``,
    the ``WEBHOOK#`` row's otherwise (so ``pending`` is never shown). An ``activating``
    record at least 10 minutes old reads as ``activation_failed`` with
    ``ACTIVATION_TIMED_OUT``; nothing writes that, so the record keeps the path that
    cleans up ("Why an expired run writes nothing").
    """
    webhook = webhook_block(connector)
    state = webhook.get("state")
    if not isinstance(state, str):
        return None
    row = row or {}
    block: dict[str, Any] = {"state": state}
    last_error = webhook.get("last_error")
    if state == ACTIVATING and is_stale(webhook, now):
        block["state"] = ACTIVATION_FAILED
        last_error = {"code": WEBHOOK_ACTIVATION_FAILED, "reason": ACTIVATION_TIMED_OUT}
    elif state in EFFECTIVE_STATES:
        row_state = row.get("state")
        if row_state in EFFECTIVE_STATES:
            block["state"] = row_state
        last_error = row.get("last_error") or last_error
    if isinstance(last_error, Mapping) and last_error.get("code"):
        block["lastError"] = {
            key: last_error[key]
            for key in ("code", "reason", "message")
            if isinstance(last_error.get(key), str) and last_error.get(key)
        }
    if webhook.get("requested_at"):
        block["requestedAt"] = webhook["requested_at"]
    url = (connector or {}).get(ENDPOINT_URL_FIELD)
    if url and block["state"] in EFFECTIVE_STATES:
        block["endpointUrl"] = url
    for source, target in (
        ("last_delivery_at", "lastDeliveryAt"),
        ("checked_at", "checkedAt"),
        ("repaired_at", "repairedAt"),
        ("key_created_at", "keyCreatedAt"),
    ):
        if row.get(source) and block["state"] in EFFECTIVE_STATES:
            block[target] = row[source]
    if block["state"] in EFFECTIVE_STATES:
        block["paused"] = bool(row.get("paused"))
        if isinstance(row.get("rotation"), Mapping):
            block["rotationInProgress"] = True
    return block


def visibility_timeout_seconds(timeout_seconds: Any) -> int:
    """The hooks queue's visibility timeout: ``max(120, 6 × worker timeout)``."""
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        timeout_seconds = DEFAULT_WORKER_TIMEOUT_SECONDS
    if timeout_seconds <= 0:
        timeout_seconds = DEFAULT_WORKER_TIMEOUT_SECONDS
    return max(MIN_VISIBILITY_TIMEOUT_SECONDS, VISIBILITY_TIMEOUT_FACTOR * int(timeout_seconds))


def key_secret_policy(*, account_id: str, worker_role_name: str, ingress_role_name: str) -> str:
    """The key secret's resource policy (step 3), as a JSON document.

    Both statements deny by ``ArnNotLike aws:PrincipalArn`` over role ARNs built from
    the **stable role names**, so a role CloudFormation re-creates under the same name
    keeps matching: reading the key is left to the connector's worker and the webhooks
    ingress; writing a new value (``PutSecretValue``, and ``UpdateSecret``, which also
    writes a version) to the worker alone. The identity policies still have to allow.
    """
    worker = f"arn:aws:iam::{account_id}:role/{worker_role_name}"
    ingress = f"arn:aws:iam::{account_id}:role/{ingress_role_name}"
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "KeyReadOnlyByWorkerAndIngress",
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "secretsmanager:GetSecretValue",
                    "Resource": "*",
                    "Condition": {"ArnNotLike": {"aws:PrincipalArn": [worker, ingress]}},
                },
                {
                    "Sid": "KeyWrittenOnlyByWorker",
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": ["secretsmanager:PutSecretValue", "secretsmanager:UpdateSecret"],
                    "Resource": "*",
                    "Condition": {"ArnNotLike": {"aws:PrincipalArn": [worker]}},
                },
            ],
        },
        separators=(",", ":"),
    )


def delete_snapshot(
    connector: Mapping[str, Any], row: Mapping[str, Any] | None, *, worker_role_name: str
) -> dict[str, Any]:
    """What a ``reason: delete`` deactivation needs once the record is gone (step 3).

    Absent fields are left out; the job skips their steps.
    """
    candidates = {
        "tenantId": connector.get("tenant_id"),
        "connectorId": connector.get("connector_id"),
        "webhookId": (row or {}).get("webhook_id"),
        "storeHost": (row or {}).get("store_host"),
        "endpointId": connector.get(ENDPOINT_ID_FIELD),
        "workerFunctionName": connector.get("lambda_function_name"),
        "workerFunctionArn": connector.get("lambda_function_arn"),
        "workerRoleName": worker_role_name if connector.get("lambda_function_name") else None,
        "hooksQueueUrl": connector.get(HOOKS_QUEUE_URL_FIELD),
        "hooksDlqUrl": connector.get(HOOKS_DLQ_URL_FIELD),
        "hooksMappingUuid": connector.get(HOOKS_MAPPING_FIELD),
        "secretArn": connector.get(KEY_SECRET_ARN_FIELD),
    }
    return {key: value for key, value in candidates.items() if value}


__all__ = [
    "ACTIVATING",
    "ACTIVATION_FAILED",
    "ACTIVATION_TIMED_OUT",
    "ACTIVE",
    "DEACTIVATING",
    "DEGRADED",
    "DISPATCH_FAILED",
    "EFFECTIVE_STATES",
    "PENDING",
    "QUEUE_RECENTLY_DELETED",
    "REASON_DELETE",
    "REASON_MODE_SWITCH",
    "RECORD_FIELDS",
    "REPAIRING",
    "TRANSITION_STATES",
    "WEBHOOKS_UNAVAILABLE",
    "WEBHOOK_ACTIVATION_FAILED",
    "WEBHOOK_ATTEMPT_MAX_START_SECONDS",
    "WEBHOOK_INTEGRATION_UNAVAILABLE",
    "WEBHOOK_KEY_IN_SETUP",
    "WEBHOOK_KEY_NAME_IN_USE",
    "WEBHOOK_KEY_ON_INTEGRATION",
    "WEBHOOK_NOT_ACTIVE",
    "WEBHOOK_ROW_SK",
    "WEBHOOK_RUN_LEASE_SECONDS",
    "WEBHOOK_TRANSITION_IN_PROGRESS",
    "WEBHOOK_TRANSITION_STALE_SECONDS",
    "WEBHOOK_WORKER_UNCONFIGURED",
    "WORKER_UPDATE_TIMEOUT",
    "WORKER_VARIABLES",
    "WebhookStepFailed",
    "age_seconds",
    "attempt_expired",
    "can_activate",
    "delete_path",
    "delete_snapshot",
    "is_stale",
    "iso",
    "key_secret_policy",
    "lease_stale_before",
    "needs_deactivation",
    "queue_arn_from_url",
    "read_block",
    "stale_before",
    "transition_in_progress",
    "visibility_timeout_seconds",
    "webhook_block",
]
