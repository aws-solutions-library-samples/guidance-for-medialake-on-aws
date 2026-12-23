"""Store-webhook activation and deactivation of a webhook-mode connector.

Activation, and deactivation (pause, mode switch, delete). Two halves, one module, so the routes and the provisioning
worker cannot disagree about the record:

* **On the request** (``POST /connectors``, ``PATCH`` between ``poll`` and ``webhook``,
  ``POST …/webhook/activate``, ``DELETE``): a conditional record write that mints a new
  ``attempt_id`` (``activating`` or ``deactivating``), then an asynchronous
  ``InvocationType=Event`` dispatch to the connector-provisioning worker. Activation
  cannot run in the request: the integration check, two queues, a secret, an endpoint,
  an environment merge, IAM propagation and two store round trips do not fit API
  Gateway's 29 s.
* **In the provisioning worker** (:func:`run_activate`, :func:`run_deactivate`): the
  steps themselves, each record write conditional on the attempt (and, under the run
  lease, the run), with a full rollback on failure.

What is created — the hooks FIFO queue and its DLQ, the key secret with its resource
policy, the hooks event-source mapping — is registered in the runtime registry
(``service = connectors``, ``parent_entity_id = connector_id``) and deregistered when it
is deleted, so a run that never finishes leaves nothing the DeprovisionStack sweeper
cannot find. The endpoint record lives in the CDK-owned webhooks table; the store
webhook is in the store and only the connector's worker can reach it.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import boto3
from domain import webhook_lifecycle as hooks
from domain.declaration import webhook_needs_own_key
from domain.ingest_mode import tick_minutes
from domain.naming import ConnectorResourceNames
from domain.profile_context import render_profile_context
from domain.worker_settings import config_of
from infra.worker_config import push_worker_config, worker_variables
from infra.worker_dispatch import WorkerCallFailed, invoke_worker

import webhook_endpoints as endpoints
from handler import logger, provisioner, repository
from integration_lookup import (
    IntegrationLookupError,
    IntegrationLookupUnavailable,
    integration_secret_arn,
)
from provisioning_flow import _connector_registry, refresh_connector_role_policy

#: The provisioning worker's read timeout for its synchronous worker invokes
#: (``webhook_activate``, ``webhook_deactivate``): the worker's own 60 s timeout + 10 s.
WORKER_READ_TIMEOUT_SECONDS = 70
#: The environment merge's wait for an update already in progress (step 5):
#: short, because the ``409`` rule keeps settings writes out while ``activating``.
ACTIVATION_PRE_WAIT = {"Delay": 2, "MaxAttempts": 5}
#: How long a positive hooks-availability answer is reused.
_AVAILABILITY_TTL_SECONDS = 300

_available_until = 0.0
_dispatch_client: Any = None
_worker_client: Any = None


def now_utc() -> datetime:
    """The clock every rule here reads (patched in tests)."""
    return datetime.now(UTC)


# =============================================================================
# Request side
# =============================================================================


def hooks_available() -> bool:
    """Whether this deployment has the hooks API (its base-URL SSM parameter exists).

    ``webhooks.enabled: false`` deploys no hooks API and so no parameter: webhook mode
    is then refused with ``503 WEBHOOKS_UNAVAILABLE`` (request step 2).
    Fail closed: a parameter that cannot be read counts as absent.
    """
    global _available_until
    name = os.environ.get("WEBHOOKS_BASE_URL_PARAMETER", "")
    if not name:
        return False
    if time.monotonic() < _available_until:
        return True
    try:
        boto3.client("ssm").get_parameter(Name=name)
    except Exception as exc:  # noqa: BLE001 — refused, never assumed available
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
        if code != "ParameterNotFound":
            logger.warning(
                "Hooks API availability could not be read; webhook mode refused",
                extra={"parameter": name, "error": type(exc).__name__},
            )
        return False
    _available_until = time.monotonic() + _AVAILABILITY_TTL_SECONDS
    return True


def provisioning_function_name() -> str:
    """The connector-provisioning worker (``{prefix}-{env}-connector-provisioning``)."""
    configured = os.environ.get("CONNECTOR_PROVISIONING_FUNCTION", "")
    if configured:
        return configured
    names = ConnectorResourceNames.from_env()
    return f"{names.service_prefix}-provisioning"


def _dispatch_lambda() -> Any:
    global _dispatch_client
    if _dispatch_client is None:
        _dispatch_client = boto3.client("lambda", region_name=os.environ.get("AWS_REGION"))
    return _dispatch_client


def dispatch_provisioning(event: Mapping[str, Any]) -> None:
    """Fire the provisioning worker asynchronously; raises when Lambda did not accept it."""
    import json

    response = _dispatch_lambda().invoke(
        FunctionName=provisioning_function_name(),
        InvocationType="Event",
        Payload=json.dumps(dict(event), separators=(",", ":")).encode("utf-8"),
    )
    if int(response.get("StatusCode") or 0) != 202:
        raise RuntimeError("Lambda did not accept the provisioning event")


def _new_attempt(state: str, now: datetime, **fields: Any) -> dict[str, Any]:
    return {
        "state": state,
        "attempt_id": uuid.uuid4().hex,
        "requested_at": hooks.iso(now),
        **fields,
    }


def request_activation(
    item: Mapping[str, Any],
    *,
    user_id: str,
    now: datetime,
    updates: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Request steps 4: write ``activating`` (with ``updates``, in the same conditional
    write) and dispatch ``webhook-activate``. Returns the record as written.

    Raises :class:`repository.WebhookTransitionRefused` when a transition is running
    or a run of the previous attempt holds its lease (``409``). A dispatch that Lambda
    refuses records ``activation_failed`` with ``DISPATCH_FAILED``.
    """
    tenant_id = str(item["tenant_id"])
    connector_id = str(item["connector_id"])
    block = _new_attempt(hooks.ACTIVATING, now)
    written = repository.update_connector(
        tenant_id,
        connector_id,
        {**dict(updates or {}), "webhook": block},
        user_id,
        webhook_guard=now,
        mints_webhook_attempt=True,
    )
    if written is None:
        return {}
    try:
        dispatch_provisioning(
            {
                "action": "webhook-activate",
                "tenantId": tenant_id,
                "connectorId": connector_id,
                "attemptId": block["attempt_id"],
                "userId": user_id,
            }
        )
    except Exception as exc:  # noqa: BLE001 — recorded on the connector, which is the channel
        logger.error(
            "webhook_activate_dispatch_failed",
            extra={"connector_id": connector_id, "error": type(exc).__name__},
        )
        repository.webhook_worker_update(
            tenant_id,
            connector_id,
            attempt_id=block["attempt_id"],
            run_id=None,
            expected_state=hooks.ACTIVATING,
            webhook_set={
                "state": hooks.ACTIVATION_FAILED,
                "last_error": {
                    "code": hooks.WEBHOOK_ACTIVATION_FAILED,
                    "reason": hooks.DISPATCH_FAILED,
                },
            },
        )
        written = repository.get_connector(connector_id, tenant_id) or written
    return written


def request_deactivation(
    item: Mapping[str, Any],
    *,
    user_id: str,
    now: datetime,
    reason: str,
    updates: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Write ``deactivating`` on the record and the ``WEBHOOK#`` row in one transaction. Returns the record as written and the row as it was read.

    Raises :class:`repository.WebhookTransitionRefused` when the transaction is
    cancelled; nothing has changed then.
    """
    tenant_id = str(item["tenant_id"])
    connector_id = str(item["connector_id"])
    row = repository.get_webhook_row(tenant_id, connector_id)
    block = _new_attempt(hooks.DEACTIVATING, now, reason=reason)
    written = repository.begin_webhook_deactivation(
        tenant_id,
        connector_id,
        {**dict(updates or {}), "webhook": block},
        user_id,
        now=now,
        row_exists=row is not None,
    )
    if reason == hooks.REASON_MODE_SWITCH:
        try:
            dispatch_provisioning(
                {
                    "action": "webhook-deactivate",
                    "reason": hooks.REASON_MODE_SWITCH,
                    "tenantId": tenant_id,
                    "connectorId": connector_id,
                    "attemptId": block["attempt_id"],
                    "userId": user_id,
                }
            )
        except Exception as exc:  # noqa: BLE001 — a later switch to poll re-dispatches it
            logger.error(
                "webhook_deactivate_dispatch_failed",
                extra={
                    "connector_id": connector_id,
                    "webhook_id": (row or {}).get("webhook_id"),
                    "error": type(exc).__name__,
                },
            )
    return written, row


def begin_delete(item: Mapping[str, Any], *, user_id: str, now: datetime) -> dict[str, Any]:
    """The webhook delete path's bounded part (steps 1-3).

    The ``deactivating`` transaction (raises ``WebhookTransitionRefused`` with nothing
    changed), the 5 s endpoint revoke, then the asynchronous ``webhook-deactivate`` with
    ``reason: delete`` and a snapshot of what the job needs once the record is gone.
    A failed revoke or dispatch is logged and the delete continues: the hooks resources
    and the worker stay registered, so the sweeper owns them. Returns the snapshot.
    """
    tenant_id = str(item["tenant_id"])
    connector_id = str(item["connector_id"])
    _written, row = request_deactivation(item, user_id=user_id, now=now, reason=hooks.REASON_DELETE)
    snapshot = hooks.delete_snapshot(
        item, row, worker_role_name=ConnectorResourceNames.from_env().role(connector_id)
    )
    endpoint_id = snapshot.get("endpointId")
    if endpoint_id:
        try:
            endpoints.delete_endpoint(tenant_id, str(endpoint_id))
            snapshot["endpointRevoked"] = True
        except Exception as exc:  # noqa: BLE001 — the job's step 3 retries it
            logger.warning(
                "Connector endpoint not revoked on delete; the deactivation retries it",
                extra={"connector_id": connector_id, "error": type(exc).__name__},
            )
    try:
        dispatch_provisioning(
            {
                "action": "webhook-deactivate",
                "reason": hooks.REASON_DELETE,
                "tenantId": tenant_id,
                "connectorId": connector_id,
                "snapshot": snapshot,
                "userId": user_id,
            }
        )
    except Exception as exc:  # noqa: BLE001 — everything stays registered for the sweeper
        logger.error(
            "webhook_deactivate_dispatch_failed",
            extra={
                "connector_id": connector_id,
                "webhook_id": snapshot.get("webhookId"),
                "error": type(exc).__name__,
            },
        )
    return snapshot


# =============================================================================
# Provisioning worker
# =============================================================================


class _Superseded(Exception):
    """A conditional write found a newer attempt, a deleted record or a lost lease."""


def _worker_lambda() -> Any:
    global _worker_client
    if _worker_client is None:
        from botocore.config import Config

        _worker_client = boto3.client(
            "lambda",
            region_name=os.environ.get("AWS_REGION"),
            config=Config(
                connect_timeout=5,
                read_timeout=WORKER_READ_TIMEOUT_SECONDS,
                retries={"max_attempts": 1, "mode": "standard"},
            ),
        )
    return _worker_client


def _registry_call(method: str, **kwargs: Any) -> None:
    """Register or deregister one runtime resource (best-effort, as everywhere)."""
    registry = _connector_registry()
    if registry is None:
        return
    try:
        getattr(registry, method)(service="connectors", **kwargs)
    except Exception as exc:  # noqa: BLE001 — bookkeeping never fails the work
        logger.warning(
            f"Runtime resource not {method}ed",
            extra={"physical_id": kwargs.get("physical_id"), "error": str(exc)},
        )


def _register(
    tenant_id: str,
    connector_id: str,
    user_id: str,
    resource_type: Any,
    physical_id: str,
    *,
    arn: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    _registry_call(
        "register",
        tenant_id=tenant_id,
        resource_type=resource_type,
        physical_id=physical_id,
        arn=arn,
        region=os.environ.get("AWS_REGION", "us-east-1"),
        parent_entity_id=connector_id,
        created_by=user_id,
        extra=extra,
    )


def _deregister(tenant_id: str, resource_type: Any, physical_id: str) -> None:
    if physical_id:
        _registry_call(
            "deregister", tenant_id=tenant_id, resource_type=resource_type, physical_id=physical_id
        )


def _registered_hooks_resources(item: Mapping[str, Any]) -> set[tuple[str, str]]:
    """The connector's registry rows for webhook resources an earlier attempt left.

    The hooks queues and key secret by their stable names; any event-source mapping of
    the connector other than its ingestion and escalator ones (a TAMS connector has
    neither) and those of its type's own functions (Box's copy function) is a hooks
    mapping.
    """
    registry = _connector_registry()
    if registry is None:
        return set()
    from boto3.dynamodb.conditions import Attr, Key
    from shared_utilities.runtime_registry import ResourceType, build_tenant_pk

    tenant_id = str(item["tenant_id"])
    connector_id = str(item["connector_id"])
    names = ConnectorResourceNames.from_env()
    wanted = {
        (ResourceType.SQS_QUEUE.value, names.hooks_queue(connector_id)),
        (ResourceType.SQS_QUEUE.value, names.hooks_dlq(connector_id)),
        (ResourceType.SECRET.value, names.webhook_key_secret(tenant_id, connector_id)),
    }
    other_mappings = {
        str(item.get("event_source_mapping_uuid") or ""),
        str(item.get("dlq_escalator_mapping_uuid") or ""),
        # A type's extra functions (Box's copy function) are fed by their own queues.
        *(v for v in str(item.get("worker_function_mapping_uuids") or "").split(",") if v),
    }
    found: set[tuple[str, str]] = set()
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(build_tenant_pk(tenant_id))
        & Key("SK").begins_with("RESOURCE#connectors#"),
        "FilterExpression": Attr("parent_entity_id").eq(connector_id),
    }
    try:
        while True:
            page = registry.table.query(**kwargs)
            for row in page.get("Items", []):
                key = (str(row.get("resource_type")), str(row.get("physical_id")))
                if key in wanted or (
                    key[0] == ResourceType.EVENT_SOURCE_MAPPING.value
                    and key[1] not in other_mappings
                ):
                    found.add(key)
            if "LastEvaluatedKey" not in page:
                return found
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    except Exception as exc:  # noqa: BLE001 — the record fields still drive the clean-up
        logger.warning(
            "Registry rows of an earlier attempt could not be read",
            extra={"connector_id": connector_id, "error": str(exc)},
        )
        return found


def _worker_item(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: item.get(key)
        for key in (
            "connector_id",
            "tenant_id",
            "lambda_function_name",
            "lambda_function_arn",
            "deployment_region",
            "deployment_account_id",
        )
        if item.get(key)
    }


def _delete_store_webhook(worker: Mapping[str, Any], webhook_id: str, store_host: str = "") -> None:
    """Ask the worker to delete the store webhook (bounded, not retried; ``404`` is gone).
    A failure leaves it in the store, which then hits a revoked endpoint and goes
    ``error``."""
    try:
        invoke_worker(
            worker,
            "webhook_deactivate",
            {"webhookId": webhook_id},
            lambda_client=_worker_lambda(),
        )
    except Exception as exc:  # noqa: BLE001 — logged for the runbook; teardown goes on
        logger.warning(
            "webhook_left_in_store",
            extra={
                "connector_id": worker.get("connector_id"),
                "webhook_id": webhook_id,
                "store_host": store_host,
                "error": getattr(exc, "code", type(exc).__name__),
            },
        )


def _teardown(
    *,
    tenant_id: str,
    connector_id: str,
    worker: Mapping[str, Any],
    mappings: list[str],
    webhook_id: str = "",
    store_host: str = "",
    endpoint_id: str = "",
    endpoint_revoked: bool = False,
    queue_url: str = "",
    dlq_url: str = "",
    secret_id: str = "",
) -> list[str]:
    """Deactivation steps 1-5: mapping, store webhook, endpoint, queues and
    secret, ``WEBHOOK#`` row. Each delete is deregistered; "already gone" is success, so
    a retry of the whole job is safe. Returns what could not be deleted (still
    registered, so the sweeper owns it)."""
    from shared_utilities.runtime_registry import ResourceType

    names = ConnectorResourceNames.from_env()
    retained: list[str] = []
    for mapping_uuid in mappings:
        if provisioner.delete_hooks_mapping(mapping_uuid):
            _deregister(tenant_id, ResourceType.EVENT_SOURCE_MAPPING, mapping_uuid)
        else:
            retained.append(mapping_uuid)
    if webhook_id and worker.get("lambda_function_name"):
        _delete_store_webhook(worker, webhook_id, store_host)
    if endpoint_id and not endpoint_revoked:
        try:
            endpoints.delete_endpoint(tenant_id, endpoint_id)
        except Exception as exc:  # noqa: BLE001 — the webhooks table goes with the stack
            logger.warning(
                "Connector endpoint not revoked",
                extra={"connector_id": connector_id, "error": type(exc).__name__},
            )
            retained.append(endpoint_id)
    for url, name in (
        (queue_url, names.hooks_queue(connector_id)),
        (dlq_url, names.hooks_dlq(connector_id)),
    ):
        if not url:
            continue
        if provisioner.delete_hooks_queue(url):
            _deregister(tenant_id, ResourceType.SQS_QUEUE, name)
        else:
            retained.append(name)
    if secret_id:
        if provisioner.delete_webhook_key_secret(secret_id):
            _deregister(
                tenant_id, ResourceType.SECRET, names.webhook_key_secret(tenant_id, connector_id)
            )
        else:
            retained.append(secret_id)
    repository.delete_webhook_row(tenant_id, connector_id)
    return retained


def _release(tenant_id: str, connector_id: str, run_id: str) -> None:
    """Release the run lease in a ``finally``: never replaces the run's own exception."""
    try:
        if not repository.release_webhook_lease(tenant_id, connector_id, run_id=run_id):
            logger.debug(
                "Run lease already gone", extra={"connector_id": connector_id, "run_id": run_id}
            )
    except Exception as exc:  # noqa: BLE001 — the lease goes stale after 330 s instead
        logger.warning(
            "webhook_lease_release_failed",
            extra={"connector_id": connector_id, "run_id": run_id, "error": str(exc)},
        )


def _start_run(
    event: Mapping[str, Any], *, expected_state: str
) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
    """Worker step 1: the checks, then the run lease. Returns ``(record, run_id, result)``;
    the record is ``None`` when the run must stop (``result`` says why)."""
    tenant_id = str(event.get("tenantId") or "")
    connector_id = str(event.get("connectorId") or "")
    attempt_id = str(event.get("attemptId") or "")
    base = {"connectorId": connector_id, "attemptId": attempt_id}
    item = repository.get_connector(connector_id, tenant_id) if tenant_id and connector_id else None
    webhook = hooks.webhook_block(item)
    if (
        not item
        or item.get("status") == "deleted"
        or not attempt_id
        or webhook.get("attempt_id") != attempt_id
        or webhook.get("state") != expected_state
    ):
        logger.info(
            "webhook_attempt_superseded",
            extra={"connector_id": connector_id, "attempt_id": attempt_id},
        )
        return None, "", {**base, "status": "skipped", "reason": "SUPERSEDED"}
    now = now_utc()
    if hooks.attempt_expired(webhook, now):
        logger.info(
            "webhook_attempt_expired",
            extra={
                "connector_id": connector_id,
                "attempt_id": attempt_id,
                "age_seconds": hooks.age_seconds(webhook, now),
            },
        )
        return None, "", {**base, "status": "skipped", "reason": "EXPIRED"}
    run_id = uuid.uuid4().hex
    outcome, holder = repository.claim_webhook_lease(
        tenant_id,
        connector_id,
        attempt_id=attempt_id,
        expected_state=expected_state,
        run_id=run_id,
        now=now,
    )
    if outcome == "running":
        logger.info(
            "webhook_attempt_running",
            extra={
                "connector_id": connector_id,
                "attempt_id": attempt_id,
                "run_started_at": hooks.webhook_block(holder).get("run_started_at"),
            },
        )
        return None, "", {**base, "status": "skipped", "reason": "RUNNING"}
    if outcome != "claimed":
        logger.info(
            "webhook_attempt_superseded",
            extra={"connector_id": connector_id, "attempt_id": attempt_id},
        )
        return None, "", {**base, "status": "skipped", "reason": "SUPERSEDED"}
    return item, run_id, base


class _Run:
    """One activation run: its identity, what it created, and its guarded writes."""

    def __init__(self, item: dict[str, Any], run_id: str, user_id: str) -> None:
        self.item = item
        self.tenant_id = str(item["tenant_id"])
        self.connector_id = str(item["connector_id"])
        self.attempt_id = str(hooks.webhook_block(item)["attempt_id"])
        self.run_id = run_id
        self.user_id = user_id
        self.created: dict[str, Any] = {}

    def write(self, **kwargs: Any) -> None:
        if not repository.webhook_worker_update(
            self.tenant_id,
            self.connector_id,
            attempt_id=self.attempt_id,
            run_id=self.run_id,
            **kwargs,
        ):
            raise _Superseded()

    def record(self, **fields: str) -> None:
        """Store resource fields on the record as each is created (step 4)."""
        self.write(set_fields=fields)
        self.item.update(fields)


def _reason(exc: BaseException) -> str:
    from botocore.exceptions import WaiterError

    if isinstance(exc, hooks.WebhookStepFailed):
        return exc.reason
    if isinstance(exc, WorkerCallFailed):
        return exc.code
    if isinstance(exc, WaiterError):
        return hooks.WORKER_UPDATE_TIMEOUT
    if isinstance(exc, endpoints.EndpointCallFailed):
        return hooks.WEBHOOK_ENDPOINT_FAILED
    return hooks.WEBHOOK_PROVISIONING_FAILED


def _integration_keys_secret(item: Mapping[str, Any], parameter: str) -> str:
    """The secret of the integration the type's endpoint keys live on (never read here)."""
    integration_id = str(config_of(item).get(parameter) or "").strip()
    if not integration_id:
        raise hooks.WebhookStepFailed(
            hooks.WEBHOOK_INTEGRATION_UNAVAILABLE, f"{parameter} is unset"
        )
    try:
        return integration_secret_arn(str(item["tenant_id"]), integration_id)
    except (IntegrationLookupError, IntegrationLookupUnavailable) as exc:
        raise hooks.WebhookStepFailed(hooks.WEBHOOK_INTEGRATION_UNAVAILABLE, str(exc)) from exc


def _merge_hooks_environment(item: Mapping[str, Any], variables: dict[str, str]) -> None:
    """The merge and read-back step: never a new map; one repair merge when an
    overlapping write dropped the variables, then ``WEBHOOK_WORKER_UNCONFIGURED``."""
    for attempt in range(2):
        push_worker_config(item, None, set_variables=variables, pre_wait=ACTIVATION_PRE_WAIT)
        current = worker_variables(item)
        if all(current.get(name) == value for name, value in variables.items()):
            return
        logger.warning(
            "Worker environment lost its hooks variables after the merge",
            extra={"connector_id": item.get("connector_id"), "attempt": attempt + 1},
        )
    raise hooks.WebhookStepFailed(hooks.WEBHOOK_WORKER_UNCONFIGURED)


def _poll_tick(item: Mapping[str, Any]) -> None:
    """Put the tick back on ``pollIntervalMinutes`` (best-effort, logged)."""
    schedule = item.get("tick_schedule_name")
    if not schedule:
        return
    try:
        provisioner.set_tick_interval(str(schedule), minutes=tick_minutes(config_of(item), None))
    except Exception as exc:  # noqa: BLE001 — logged; the next settings write converges it
        logger.error(
            "Tick interval not restored",
            extra={"connector_id": item.get("connector_id"), "error": str(exc)},
        )


def _restore_worker(item: Mapping[str, Any]) -> None:
    """Remove the hooks variables and the hooks grants from the worker (best-effort).

    A restore that times out is safe: without the ``WEBHOOK#`` row the worker polls."""
    try:
        push_worker_config(item, None, remove_variables=hooks.WORKER_VARIABLES)
    except Exception as exc:  # noqa: BLE001 — logged with the function name and left
        logger.error(
            "Worker environment not restored",
            extra={"function_name": item.get("lambda_function_name"), "error": str(exc)},
        )
    try:
        refresh_connector_role_policy(
            {k: v for k, v in item.items() if k not in hooks.RECORD_FIELDS}
        )
    except Exception as exc:  # noqa: BLE001 — logged and left
        logger.error(
            "Worker role policy not restored",
            extra={"connector_id": item.get("connector_id"), "error": str(exc)},
        )


def _clean_leftovers(run: _Run) -> None:
    """Worker step 1's last part: roll back what an earlier attempt left (record fields,
    registry rows, a ``WEBHOOK#`` row in any state) so this run starts clean."""
    item = run.item
    row = repository.get_webhook_row(run.tenant_id, run.connector_id)
    registered = _registered_hooks_resources(item)
    fields = [field for field in hooks.RECORD_FIELDS if item.get(field)]
    if not (row or registered or fields):
        return
    logger.info(
        "Rolling back an earlier attempt's webhook resources",
        extra={
            "connector_id": run.connector_id,
            "fields": fields,
            "registered": sorted(p for _, p in registered),
            "row_state": (row or {}).get("state"),
        },
    )
    from shared_utilities.runtime_registry import ResourceType

    names = ConnectorResourceNames.from_env()
    mappings = (
        {str(item[hooks.HOOKS_MAPPING_FIELD])} if item.get(hooks.HOOKS_MAPPING_FIELD) else set()
    )
    mappings |= {p for t, p in registered if t == ResourceType.EVENT_SOURCE_MAPPING.value}
    queue_registered = (
        ResourceType.SQS_QUEUE.value,
        names.hooks_queue(run.connector_id),
    ) in registered
    dlq_registered = (ResourceType.SQS_QUEUE.value, names.hooks_dlq(run.connector_id)) in registered
    secret_name = names.webhook_key_secret(run.tenant_id, run.connector_id)
    secret_registered = (ResourceType.SECRET.value, secret_name) in registered
    _teardown(
        tenant_id=run.tenant_id,
        connector_id=run.connector_id,
        worker=_worker_item(item),
        mappings=sorted(mappings),
        webhook_id=str((row or {}).get("webhook_id") or ""),
        store_host=str((row or {}).get("store_host") or ""),
        endpoint_id=str(item.get(hooks.ENDPOINT_ID_FIELD) or ""),
        queue_url=str(
            item.get(hooks.HOOKS_QUEUE_URL_FIELD)
            or (provisioner.hooks_queue_url(run.connector_id) if queue_registered else "")
        ),
        dlq_url=str(
            item.get(hooks.HOOKS_DLQ_URL_FIELD)
            or (provisioner.hooks_dlq_url(run.connector_id) if dlq_registered else "")
        ),
        secret_id=str(
            item.get(hooks.KEY_SECRET_ARN_FIELD) or (secret_name if secret_registered else "")
        ),
    )
    if fields:
        run.write(remove_fields=fields)
        for field in fields:
            item.pop(field, None)


def _rollback(run: _Run, *, reason: str | None) -> None:
    """Undo in reverse order and deregister; delete the ``WEBHOOK#`` row; restore
    the worker; keep the tick on ``pollIntervalMinutes``; with a ``reason``, record
    ``activation_failed`` (never after a superseded write: the record is not ours)."""
    created = run.created
    webhook_id = str(created.get("webhook_id") or "")
    if not webhook_id and created.get("environment"):
        # The later registration step may have registered the store webhook and still failed (a timeout
        # after the worker wrote its ``pending`` row): the row names it.
        row = repository.get_webhook_row(run.tenant_id, run.connector_id)
        webhook_id = str((row or {}).get("webhook_id") or "")
    _teardown(
        tenant_id=run.tenant_id,
        connector_id=run.connector_id,
        worker=_worker_item(run.item),
        mappings=[created["mapping"]] if created.get("mapping") else [],
        webhook_id=webhook_id,
        endpoint_id=str(created.get("endpoint_id") or ""),
        queue_url=str((created.get("queue") or {}).get("url") or ""),
        dlq_url=str((created.get("dlq") or {}).get("url") or ""),
        secret_id=str(created.get("secret_arn") or ""),
    )
    if created.get("environment") or created.get("role_policy"):
        _restore_worker(run.item)
    if created.get("tick_moved"):
        _poll_tick(run.item)
    if reason is None:
        return
    fields = [field for field in hooks.RECORD_FIELDS if run.item.get(field)]
    try:
        run.write(
            remove_fields=fields,
            webhook_set={
                "state": hooks.ACTIVATION_FAILED,
                "last_error": {"code": hooks.WEBHOOK_ACTIVATION_FAILED, "reason": reason},
            },
        )
    except _Superseded:
        logger.info(
            "webhook_attempt_superseded",
            extra={"connector_id": run.connector_id, "attempt_id": run.attempt_id},
        )


def _activate(run: _Run, remaining_ms: Callable[[], int] | None) -> dict[str, Any]:
    """Steps 2-9, with step 10 on any failure."""
    from shared_utilities.runtime_registry import ResourceType

    item = run.item
    tenant_id, connector_id = run.tenant_id, run.connector_id
    names = ConnectorResourceNames.from_env()
    function_name = str(item.get("lambda_function_name") or "")
    result = {"connectorId": connector_id, "attemptId": run.attempt_id}
    try:
        _clean_leftovers(run)
        if not function_name:
            raise hooks.WebhookStepFailed(hooks.WEBHOOK_WORKER_UNCONFIGURED, "no worker")
        timeout = provisioner.worker_timeout_seconds(function_name)
        # 2. The DLQ, then the queue.
        dlq = provisioner.create_hooks_dlq(connector_id, tenant_id, remaining_ms=remaining_ms)
        run.created["dlq"] = dlq
        _register(
            tenant_id,
            connector_id,
            run.user_id,
            ResourceType.SQS_QUEUE,
            names.hooks_dlq(connector_id),
            arn=dlq["arn"],
            extra={"queue_url": dlq["url"]},
        )
        run.record(**{hooks.HOOKS_DLQ_URL_FIELD: dlq["url"]})
        queue = provisioner.create_hooks_queue(
            connector_id,
            tenant_id,
            dlq_arn=dlq["arn"],
            timeout_seconds=timeout,
            remaining_ms=remaining_ms,
        )
        run.created["queue"] = queue
        _register(
            tenant_id,
            connector_id,
            run.user_id,
            ResourceType.SQS_QUEUE,
            names.hooks_queue(connector_id),
            arn=queue["arn"],
            extra={"queue_url": queue["url"]},
        )
        run.record(**{hooks.HOOKS_QUEUE_URL_FIELD: queue["url"]})
        # 3. The key secret, with its resource policy: the connector's own, unless the
        #    type's keys live on an integration (then the endpoint reads that secret and
        #    the platform makes no key).
        from handler import declaration_for  # noqa: PLC0415 — as provisioning_flow does

        declared = declaration_for(item).webhook
        if declared is not None and declared.keys_on_integration:
            secret_arn = _integration_keys_secret(item, declared.signing_keys_from or "")
        else:
            secret_arn = provisioner.create_webhook_key_secret(
                tenant_id=tenant_id,
                connector_id=connector_id,
                ingress_role_name=os.environ.get("WEBHOOKS_INGRESS_ROLE_NAME", ""),
            )
            run.created["secret_arn"] = secret_arn
            _register(
                tenant_id,
                connector_id,
                run.user_id,
                ResourceType.SECRET,
                names.webhook_key_secret(tenant_id, connector_id),
                arn=secret_arn,
            )
            run.record(**{hooks.KEY_SECRET_ARN_FIELD: secret_arn})
        profile = declared.profile if declared is not None else None
        # 4. The endpoint. An existing one names an earlier attempt's secret: revoke it
        #    and mint again, so the ingress verifies against this key.
        endpoint = endpoints.create_endpoint(
            tenant_id,
            connector_id=connector_id,
            queue_url=queue["url"],
            secret_arn=secret_arn,
            profile=profile,
        )
        if endpoint.existing:
            endpoints.delete_endpoint(tenant_id, endpoint.endpoint_id)
            endpoint = endpoints.create_endpoint(
                tenant_id,
                connector_id=connector_id,
                queue_url=queue["url"],
                secret_arn=secret_arn,
                profile=profile,
            )
        run.created["endpoint_id"] = endpoint.endpoint_id
        run.record(
            **{
                hooks.ENDPOINT_ID_FIELD: endpoint.endpoint_id,
                hooks.ENDPOINT_URL_FIELD: endpoint.url,
            }
        )
        # The profile's context, when the type declares one (``webhook.context``): known
        # only now that the endpoint has its own address (E4).
        context = render_profile_context(
            declaration_for(item),
            {
                "endpoint_url": endpoint.url,
                "connector_short_id": names.short_id(connector_id),
                "aws_account_id": provisioner.account_id,
                "role_name": names.role(connector_id),
                "settings": config_of(item),
            },
        )
        if context:
            endpoints.set_endpoint_profile_context(tenant_id, endpoint.endpoint_id, context)
        # 5. The worker's grants, then its environment (merged, read back).
        run.created["role_policy"] = True
        refresh_connector_role_policy(item)
        run.created["environment"] = True
        _merge_hooks_environment(
            item,
            {
                hooks.HOOKS_QUEUE_URL_VARIABLE: queue["url"],
                # The connector's own key secret only; keys on an integration are read
                # by the ingress, never by the worker.
                **(
                    {hooks.KEY_SECRET_ARN_VARIABLE: secret_arn}
                    if run.created.get("secret_arn")
                    else {}
                ),
                hooks.ENDPOINT_URL_VARIABLE: endpoint.url,
            },
        )
        # 6. The worker registers the store webhook (row written ``pending``).
        answer = invoke_worker(
            _worker_item(item),
            "webhook_activate",
            {"queueUrl": queue["url"]},
            lambda_client=_worker_lambda(),
        )
        webhook_id = str((answer or {}).get("webhookId") or "")
        if not webhook_id:
            raise hooks.WebhookStepFailed(
                hooks.WEBHOOK_PROVISIONING_FAILED, "webhook_activate answered without an id"
            )
        run.created["webhook_id"] = webhook_id
        # 7. The mapping, disabled: deliveries wait in the queue until the commit.
        mapping = provisioner.create_hooks_event_source_mapping(
            queue_arn=queue["arn"], function_name=function_name
        )
        run.created["mapping"] = mapping
        _register(tenant_id, connector_id, run.user_id, ResourceType.EVENT_SOURCE_MAPPING, mapping)
        run.record(**{hooks.HOOKS_MAPPING_FIELD: mapping})
        # 8. Commit: row pending → active and record activating → active, together.
        if not repository.commit_webhook_activation(
            tenant_id,
            connector_id,
            attempt_id=run.attempt_id,
            run_id=run.run_id,
            webhook_id=webhook_id,
        ):
            raise _Superseded()
        if item.get("tick_schedule_name"):
            run.created["tick_moved"] = True
            provisioner.set_tick_interval(
                str(item["tick_schedule_name"]),
                minutes=tick_minutes(config_of(item), hooks.ACTIVE),
            )
        # 9. Enable the mapping last.
        provisioner.set_hooks_mapping_enabled(mapping, enabled=True)
    except _Superseded:
        logger.info(
            "webhook_attempt_superseded",
            extra={"connector_id": connector_id, "attempt_id": run.attempt_id},
        )
        _rollback(run, reason=None)
        return {**result, "status": "skipped", "reason": "SUPERSEDED"}
    except Exception as exc:  # noqa: BLE001 — classified, rolled back and recorded
        reason = _reason(exc)
        logger.error(
            "Webhook activation failed — rolling back",
            extra={
                "connector_id": connector_id,
                "reason": reason,
                "error": type(exc).__name__,
                "created_resources": sorted(run.created),
            },
        )
        _rollback(run, reason=reason)
        return {**result, "status": "failed", "reason": reason}
    logger.info(
        "Webhook activated",
        extra={"connector_id": connector_id, "attempt_id": run.attempt_id},
    )
    return {**result, "status": hooks.ACTIVE}


def run_activate(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    """``{"action": "webhook-activate", tenantId, connectorId, attemptId}``."""
    item, run_id, result = _start_run(event, expected_state=hooks.ACTIVATING)
    if item is None:
        return result
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    try:
        return _activate(_Run(item, run_id, str(event.get("userId") or "system")), remaining)
    finally:
        _release(str(item["tenant_id"]), str(item["connector_id"]), run_id)


def _deactivate_mode_switch(item: dict[str, Any], run_id: str) -> dict[str, Any]:
    tenant_id = str(item["tenant_id"])
    connector_id = str(item["connector_id"])
    attempt_id = str(hooks.webhook_block(item)["attempt_id"])
    row = repository.get_webhook_row(tenant_id, connector_id)
    retained = _teardown(
        tenant_id=tenant_id,
        connector_id=connector_id,
        worker=_worker_item(item),
        mappings=[str(item[hooks.HOOKS_MAPPING_FIELD])]
        if item.get(hooks.HOOKS_MAPPING_FIELD)
        else [],
        webhook_id=str((row or {}).get("webhook_id") or ""),
        store_host=str((row or {}).get("store_host") or ""),
        endpoint_id=str(item.get(hooks.ENDPOINT_ID_FIELD) or ""),
        queue_url=str(item.get(hooks.HOOKS_QUEUE_URL_FIELD) or ""),
        dlq_url=str(item.get(hooks.HOOKS_DLQ_URL_FIELD) or ""),
        secret_id=str(item.get(hooks.KEY_SECRET_ARN_FIELD) or ""),
    )
    _restore_worker(item)
    _poll_tick(item)
    fields = [field for field in hooks.RECORD_FIELDS if item.get(field)]
    if not repository.webhook_worker_update(
        tenant_id,
        connector_id,
        attempt_id=attempt_id,
        run_id=run_id,
        remove_fields=fields,
        remove_webhook=True,
    ):
        logger.info(
            "webhook_attempt_superseded",
            extra={"connector_id": connector_id, "attempt_id": attempt_id},
        )
        return {"connectorId": connector_id, "status": "skipped", "reason": "SUPERSEDED"}
    logger.info("Webhook deactivated", extra={"connector_id": connector_id, "retained": retained})
    return {"connectorId": connector_id, "status": "deactivated", "retained": retained}


def _deactivate_for_delete(event: Mapping[str, Any]) -> dict[str, Any]:
    """``reason: delete``: works from the event's snapshot only, writes nothing to the
    record, takes no lease and has no expiry, then deletes the worker."""
    from shared_utilities.runtime_registry import ResourceType

    snapshot = event.get("snapshot") if isinstance(event.get("snapshot"), Mapping) else event
    tenant_id = str(snapshot.get("tenantId") or event.get("tenantId") or "")
    connector_id = str(snapshot.get("connectorId") or event.get("connectorId") or "")
    if not (tenant_id and connector_id):
        logger.error("Webhook deactivation without tenantId and connectorId")
        return {"status": "rejected", "reason": "MISSING_IDENTIFIERS"}
    function_name = str(snapshot.get("workerFunctionName") or "")
    worker = {
        "connector_id": connector_id,
        "tenant_id": tenant_id,
        "lambda_function_name": function_name,
        "lambda_function_arn": snapshot.get("workerFunctionArn") or "",
    }
    retained = _teardown(
        tenant_id=tenant_id,
        connector_id=connector_id,
        worker={k: v for k, v in worker.items() if v},
        mappings=[str(snapshot["hooksMappingUuid"])] if snapshot.get("hooksMappingUuid") else [],
        webhook_id=str(snapshot.get("webhookId") or ""),
        store_host=str(snapshot.get("storeHost") or ""),
        endpoint_id=str(snapshot.get("endpointId") or ""),
        endpoint_revoked=bool(snapshot.get("endpointRevoked")),
        queue_url=str(snapshot.get("hooksQueueUrl") or ""),
        dlq_url=str(snapshot.get("hooksDlqUrl") or ""),
        secret_id=str(snapshot.get("secretArn") or ""),
    )
    if function_name:
        left = provisioner.delete_worker(connector_id, function_name)
        kept = {physical for _, physical in left}
        for resource_type, physical_id in (
            (ResourceType.LAMBDA, function_name),
            (ResourceType.LOG_GROUP, f"/aws/lambda/{function_name}"),
            (ResourceType.IAM_ROLE, str(snapshot.get("workerRoleName") or "")),
        ):
            if physical_id and physical_id not in kept:
                _deregister(tenant_id, resource_type, physical_id)
        retained.extend(sorted(kept))
    logger.info(
        "Webhook deactivated for a connector delete",
        extra={"connector_id": connector_id, "retained": retained},
    )
    return {"connectorId": connector_id, "status": "deactivated", "retained": retained}


def run_deactivate(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    """``{"action": "webhook-deactivate", "reason": "mode_switch" | "delete", …}``."""
    if event.get("reason") == hooks.REASON_DELETE:
        return _deactivate_for_delete(event)
    item, run_id, result = _start_run(event, expected_state=hooks.DEACTIVATING)
    if item is None:
        return result
    try:
        return _deactivate_mode_switch(item, run_id)
    finally:
        _release(str(item["tenant_id"]), str(item["connector_id"]), run_id)


# =============================================================================
# The endpoint of a landing connector, made in the create run
# =============================================================================


def landing_endpoint_step(*, item: Mapping[str, Any], declaration: Any) -> Callable[[Any], None]:
    """The plan step that makes a landing connector's hooks queue, key and public endpoint.

    The same pieces activation makes (the hooks FIFO queue and its dead-letter queue, the
    key secret, the connector endpoint, the control worker's hooks variables, the hooks
    mapping), but in the create run and with no store webhook to register: the customer's
    own deployment is what sends the notifications. The key secret is made only for a type
    whose profile uses one (:func:`domain.declaration.webhook_needs_own_key`); a profile
    without one is created with no ``secretArn``. Once the endpoint exists its address is
    known, so the type's ``webhook.context`` is rendered and sent
    (:func:`domain.profile_context.render_profile_context`); until then the endpoint
    refuses every delivery.

    What it makes is recorded on ``run.created`` as it is made (``hooksDlqUrl``,
    ``hooksQueueUrl``, ``webhookKeySecretArn``, ``webhookEndpointId``,
    ``webhookEndpointUrl``, ``hooksMappingUUID``), so the plan's rollback removes it.
    Raises ``ValueError`` for a type with no ``webhook`` block: the endpoint's profile is
    the type's to name, and the default is the wrong one for a landing type.
    """
    tenant_id = str(item["tenant_id"])
    connector_id = str(item["connector_id"])

    def step(run: Any) -> None:
        prov = run.provisioner
        names = ConnectorResourceNames.from_env()
        declared = declaration.webhook
        if declared is None:
            raise ValueError("a landing type that declares notify must declare its webhook profile")
        function_name = str(run.values["function_name"])
        # 1. The queues, the dead-letter queue first.
        timeout = prov.worker_timeout_seconds(function_name)
        dlq = prov.create_hooks_dlq(connector_id, tenant_id)
        run.created["hooksDlqUrl"] = dlq["url"]
        queue = prov.create_hooks_queue(
            connector_id, tenant_id, dlq_arn=dlq["arn"], timeout_seconds=timeout
        )
        run.created["hooksQueueUrl"] = queue["url"]
        # 2. The key, unless the profile has none or the keys are an integration's.
        secret_arn: str | None = None
        if webhook_needs_own_key(declaration):
            secret_arn = prov.create_webhook_key_secret(
                tenant_id=tenant_id,
                connector_id=connector_id,
                ingress_role_name=os.environ.get("WEBHOOKS_INGRESS_ROLE_NAME", ""),
            )
            run.created["webhookKeySecretArn"] = secret_arn
        elif declared.keys_on_integration:
            secret_arn = _integration_keys_secret(item, declared.signing_keys_from or "")
        # 3. The endpoint. An existing one is an earlier attempt's: revoke it and mint again.
        endpoint = endpoints.create_endpoint(
            tenant_id,
            connector_id=connector_id,
            queue_url=queue["url"],
            secret_arn=secret_arn,
            profile=declared.profile,
        )
        if endpoint.existing:
            endpoints.delete_endpoint(tenant_id, endpoint.endpoint_id)
            endpoint = endpoints.create_endpoint(
                tenant_id,
                connector_id=connector_id,
                queue_url=queue["url"],
                secret_arn=secret_arn,
                profile=declared.profile,
            )
        run.created["webhookEndpointId"] = endpoint.endpoint_id
        run.created["webhookEndpointUrl"] = endpoint.url
        # 4. The profile's context, now that the endpoint's own address is known (E4, E6).
        context = render_profile_context(
            declaration,
            {
                "endpoint_url": endpoint.url,
                "connector_short_id": names.short_id(connector_id),
                "aws_account_id": prov.account_id,
                "role_name": names.role(connector_id),
                "settings": config_of(item),
            },
        )
        if context:
            endpoints.set_endpoint_profile_context(tenant_id, endpoint.endpoint_id, context)
        # 5. The control worker's hooks variables (merged, never a new map).
        push_worker_config(
            {"connector_id": connector_id, "lambda_function_name": function_name},
            None,
            set_variables={
                hooks.HOOKS_QUEUE_URL_VARIABLE: queue["url"],
                hooks.ENDPOINT_URL_VARIABLE: endpoint.url,
                **(
                    {hooks.KEY_SECRET_ARN_VARIABLE: secret_arn}
                    if run.created.get("webhookKeySecretArn")
                    else {}
                ),
            },
            pre_wait=ACTIVATION_PRE_WAIT,
            lambda_client_resolver=lambda _item: prov.lambda_client,
        )
        # 6. The mapping that feeds the control worker from the hooks queue.
        mapping = prov.create_hooks_event_source_mapping(
            queue_arn=queue["arn"], function_name=function_name
        )
        run.created["hooksMappingUUID"] = mapping
        prov.set_hooks_mapping_enabled(mapping, enabled=True)

    return step
