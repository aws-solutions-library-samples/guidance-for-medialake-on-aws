"""Connector infrastructure provisioning, callable from a route or a worker.

Provisioning is ~190 lines of satellite mapping, Lambda/SQS/DLQ/rule/role/alarm
creation, key renaming, teardown registration and connectivity gating. It lived
inline in ``POST /connectors``, where it is bounded by API Gateway's 29-second
cap: a create that exceeds it leaves the caller with a timeout and no way to
learn whether provisioning finished, and no second path exists to find out.

Extracted here so exactly one implementation serves both callers:

1. ``POST /connectors`` — the synchronous path, behaviour unchanged;
2. ``workers/provision/handler.py`` — invoked asynchronously with
   ``{"tenantId", "connectorId"}``, for seeded connectors and for creates too
   slow to finish in the request.

Two callers rather than two implementations is the point. A copy would drift,
and the copy that drifts is the one nobody watches.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import Any

import boto3
from domain import lifecycle_events, route_refilter
from domain import provisioning as run_state
from domain import webhook_lifecycle as hooks
from domain.connectivity import connectivity_passed
from domain.declaration import (
    ConfigInvalid,
    declaration_of,
    endpoint_made_at_create,
    uses_store_webhook,
)
from domain.route_refilter import ROUTE_PATTERN_VERSION
from domain.route_refilter import VERSION_FIELD as ROUTE_VERSION_FIELD
from domain.storage_identity import StorageOverlap
from domain.worker_settings import (
    DEPLOYMENT_NAME_VARIABLE,
    check_deliverable,
    check_environment,
    config_of,
    environment_with_settings,
)
from infra import connector_outbox, satellite_directory
from infra.connector_plans import (
    POLL_PLAN,
    QUEUE_PLAN,
    PlanRun,
    PollWorkerSpec,
    QueueWorkerSpec,
    WorkerFunctionsSpec,
    counted_steps,
    created_hook,
    function_queue_arns,
    function_queue_variables,
    run_plan,
    step_hook,
    worker_function_queues,
    worker_functions,
)
from infra.deployment_facts import landing_bucket_kms_key_arn
from infra.landing_plan import LandingWorkerSpec, landing_grants, landing_plan
from shared_utilities import publish_realtime
from shared_utilities.event_constants import EventSources
from shared_utilities.live_sources.metrics import DEFAULT_NAMESPACE as CONNECTOR_METRICS_NAMESPACE
from shared_utilities.live_sources.metrics import NAMESPACE_ENV as METRICS_NAMESPACE_VARIABLE
from shared_utilities.sdk_retry import with_sdk_retry_env
from shared_utilities.service_urls import base_url_configured, get_base_url

from handler import (
    _parse_lambda_layers,
    logger,
    provisioner,
    recording,
    repository,
)
from provisioner import CONNECTOR_ROLE_BOUNDARY_ENV, ConnectorProvisioner

CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")


def is_landing(declaration) -> bool:
    """Whether the declaration asks for the landing shape: a bucket Media Lake makes."""
    return declaration.landing_bucket is not None


def plan_keys_for(declaration) -> list[str]:
    """The building steps a run of this declaration's shape goes through, in order.

    The shape comes from what the declaration declares (a landing bucket, then the
    ``poll`` capability), never from the type's name. A landing type has an endpoint step
    when it declares ``notify``.
    """
    if is_landing(declaration):
        return counted_steps(landing_plan(endpoint=endpoint_made_at_create(declaration)))
    return counted_steps(POLL_PLAN if declaration.supports("poll") else QUEUE_PLAN)


def new_run_id() -> str:
    return uuid.uuid4().hex


def publish_progress(connector_id: str, tenant_id: str, status: str, stored: dict) -> None:
    """Push the run's state on the tenant channel. The record is the truth, so a push
    that fails is logged and never fails the run."""
    try:
        publish_realtime(
            source=EventSources.CONNECTORS,
            tenant_id=tenant_id,
            channels=[run_state.tenant_channel(tenant_id)],
            message_type=run_state.MESSAGE_TYPE,
            payload=run_state.frame(connector_id, status, stored),
            coalesce_key=connector_id,
        )
    except Exception as exc:  # noqa: BLE001 — a missed frame is read from the record
        logger.warning(
            "Provisioning frame not published",
            extra={"connector_id": connector_id, "error": str(exc)},
        )


class ConnectorErased(Exception):
    """The connector's row is gone mid-run: its tenant was erased (or the row deleted).

    Not a provisioning failure: nothing is recorded against a record that no longer
    exists. The run deletes whatever it built (:func:`release_after_erasure`) and stops;
    the provisioning worker answers ``skipped`` instead of retrying.
    """


def _row_still_there(written: dict | None, connector_id: str) -> None:
    """Raise :class:`ConnectorErased` when a write on the connector's row was refused.

    ``update_connector`` is conditional on the row existing and answers ``None`` when
    it does not. A tenant erasure deletes the row, so this is how a run learns, before
    and after each resource-creating step, that it must stop.
    """
    if written is None:
        raise ConnectorErased(connector_id)


class ProvisioningRun:
    """Writes a run's progress on the connector record and pushes it.

    Before each step :meth:`step` writes the record's ``provisioning`` block (the truth)
    and publishes a ``connector.provisioning`` frame (the push). :meth:`final_block` is
    the block the activation write carries, so the record leaves ``provisioning`` and
    reads ``succeeded`` in one write; :meth:`failed` marks the run ``failed``.
    """

    def __init__(
        self, *, tenant_id: str, connector_id: str, user_id: str, item: dict, plan_keys: list[str]
    ):
        self.tenant_id = tenant_id
        self.connector_id = connector_id
        self.user_id = user_id
        self.item = item
        stored = run_state.of(item)
        self.total = int(stored.get("total_steps") or 0) or run_state.total_steps(plan_keys)
        self.step_keys = list(stored.get("step_keys") or []) or (
            run_state.step_keys_for(plan_keys) if plan_keys else []
        )
        now = datetime.now(UTC).isoformat()
        # The create route minted the run (id, start, step 1); a record written without
        # it (the managed-intake seeder) starts one here.
        self.run_id = str(stored.get("run_id") or new_run_id())
        self.started_at = str(stored.get("started_at") or now)
        self.claimed_at = str(stored.get("claimed_at") or "")
        self.number = 1
        self.key = run_state.RECORD
        self._ahead = 1

    def plan(self, plan_keys: list[str]) -> None:
        """The shape is known: the run's total is its plan plus the steps around it."""
        self.total = run_state.total_steps(plan_keys)
        self.step_keys = run_state.step_keys_for(plan_keys)

    def _block(self, state: str, error: dict | None = None) -> dict:
        return run_state.block(
            state=state,
            step=self.number,
            total=self.total,
            step_key=self.key,
            started_at=self.started_at,
            updated_at=datetime.now(UTC).isoformat(),
            run_id=self.run_id,
            claimed_at=self.claimed_at,
            error=error,
            step_keys=self.step_keys,
        )

    def step(self, key: str) -> None:
        """Record that ``key`` is starting: the next step number, written and pushed."""
        self._ahead += 1
        self.number = min(self._ahead, self.total)
        self.key = key
        block = self._block(run_state.RUNNING)
        # The write is the run's check that its connector still exists: raising here, before
        # the step builds anything, fails the plan and rolls back what it has made so far.
        _row_still_there(
            repository.update_connector(
                self.tenant_id, self.connector_id, {"provisioning": block}, self.user_id
            ),
            self.connector_id,
        )
        self.item["provisioning"] = block
        publish_progress(
            self.connector_id, self.tenant_id, str(self.item.get("status") or ""), block
        )

    def final_block(self) -> dict:
        """The ``succeeded`` block, for the write that sets the final status."""
        self.number, self.key = self.total, run_state.FINISH
        return self._block(run_state.SUCCEEDED)

    def succeeded(self, block: dict) -> None:
        self.item["provisioning"] = block
        publish_progress(
            self.connector_id, self.tenant_id, str(self.item.get("status") or ""), block
        )

    def failed(self, code: str, message: str) -> None:
        """Mark the run ``failed``: status ``error``, the block with its error, one frame."""
        block = self._block(run_state.FAILED, {"code": code, "message": message})
        try:
            repository.update_connector(
                self.tenant_id,
                self.connector_id,
                {"status": "error", "provisioning": block},
                self.user_id,
            )
        except Exception as exc:  # noqa: BLE001 — the failure being recorded is the news
            logger.error(
                "Provisioning failure not recorded",
                extra={"connector_id": self.connector_id, "error": str(exc)},
            )
            return
        self.item["status"] = "error"
        self.item["provisioning"] = block
        publish_progress(self.connector_id, self.tenant_id, "error", block)


class ProvisioningError(Exception):
    """A provisioning failure already classified for the caller.

    Carries the HTTP shape the create route used to return inline, so moving the
    flow out of the route does not change any status code or error code. A worker
    ignores ``http_status`` and reads ``code``.
    """

    http_status = 500
    code = "PROVISIONING_FAILED"
    #: Whether running the same provisioning again could succeed. A missing or
    #: undeclared version and invalid settings are prerequisites, not faults.
    retryable = True


class NoWorkerVersionError(ProvisioningError):
    """No published Worker version exists for the connector type.

    A 409 rather than a 500: nothing is broken, a prerequisite is absent, and the
    caller fixes it by publishing a version — not by retrying.
    """

    http_status = 409
    code = "NO_WORKER_VERSION"
    retryable = False


class NoIngestVersionError(ProvisioningError):
    """The ingest package a landing type pins is not published.

    A 409 for the same reason as :class:`NoWorkerVersionError`: a prerequisite is
    absent, and the caller fixes it by publishing that version, not by retrying.
    """

    http_status = 409
    code = "NO_INGEST_VERSION"
    retryable = False


class ProvisioningFailedError(ProvisioningError):
    """Infrastructure creation failed and was rolled back."""

    http_status = 500
    code = "PROVISIONING_FAILED"


class UndeclaredVersionError(ProvisioningError):
    """The version that would be deployed does not declare its settings.

    Nothing could validate or deliver the connector's settings, so nothing is built.
    """

    http_status = 409
    code = "UNDECLARED_VERSION"
    retryable = False


class InvalidSettingsError(ProvisioningError):
    """The stored settings do not satisfy the declaration of the version to deploy.

    Reached by connectors written without the API's validation (the managed-intake
    seeder); the API refuses such settings before a record exists.
    """

    http_status = 400
    code = "INVALID_CONFIG"
    retryable = False


def release_after_erasure(*, tenant_id: str, connector_id: str, item: dict) -> None:
    """Delete what a run built for a connector whose row is gone, and its schedule.

    The plan's own rollback already deleted what a failed step had made; this covers the
    steps that finished (the connector record names them in ``item``) and, for a run that
    never reached a name, the resources the registry rows record as each is made
    (``clear_unfinished_build``). It is the teardown ``DELETE /connectors/{id}`` and the
    tenant erasure run, idempotent, so a second pass over what is gone is harmless.

    Best-effort: a run that cannot finish the cleanup logs an error naming the connector
    and leaves the registry rows of what remains, so the uninstall sweeper finds it.
    """
    from routes.manage_connectors import teardown_connector_runtime  # noqa: PLC0415

    try:
        retained = teardown_connector_runtime(tenant_id, connector_id, item)
        provisioner.remove_scheduled_sync(connector_id)
        _deregister_connector_schedule(tenant_id=tenant_id, connector_id=connector_id)
    except Exception as exc:  # noqa: BLE001 — the run is stopping either way
        logger.error(
            "A provisioning run for an erased connector could not delete what it built",
            extra={"connector_id": connector_id, "error": str(exc)},
        )
        return
    if retained:
        logger.error(
            "A provisioning run for an erased connector left resources behind",
            extra={"connector_id": connector_id, "resources": sorted(r[1] for r in retained)},
        )


def _listed(value) -> list[str]:
    """A comma-joined resource list as recorded (``a,b``), without empties."""
    return [v for v in str(value or "").split(",") if v]


def _connector_registry():
    """Build a RuntimeResourceRegistry bound to the connectors table, or None."""
    if not CONNECTORS_TABLE:
        return None
    try:
        from shared_utilities.runtime_registry import RuntimeResourceRegistry

        return RuntimeResourceRegistry(table_name=CONNECTORS_TABLE, region=AWS_REGION)
    except Exception:  # noqa: BLE001 — registry is best-effort
        return None


def _connector_role_boundary_for(role_arn: str) -> str:
    """The boundary a connector role carries: set for this account's roles, else ``""``.

    A satellite connector's role lives in the satellite account and is capped by that
    account's own boundary, which this deployment does not own.
    """
    parts = role_arn.split(":")
    role_account = parts[4] if len(parts) > 5 else ""
    if not role_account or role_account != os.environ.get("AWS_ACCOUNT_ID", ""):
        return ""
    return os.environ.get(CONNECTOR_ROLE_BOUNDARY_ENV, "")


#: One runtime resource to record: ``(resource_type, physical_id, arn, extra fields)``.
_Row = tuple[str, str, str, dict]


def _runtime_rows(resources: dict) -> list[_Row]:
    """The registry rows of the resources named in ``resources`` (snake_case keys).

    Pure: it reads the record's (or the plan's) fields and answers what to register, so a
    partial set (the one resource a plan step just made) and the full set (the finished
    build) go through the same mapping.
    """
    from shared_utilities.runtime_registry import ResourceType

    rows: list[_Row] = []

    def _row(resource_type, physical_id, arn="", **fields):
        if physical_id:
            rows.append((resource_type, physical_id, arn, fields))

    lambda_name = resources.get("lambda_function_name", "")
    _row(ResourceType.LAMBDA, lambda_name, resources.get("lambda_function_arn", ""))
    # The ingest Lambda's log group. Lambda creates it on first invocation and
    # does NOT delete it with the function, so without this row it outlives
    # every teardown. Ordered ahead of the function by DELETION_ORDER
    # (log_group 15 < lambda 20), which is correct: the writer goes last.
    if lambda_name:
        _row(ResourceType.LOG_GROUP, f"/aws/lambda/{lambda_name}")
    # A landing connector's second function, the ingest function, and its log group.
    ingest_name = resources.get("ingest_function_name", "")
    _row(ResourceType.LAMBDA, ingest_name, resources.get("ingest_function_arn", ""))
    if ingest_name:
        _row(ResourceType.LOG_GROUP, f"/aws/lambda/{ingest_name}")
    # BOTH event source mappings. The DLQ escalator mapping is a second,
    # independent ESM (queue -> escalator) that was stored on the connector
    # record but never registered, so nothing tore it down.
    _row(ResourceType.EVENT_SOURCE_MAPPING, resources.get("event_source_mapping_uuid", ""))
    _row(ResourceType.EVENT_SOURCE_MAPPING, resources.get("dlq_escalator_mapping_uuid", ""))
    # Connector rules live on the DEFAULT bus (the provisioner's put_rule
    # passes no EventBusName), so no event_bus_name is recorded and the
    # sweeper's default is correct. Contrast pipelines, whose rules are on
    # the deployment's custom bus and MUST carry it.
    _row(ResourceType.EVENTBRIDGE_RULE, resources.get("event_bridge_rule_name", ""))
    # EventsV2 subscribers replace the rule where the deployment runs V2.
    for arn in _listed(resources.get("event_bridge_subscriber_arns")):
        _row(ResourceType.EVENTSV2_SUBSCRIBER, arn)
    # SQS queues — store the URL in extra so the sweeper can delete directly. A queue
    # recorded the moment it is made is known by its URL alone.
    for url_key, arn_key in (
        ("sqs_queue_url", "sqs_queue_arn"),
        ("dlq_tier1_url", "dlq_tier1_arn"),
        ("dlq_tier2_url", "dlq_tier2_arn"),
        # A landing connector's hooks queues (named by URL: their ARNs are not recorded).
        (hooks.HOOKS_QUEUE_URL_FIELD, ""),
        (hooks.HOOKS_DLQ_URL_FIELD, ""),
    ):
        arn = resources.get(arn_key, "")
        url = resources.get(url_key, "")
        name = arn.split(":")[-1] if arn else url.rsplit("/", 1)[-1]
        _row(
            ResourceType.SQS_QUEUE,
            name,
            arn,
            extra={"queue_url": url} if url else {},
        )
    _row(ResourceType.EVENT_SOURCE_MAPPING, resources.get(hooks.HOOKS_MAPPING_FIELD, ""))
    # The key secret is registered by its name, which is the ARN without its random suffix.
    key_arn = str(resources.get(hooks.KEY_SECRET_ARN_FIELD) or "")
    if ":secret:" in key_arn:
        _row(ResourceType.SECRET, key_arn.split(":secret:", 1)[1].rsplit("-", 1)[0], key_arn)
    role_arn = resources.get("connector_role_arn", "") or ""
    _row(
        ResourceType.IAM_ROLE,
        role_arn.split("/")[-1],
        role_arn,
        # A same-account role carries the stack-owned boundary; recording it is
        # what lets the sweeper delete the role before the policy at teardown.
        permissions_boundary_arn=_connector_role_boundary_for(role_arn),
    )
    for alarm in [resources.get("error_alarm_name", ""), *resources.get("alarm_names", [])]:
        _row(ResourceType.CLOUDWATCH_ALARM, alarm)
    # Declared worker functions: each function, its log group, its mapping, and both
    # of its queues (URL in extra, as for the ingestion queue).
    for name in _listed(resources.get("worker_function_names")):
        _row(ResourceType.LAMBDA, name)
        _row(ResourceType.LOG_GROUP, f"/aws/lambda/{name}")
    for mapping_uuid in _listed(resources.get("worker_function_mapping_uuids")):
        _row(ResourceType.EVENT_SOURCE_MAPPING, mapping_uuid)
    for url in _listed(resources.get("worker_function_queue_urls")):
        _row(ResourceType.SQS_QUEUE, url.rsplit("/", 1)[-1], extra={"queue_url": url})
    # A poll connector's tick schedule (default group; recorded explicitly, as for
    # the scheduled sync, so the sweeper never addresses the wrong group).
    _row(
        ResourceType.SCHEDULER_SCHEDULE,
        resources.get("tick_schedule_name", ""),
        extra={"group_name": "default"},
    )
    return rows


def _write_rows(
    registry,
    rows: list[_Row],
    *,
    tenant_id: str,
    connector_id: str,
    user_id: str,
    region: str = "",
    account_id: str = "",
) -> None:
    for resource_type, physical_id, arn, fields in rows:
        registry.register(
            tenant_id=tenant_id,
            service="connectors",
            resource_type=resource_type,
            physical_id=physical_id,
            arn=arn,
            region=region or AWS_REGION,
            account_id=account_id,
            parent_entity_id=connector_id,
            created_by=user_id,
            **fields,
        )


def _register_connector_runtime_resources(
    *,
    tenant_id: str,
    connector_id: str,
    resources: dict,
    user_id: str,
) -> None:
    """Record runtime-created connector resources for teardown sweeping.

    Best-effort: never fails connector creation. Read by the DeprovisionStack
    sweeper on ``cdk destroy`` to remove resources CloudFormation does not own
    (per-connector Lambda and its log group, SQS queues, EventBridge rule,
    alarms, IAM role and both event source mappings).

    A build records each resource as it is made (:class:`EagerRegistration`); this runs
    again at the end with the full set, which is idempotent and adds the ARNs.
    """
    registry = _connector_registry()
    if registry is None:
        return
    try:
        _write_rows(
            registry,
            _runtime_rows(resources),
            tenant_id=tenant_id,
            connector_id=connector_id,
            user_id=user_id,
            region=resources.get("satellite_region") or "",
            account_id=resources.get("satellite_account_id", ""),
        )
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning(
            "Failed to register connector runtime resources",
            extra={"connector_id": connector_id, "error": str(exc)},
        )


#: The plan's keys (``run.created`` / ``run.result``) and the record fields they become.
#: The provisioner answers camelCase; the record, and :func:`_runtime_rows`, read snake_case.
INFRA_KEY_RENAMES = {
    "sqsQueueUrl": "sqs_queue_url",
    "sqsQueueArn": "sqs_queue_arn",
    "dlqTier1Url": "dlq_tier1_url",
    "dlqTier1Arn": "dlq_tier1_arn",
    "eventBridgeRuleName": "event_bridge_rule_name",
    "eventBridgeSubscriberArns": "event_bridge_subscriber_arns",
    "eventSourceMappingUUID": "event_source_mapping_uuid",
    "dlqEscalatorMappingUUID": "dlq_escalator_mapping_uuid",
    "lambdaFunctionName": "lambda_function_name",
    "deployedVersion": "deployed_version",
    "connectorRoleArn": "connector_role_arn",
    "errorAlarmName": "error_alarm_name",
    "satelliteRegion": "satellite_region",
    "satelliteAccountId": "satellite_account_id",
    "alarmNames": "alarm_names",
    "lambdaFunctionArn": "lambda_function_arn",
    # The landing shape's own: the ingest function, the bucket, and the endpoint's
    # hooks. The hooks fields are the ones webhook mode keeps (``webhook_lifecycle``).
    "ingestFunctionName": "ingest_function_name",
    "ingestFunctionArn": "ingest_function_arn",
    "landingBucketName": "landing_bucket_name",
    "landingBucketRegion": "landing_bucket_region",
    "hooksQueueUrl": hooks.HOOKS_QUEUE_URL_FIELD,
    "hooksDlqUrl": hooks.HOOKS_DLQ_URL_FIELD,
    "hooksMappingUUID": hooks.HOOKS_MAPPING_FIELD,
    "webhookKeySecretArn": hooks.KEY_SECRET_ARN_FIELD,
    "webhookEndpointId": hooks.ENDPOINT_ID_FIELD,
    "webhookEndpointUrl": hooks.ENDPOINT_URL_FIELD,
}


class EagerRegistration:
    """Records each resource of a build for the sweeper the moment the plan makes it.

    Registering only when the build ends leaves nothing recorded for a build that is
    killed part-way (its worker times out or is recycled): the next run, a delete and
    the uninstall sweeper would never find what it made. Passed to
    :func:`connector_plans.created_hook`, it is called with each key a step writes.

    Best-effort like every registration: a bookkeeping failure never fails the build.
    """

    def __init__(
        self,
        *,
        tenant_id: str,
        connector_id: str,
        user_id: str,
        region: str = "",
    ) -> None:
        self._region = region
        self._tenant_id = tenant_id
        self._connector_id = connector_id
        self._user_id = user_id
        #: ``(resource_type, physical_id)`` this run recorded.
        self.recorded: set[tuple[str, str]] = set()

    def __call__(self, key: str, value: Any) -> None:
        field_name = (
            INFRA_KEY_RENAMES.get(key)
            or POLL_KEY_FIELDS.get(key)
            or WORKER_FUNCTION_FIELDS.get(key)
        )
        registry = _connector_registry()
        if not field_name or not value or registry is None:
            return
        try:
            rows = _runtime_rows({field_name: value})
            _write_rows(
                registry,
                rows,
                tenant_id=self._tenant_id,
                connector_id=self._connector_id,
                user_id=self._user_id,
                region=self._region,
            )
            self.recorded.update((str(r[0]), r[1]) for r in rows)
        except Exception as exc:  # noqa: BLE001 — best-effort
            logger.warning(
                "Failed to register a resource as it was made",
                extra={"connector_id": self._connector_id, "key": key, "error": str(exc)},
            )

    def forget_rolled_back(self, failure: BaseException) -> None:
        """Drop the rows of what the in-process rollback deleted.

        The rollback deletes everything the plan made, except what it could not
        (``retained_resources`` on the failure); those rows stay for the sweeper.
        """
        retained = {(str(t), p) for t, p in getattr(failure, "retained_resources", None) or []}
        registry = _connector_registry()
        if registry is None:
            return
        for resource_type, physical_id in sorted(self.recorded - retained):
            try:
                registry.deregister(
                    tenant_id=self._tenant_id,
                    service="connectors",
                    resource_type=resource_type,
                    physical_id=physical_id,
                )
            except Exception as exc:  # noqa: BLE001 — best-effort
                logger.warning(
                    "Failed to deregister a rolled-back resource",
                    extra={"connector_id": self._connector_id, "error": str(exc)},
                )


#: Registry types a killed build's cleanup hands to ``deprovision_connector`` or that it
#: deletes by the connector's own deterministic names (role, alarm, log groups).
_BUILD_ROW_TYPES = frozenset(
    {
        "sqs_queue",
        "lambda",
        "log_group",
        "event_source_mapping",
        "eventbridge_rule",
        "eventsv2_subscriber",
        "scheduler_schedule",
        "iam_role",
        "cloudwatch_alarm",
        # A landing connector's endpoint key, made in the create run.
        "secret",
    }
)


def _registered_rows(registry, tenant_id: str, connector_id: str) -> list[dict]:
    """Every registry row of one connector, read to the last page.

    A failed read raises: a caller that deletes must not read it as "nothing there".
    """
    from boto3.dynamodb.conditions import Attr, Key  # noqa: PLC0415
    from shared_utilities.runtime_registry import (  # noqa: PLC0415
        RESOURCE_SK_PREFIX,
        build_tenant_pk,
    )

    query: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(build_tenant_pk(tenant_id))
        & Key("SK").begins_with(f"{RESOURCE_SK_PREFIX}#connectors#"),
        "FilterExpression": Attr("parent_entity_id").eq(connector_id),
    }
    rows: list[dict] = []
    while True:
        page = registry.table.query(**query)
        rows.extend(page.get("Items", []))
        if not page.get("LastEvaluatedKey"):
            return rows
        query["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _created_from_rows(
    prov, connector_id: str, rows: list[dict], bucket_name: str
) -> tuple[dict, set[tuple[str, str]]]:
    """What ``deprovision_connector`` reads, rebuilt from registry rows, and the rows it covers.

    A queue or function is told apart by the connector's own deterministic names; a row
    that is none of them (a webhook-mode queue, say) is left alone, so it is not in the
    covered set and its row stays. The role, the error alarm and the functions' log groups
    are deleted by name whatever ``created`` holds.
    """
    names = prov._names
    fn_prefix = f"{names.base(connector_id)}-fn-"
    created: dict[str, Any] = {}
    covered: set[tuple[str, str]] = set()

    def _add(key: str, value: str) -> None:
        created[key] = ",".join([*_listed(created.get(key)), value])

    for row in rows:
        kind, physical_id = str(row.get("resource_type")), str(row.get("physical_id") or "")
        extra = row.get("extra") or {}
        handled = True
        if kind == "sqs_queue" and extra.get("queue_url"):
            url = str(extra["queue_url"])
            if physical_id == names.ingestion_queue(connector_id):
                created["sqsQueueUrl"] = url
            elif physical_id == names.dlq_tier1(connector_id):
                created["dlqTier1Url"] = url
            elif physical_id.startswith(fn_prefix):
                _add("workerFunctionQueueUrls", url)
            elif physical_id == names.hooks_queue(connector_id):
                created["hooksQueueUrl"] = url
            elif physical_id == names.hooks_dlq(connector_id):
                created["hooksDlqUrl"] = url
            else:
                handled = False
        elif kind == "secret":
            handled = physical_id.endswith(f"/connector/{connector_id}/webhook-key")
            if handled:
                created["webhookKeySecretArn"] = physical_id
        elif kind == "lambda":
            if physical_id == names.ingest_lambda(connector_id) and any(
                r.get("resource_type") == "lambda"
                and r.get("physical_id") == names.poll_lambda(connector_id)
                for r in rows
            ):
                # A landing connector has both: the ingest function is the second.
                created["ingestFunctionName"] = physical_id
            elif physical_id in (
                names.ingest_lambda(connector_id),
                names.poll_lambda(connector_id),
            ):
                created["lambdaFunctionName"] = physical_id
            elif physical_id.startswith(fn_prefix):
                _add("workerFunctionNames", physical_id)
            else:
                handled = False
        elif kind == "log_group":
            function = physical_id.removeprefix("/aws/lambda/")
            handled = function in (
                names.ingest_lambda(connector_id),
                names.poll_lambda(connector_id),
            ) or function.startswith(fn_prefix)
        elif kind == "event_source_mapping":
            _add("workerFunctionMappingUUIDs", physical_id)
        elif kind == "eventbridge_rule":
            created["eventBridgeRuleName"] = physical_id
        elif kind == "eventsv2_subscriber":
            _add("eventBridgeSubscriberArns", physical_id)
        elif kind == "scheduler_schedule":
            handled = physical_id == names.tick_schedule(connector_id)
            if handled:
                created["tickScheduleName"] = physical_id
        elif kind == "iam_role":
            handled = physical_id == names.role(connector_id)
        elif kind == "cloudwatch_alarm":
            handled = physical_id == names.error_alarm(connector_id)
        else:
            handled = False
        if handled:
            covered.add((kind, physical_id))
    if bucket_name:
        created["bucketName"] = bucket_name
    return created, covered


def clear_unfinished_build(
    prov, *, tenant_id: str, connector_id: str, bucket_name: str = ""
) -> list[tuple[str, str]]:
    """Delete what an earlier build of this connector recorded and never finished.

    A build that was killed part-way (a recycled worker, a timeout) leaves resources the
    connector record does not name, because the record is written when the build ends.
    Their registry rows (:class:`EagerRegistration`) are the only trace. Called before a
    retry builds again (the names are fixed, so creating over them would conflict) and
    by a delete of a connector that never finished building.

    Returns what could not be deleted as ``(resource_type, physical_id)``; those rows stay
    for the uninstall sweeper, every other row is removed. A satellite's resources are
    not in this account's registry, so nothing is done for one.
    """
    registry = _connector_registry()
    if registry is None or getattr(prov, "_is_satellite", False):
        return []
    rows = _registered_rows(registry, tenant_id, connector_id)
    rows = [r for r in rows if str(r.get("resource_type")) in _BUILD_ROW_TYPES]
    if not rows:
        return []
    created, covered = _created_from_rows(prov, connector_id, rows, bucket_name)
    retained = {(str(t), p) for t, p in prov.deprovision_connector(connector_id, created) or []}
    for row in rows:
        key = (str(row.get("resource_type")), str(row.get("physical_id")))
        if key in retained or key not in covered:
            continue
        registry.deregister(
            tenant_id=tenant_id,
            service="connectors",
            resource_type=key[0],
            physical_id=key[1],
        )
    logger.warning(
        "Cleared the resources of an unfinished build",
        extra={
            "connector_id": connector_id,
            "rows": len(rows),
            "retained": sorted(p for _, p in retained),
        },
    )
    return sorted(retained)


def _register_rollback_leftovers(
    *, tenant_id: str, connector_id: str, user_id: str, failure: BaseException
) -> None:
    """Record what a failed provisioning's rollback could not delete (best-effort).

    The provisioner attaches them to the failure it re-raises; without a row the
    uninstall sweeper would never find them.
    """
    # ``provisioner.RETAINED_ATTRIBUTE`` (named literally: tests stand in a provisioner).
    retained = getattr(failure, "retained_resources", None) or []
    registry = _connector_registry()
    if registry is None or not retained:
        return
    for resource_type, physical_id in retained:
        try:
            registry.register(
                tenant_id=tenant_id,
                service="connectors",
                resource_type=resource_type,
                physical_id=physical_id,
                region=AWS_REGION,
                parent_entity_id=connector_id,
                created_by=user_id,
                extra={"group_name": "default"} if resource_type == "scheduler_schedule" else None,
            )
        except Exception as exc:  # noqa: BLE001 — best-effort
            logger.warning(
                "Failed to register a rollback leftover",
                extra={"connector_id": connector_id, "physical_id": physical_id, "error": str(exc)},
            )
    logger.warning(
        "Provisioning rollback left resources behind; registered for teardown",
        extra={"connector_id": connector_id, "resources": [p for _, p in retained]},
    )


def _scheduled_sync_name(connector_id: str) -> str:
    """Rebuild the scheduled-sync schedule name from the deployment naming rules.

    Routed through :class:`ConnectorResourceNames` rather than reassembled inline
    so the deregistration key cannot drift from the name the provisioner used to
    create the schedule — a drift that would leave a live schedule with no
    registry row pointing at it.
    """
    from domain.naming import ConnectorResourceNames  # noqa: PLC0415

    return ConnectorResourceNames.from_env().scheduled_sync(connector_id)


def _register_connector_schedule(
    *,
    tenant_id: str,
    connector_id: str,
    schedule_name: str,
    user_id: str,
) -> None:
    """Record the connector's scheduled-sync schedule for teardown (best-effort).

    ``group_name`` is recorded explicitly even though it is ``default``: the
    sweeper's deleter defaults to ``default`` when the field is absent, so an
    unrecorded group silently addresses the wrong one the day this moves to a
    dedicated group.
    """
    registry = _connector_registry()
    if registry is None or not schedule_name:
        return
    try:
        from shared_utilities.runtime_registry import ResourceType

        registry.register(
            tenant_id=tenant_id,
            service="connectors",
            resource_type=ResourceType.SCHEDULER_SCHEDULE,
            physical_id=schedule_name,
            region=AWS_REGION,
            parent_entity_id=connector_id,
            created_by=user_id,
            extra={"group_name": "default"},
        )
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning(
            "Failed to register connector schedule for teardown",
            extra={"connector_id": connector_id, "error": str(exc)},
        )


def _deregister_connector_schedule(*, tenant_id: str, connector_id: str) -> None:
    """Drop the scheduled-sync registry row after the schedule is removed."""
    registry = _connector_registry()
    if registry is None:
        return
    try:
        from shared_utilities.runtime_registry import ResourceType

        registry.deregister(
            tenant_id=tenant_id,
            service="connectors",
            resource_type=ResourceType.SCHEDULER_SCHEDULE,
            physical_id=_scheduled_sync_name(connector_id),
        )
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning(
            "Failed to deregister connector schedule",
            extra={"connector_id": connector_id, "error": str(exc)},
        )


def apply_full_sync_schedule(
    *,
    tenant_id: str,
    connector_id: str,
    bucket_name: str,
    schedule: str | None,
    user_id: str,
) -> None:
    """Schedule the connector's full sync (six cron fields), or remove the schedule.

    The ``fullSyncSchedule`` setting is one the platform acts on itself: the sync it
    schedules is the platform's, whatever the type. Raises when the schedule cannot be
    created, so the caller can refuse the change rather than report it applied.
    """
    if schedule:
        sync_lambda_arn = os.environ.get("SYNC_LAMBDA_ARN", "")
        scheduler_role_arn = os.environ.get("SCHEDULER_ROLE_ARN", "")
        if not (sync_lambda_arn and scheduler_role_arn):
            raise RuntimeError("scheduled sync is not configured in this deployment")
        # Replace, not add: an edited expression must not leave the old schedule firing.
        provisioner.remove_scheduled_sync(connector_id)
        schedule_name = provisioner.provision_scheduled_sync(
            connector_id,
            schedule,
            sync_lambda_arn,
            scheduler_role_arn,
            tenant_id=tenant_id,
            bucket_name=bucket_name,
        )
        _register_connector_schedule(
            tenant_id=tenant_id,
            connector_id=connector_id,
            schedule_name=schedule_name,
            user_id=user_id,
        )
        return
    provisioner.remove_scheduled_sync(connector_id)
    _deregister_connector_schedule(tenant_id=tenant_id, connector_id=connector_id)


def poll_role_inputs(item: dict, declaration) -> dict:
    """The inputs of a poll connector's role policy, read once for provisioning and refresh.

    The integrations its settings name (``integration_reference`` parameters), its
    partition of the connectors table, and the platform routes it calls: the assets API
    (``ASSET_API_EXECUTE_ARN``) and the integrations resolve route
    (``INTEGRATION_API_EXECUTE_ARN``; derived from the assets ARN's API stage when the
    deployment does not set it).
    """
    from domain import webhook_lifecycle  # noqa: PLC0415
    from domain.keys import connector_pk  # noqa: PLC0415
    from domain.naming import ConnectorResourceNames  # noqa: PLC0415
    from domain.published_events import published_detail_types  # noqa: PLC0415

    asset_arn = os.environ.get("ASSET_API_EXECUTE_ARN", "")
    integration_arn = os.environ.get("INTEGRATION_API_EXECUTE_ARN", "")
    api_stage_arn = asset_arn.split("/*/assets", 1)[0] if "/*/assets" in asset_arn else ""
    if not integration_arn and api_stage_arn:
        integration_arn = api_stage_arn + "/POST/integrations/*/resolve"
    # A worker that runs its own sync (worker engine) reports it, on its own
    # connector's route only.
    report_arns = (
        [f"{api_stage_arn}/POST/connectors/{item['connector_id']}/sync/*/report"]
        if api_stage_arn and declaration.supports("sync")
        else []
    )
    return {
        "state_pk": connector_pk(str(item.get("tenant_id") or ""), str(item["connector_id"])),
        "connectors_table": CONNECTORS_TABLE,
        "integration_ids": declaration.integration_references(config_of(item)),
        "execute_api_arns": [asset_arn, integration_arn, *report_arns],
        "integrations_cmk_arn": os.environ.get("INTEGRATIONS_CMK_ARN", ""),
        # The declared worker functions' queues (by name: they may not exist yet when an
        # upgrade refreshes the role before it builds them).
        "function_queue_arns": function_queue_arns(
            provisioner, str(item["connector_id"]), declaration.functions
        ),
        # A worker that creates sources for its derived assets keeps a row per cut it
        # must drop once the cut is purged.
        "delete_rows": declaration.supports("create_derived_asset_sources"),
        # A worker that answers ``cleanup`` keeps state rows it updates and sweeps.
        "owns_state": declaration.supports("cleanup"),
        # Webhook mode: its own hooks queue and key secret, while the record names them
        # (activation writes the fields before it refreshes the role; deactivation
        # clears them before it does).
        "hooks_queue_arn": webhook_lifecycle.queue_arn_from_url(
            str(item.get(webhook_lifecycle.HOOKS_QUEUE_URL_FIELD) or "")
        ),
        "webhook_key_secret_name": (
            ConnectorResourceNames.from_env().webhook_key_secret(
                str(item.get("tenant_id") or ""), str(item["connector_id"])
            )
            if item.get(webhook_lifecycle.KEY_SECRET_ARN_FIELD)
            else ""
        ),
        # A worker that publishes its own events (the TAMS events): the platform
        # bus, and the detail types its type may publish there.
        **(
            {
                "event_bus_name": os.environ.get("EVENT_BUS_NAME", ""),
                "published_detail_types": published_detail_types(
                    str(item.get("connector_type") or ""), declaration.published_events
                ),
            }
            if declaration.supports("publish_events")
            else {}
        ),
    }


#: A poll connector's own plan key and the record field that keeps it.
POLL_KEY_FIELDS = {"tickScheduleName": "tick_schedule_name"}

#: The provisioner's worker-function keys and the record fields that keep them.
WORKER_FUNCTION_FIELDS = {
    "workerFunctionNames": "worker_function_names",
    "workerFunctionQueueUrls": "worker_function_queue_urls",
    "workerFunctionMappingUUIDs": "worker_function_mapping_uuids",
}


def _without_function_queues(inputs: dict) -> dict:
    """Provisioning derives the function queues itself from the functions it builds."""
    return {k: v for k, v in inputs.items() if k != "function_queue_arns"}


def worker_function_resources(item: dict) -> dict[str, str]:
    """A record's worker-function fields under the keys ``deprovision_connector`` reads."""
    return {
        camel: str(item[snake])
        for camel, snake in WORKER_FUNCTION_FIELDS.items()
        if item.get(snake)
    }


def _provision_poll_connector(
    *,
    tenant_id: str,
    user_id: str,
    item: dict,
    declaration,
    version_entry,
    deployed_version: str,
    progress: ProvisioningRun,
) -> dict:
    """Provision a connector whose version declares ``poll``: a worker Scheduler ticks.

    In this deployment's own account and region only. There is no queue, rule or
    event-source mapping to gate on connectivity: the connector is active once its
    schedule exists, and pausing it disables the schedule. Failures are the
    ``ProvisioningFailedError`` the S3 path raises, after the provisioner rolled back.
    """
    connector_id = item["connector_id"]
    template = version_entry.template or {}
    environment = template.get("environment") if isinstance(template, dict) else None
    required = (environment or {}).get("required") if isinstance(environment, dict) else None
    registration = EagerRegistration(
        tenant_id=tenant_id, connector_id=connector_id, user_id=user_id
    )
    try:
        # What an earlier, killed run of this connector left (see the queue shape).
        clear_unfinished_build(provisioner, tenant_id=tenant_id, connector_id=connector_id)
        with created_hook(registration), step_hook(progress.step):
            try:
                infra = provisioner.provision_poll_connector(
                    connector_id=connector_id,
                    tenant_id=tenant_id,
                    platform_api_base_url=get_base_url() if base_url_configured() else "",
                    connector_config=config_of(item),
                    version_s3_bucket=version_entry.s3_bucket,
                    version_s3_key=version_entry.s3_key,
                    deployed_version=deployed_version,
                    lambda_layers=_parse_lambda_layers(),
                    tick_role_arn=os.environ.get("CONNECTOR_TICK_ROLE_ARN", ""),
                    lambda_settings=template.get("lambda") if isinstance(template, dict) else None,
                    required_environment=[str(name) for name in required or []],
                    connector_type=str(item.get("connector_type") or ""),
                    functions=declaration.functions,
                    **_without_function_queues(poll_role_inputs(item, declaration)),
                )
            except Exception as plan_failure:
                registration.forget_rolled_back(plan_failure)
                raise
    except ConnectorErased:
        # Stopped by the step check: the plan rolled back its own resources already, and
        # ``provision_connector_infrastructure`` deletes the rest.
        raise
    except Exception as e:
        logger.error(
            "Failed to provision the poll connector",
            extra={"connector_id": connector_id, "error": str(e)},
        )
        _register_rollback_leftovers(
            tenant_id=tenant_id, connector_id=connector_id, user_id=user_id, failure=e
        )
        message = (
            "Connector infrastructure could not be set up. Any partially created "
            "resources were automatically rolled back. Please try again, or delete "
            "this connector and contact an administrator if the problem persists."
        )
        repository.update_connector(
            tenant_id, connector_id, {"status": "error", "status_message": str(e)}, user_id
        )
        raise ProvisioningFailedError(message) from e
    infra_snake = {
        "lambda_function_name": infra["lambdaFunctionName"],
        "lambda_function_arn": infra["lambdaFunctionArn"],
        "connector_role_arn": infra["connectorRoleArn"],
        "tick_schedule_name": infra["tickScheduleName"],
        **{
            snake: infra[camel]
            for camel, snake in WORKER_FUNCTION_FIELDS.items()
            if infra.get(camel)
        },
        "deployed_version": infra["deployedVersion"],
        "version_deployed_at": datetime.now(UTC).isoformat(),
        "connectivity_passed": True,
    }
    item.update(infra_snake)
    # The plan finished after the row was deleted (a tenant erasure): the caller deletes it all.
    _row_still_there(
        repository.update_connector(tenant_id, connector_id, infra_snake, user_id), connector_id
    )
    progress.step(run_state.REGISTER)
    _register_connector_runtime_resources(
        tenant_id=tenant_id, connector_id=connector_id, resources=infra_snake, user_id=user_id
    )
    # A poll connector has no queue, rule or event-source mapping to gate on: its worker
    # runs on its schedule, so the check passes with the schedule's existence.
    progress.step(run_state.CONNECTIVITY)
    progress.step(run_state.FINISH)
    final = progress.final_block()
    activation = {"status": "active", "status_message": "", "provisioning": final}
    _set_intake(tenant_id, user_id, item, activation)
    progress.succeeded(final)
    return {**infra_snake, **{k: v for k, v in activation.items() if k != "provisioning"}}


def landing_teardown_resources(item: dict) -> dict[str, str]:
    """A landing connector's record fields under the keys ``deprovision_connector`` reads.

    What the shared teardown must be given besides the queue and poll shapes' own: the
    ingest function, the hooks mapping, endpoint, queues and key, and the landing bucket
    (KEPT on a delete and answered as a retained resource). ``tenantId`` lets it revoke
    the endpoint. Empty for a connector that has none of these.
    """
    fields = {
        "ingestFunctionName": item.get("ingest_function_name"),
        "landingBucketName": item.get("landing_bucket_name"),
        "hooksMappingUUID": item.get(hooks.HOOKS_MAPPING_FIELD),
        "webhookEndpointId": item.get(hooks.ENDPOINT_ID_FIELD),
        "hooksQueueUrl": item.get(hooks.HOOKS_QUEUE_URL_FIELD),
        "hooksDlqUrl": item.get(hooks.HOOKS_DLQ_URL_FIELD),
        "webhookKeySecretArn": item.get(hooks.KEY_SECRET_ARN_FIELD),
    }
    found = {key: str(value) for key, value in fields.items() if value}
    return {**found, "tenantId": str(item.get("tenant_id") or "")} if found else {}


def landing_role_grants(item: dict, declaration):
    """The grants of an existing landing connector's role, from its record.

    The refresh of a role writes what a new one is made with: the same
    :func:`infra.landing_plan.landing_grants`, fed from the record and the deployment's
    environment instead of the run.
    """
    connector_id = str(item["connector_id"])
    inputs = poll_role_inputs(item, declaration)
    human_review_table = os.environ.get("HUMAN_REVIEW_TABLE", "")
    return landing_grants(
        bucket_name=str(item["landing_bucket_name"]),
        queue={
            "queue_arn": str(item.get("sqs_queue_arn") or ""),
            "dlq_t1_arn": str(item.get("dlq_tier1_arn") or ""),
            "event_bus_name": os.environ.get("EVENT_BUS_NAME", ""),
            "asset_api_execute_arn": os.environ.get("ASSET_API_EXECUTE_ARN", ""),
            "human_review_table_arn": (
                f"arn:aws:dynamodb:{provisioner._region}:{provisioner.account_id}:table/"
                f"{human_review_table}"
                if human_review_table
                else ""
            ),
            "checksum_compute_queue_arn": os.environ.get("CHECKSUM_COMPUTE_QUEUE_ARN", ""),
        },
        poll={
            "tenant_id": str(item.get("tenant_id") or ""),
            "function_name": provisioner._names.poll_lambda(connector_id),
            **inputs,
        },
        token_audience=declaration.token_audience,
    )


def _landing_sources(declaration, config: dict) -> dict:
    """The ingest function's settings: what the pinned S3 package reads, and nothing else.

    ``prefixFilter`` with empty include and exclude (everything in the landing bucket is
    ingested) and ``dedupStrategy`` when the type declares that setting.
    """
    settings = {"prefixFilter": {"include": [], "exclude": []}}
    if any(p.name == "dedupStrategy" for p in declaration.parameters) and config.get(
        "dedupStrategy"
    ):
        settings["dedupStrategy"] = config["dedupStrategy"]
    return settings


def _provision_landing_connector(
    *,
    tenant_id: str,
    user_id: str,
    item: dict,
    declaration,
    version_entry,
    deployed_version: str,
    progress: ProvisioningRun,
) -> dict:
    """Provision a connector whose type declares ``landing_bucket``.

    The bucket, the ingest function (the S3 package the declaration pins), the control
    function (the type's own worker), one role, and, for a ``notify`` type, the hooks queue
    and public endpoint. In this deployment's own account and Region only.

    A type that declares ``setup`` ends ``awaiting_setup`` with its intake paused (its
    ingest mapping and tick schedule off) and no connectivity check: the customer has not
    deployed their side yet. Any other type ends ``active``, exactly as the queue shape does.
    """
    from domain.declaration import webhook_needs_own_key  # noqa: PLC0415
    from domain.naming import ConnectorResourceNames  # noqa: PLC0415

    import webhook_flow  # noqa: PLC0415

    connector_id = item["connector_id"]
    config = config_of(item)
    pin = declaration.landing_bucket
    ingest_entry = repository.get_version_from_catalog(pin.ingest_connector, pin.ingest_version)
    if ingest_entry is None:
        message = (
            f"The ingest package {pin.ingest_connector}#{pin.ingest_version} that "
            f"{deployed_version} pins is not published. Publish it before creating this connector."
        )
        repository.update_connector(
            tenant_id, connector_id, {"status": "error", "status_message": message}, user_id
        )
        raise NoIngestVersionError(message)

    names = ConnectorResourceNames.from_env()
    region = provisioner._region
    template = version_entry.template or {}
    environment = template.get("environment") if isinstance(template, dict) else None
    required = (environment or {}).get("required") if isinstance(environment, dict) else None
    # Only a type with a ``setup`` gets its endpoint here; any other ``notify`` type has
    # the ingest-mode store-webhook lifecycle (E20).
    has_endpoint = endpoint_made_at_create(declaration)
    layers = _parse_lambda_layers()
    bucket = names.landing_bucket(connector_id, account_id=provisioner.account_id, region=region)
    role_inputs = _without_function_queues(poll_role_inputs(item, declaration))
    if has_endpoint:
        # The role is made before the endpoint, so its grants name the hooks queue and the
        # key by their fixed names.
        role_inputs["hooks_queue_arn"] = (
            f"arn:aws:sqs:{region}:{provisioner.account_id}:{names.hooks_queue(connector_id)}"
        )
        if webhook_needs_own_key(declaration):
            role_inputs["webhook_key_secret_name"] = names.webhook_key_secret(
                tenant_id, connector_id
            )
    spec = LandingWorkerSpec(
        connector_id=connector_id,
        tenant_id=tenant_id,
        bucket_name=bucket,
        bucket_region=region,
        # Read from the deployment's parameter, not this function's environment (it is at
        # Lambda's 4 KB limit); empty refuses the bucket in the plan's first step.
        kms_key_arn=landing_bucket_kms_key_arn(),
        queue=QueueWorkerSpec(
            connector_id=connector_id,
            tenant_id=tenant_id,
            bucket_name=bucket,
            bucket_region=region,
            event_bus_name=os.environ["EVENT_BUS_NAME"],
            version_s3_bucket=ingest_entry.s3_bucket,
            version_s3_key=ingest_entry.s3_key,
            deployed_version=f"{ingest_entry.connector_type}#{ingest_entry.version}",
            lambda_layers=layers,
            connector_config=_landing_sources(declaration, config),
            version_retention=item.get("effective_version_retention"),
            asset_service_url=get_base_url() if base_url_configured() else "",
            asset_api_execute_arn=os.environ.get("ASSET_API_EXECUTE_ARN", ""),
            human_review_table=os.environ.get("HUMAN_REVIEW_TABLE", ""),
            checksum_compute_queue_url=os.environ.get("CHECKSUM_COMPUTE_QUEUE_URL", ""),
            checksum_compute_queue_arn=os.environ.get("CHECKSUM_COMPUTE_QUEUE_ARN", ""),
            health_sns_topic_arn=os.environ.get("HEALTH_SNS_TOPIC_ARN", ""),
            connector_type=str(item.get("connector_type") or ""),
        ),
        poll=PollWorkerSpec(
            connector_id=connector_id,
            tenant_id=tenant_id,
            platform_api_base_url=get_base_url() if base_url_configured() else "",
            connector_config=config,
            version_s3_bucket=version_entry.s3_bucket,
            version_s3_key=version_entry.s3_key,
            deployed_version=deployed_version,
            lambda_layers=layers,
            tick_role_arn=os.environ.get("CONNECTOR_TICK_ROLE_ARN", ""),
            lambda_settings=template.get("lambda") if isinstance(template, dict) else None,
            required_environment=[str(name) for name in required or []],
            connector_type=str(item.get("connector_type") or ""),
            functions=declaration.functions,
            **role_inputs,
        ),
        endpoint=(
            webhook_flow.landing_endpoint_step(item=item, declaration=declaration)
            if has_endpoint
            else None
        ),
        token_audience=declaration.token_audience,
    )

    registration = EagerRegistration(
        tenant_id=tenant_id, connector_id=connector_id, user_id=user_id
    )
    try:
        # What an earlier, killed run of this connector left (the names are fixed).
        clear_unfinished_build(provisioner, tenant_id=tenant_id, connector_id=connector_id)
        with created_hook(registration), step_hook(progress.step):
            try:
                infra = provisioner.provision_landing_connector(spec)
            except Exception as plan_failure:
                registration.forget_rolled_back(plan_failure)
                raise
    except ConnectorErased:
        raise
    except Exception as e:
        logger.error(
            "Failed to provision the landing connector",
            extra={"connector_id": connector_id, "error": str(e)},
        )
        _register_rollback_leftovers(
            tenant_id=tenant_id, connector_id=connector_id, user_id=user_id, failure=e
        )
        message = (
            "Connector infrastructure could not be set up. Any partially created "
            "resources were automatically rolled back. Please try again, or delete "
            "this connector and contact an administrator if the problem persists."
        )
        repository.update_connector(
            tenant_id, connector_id, {"status": "error", "status_message": str(e)}, user_id
        )
        raise ProvisioningFailedError(message) from e

    # The landing shape's answer carries the queue shape's keys, the poll shape's schedule
    # and the declared functions': each is stored under the name its own shape stores it.
    renames = {**INFRA_KEY_RENAMES, **POLL_KEY_FIELDS, **WORKER_FUNCTION_FIELDS}
    infra_snake = {renames.get(k, k): v for k, v in infra.items()}
    infra_snake["version_deployed_at"] = datetime.now(UTC).isoformat()
    # The route was just built with the current pattern (on the landing bucket); record
    # which one, as the queue shape does, so the route reconcile leaves it alone.
    infra_snake[ROUTE_VERSION_FIELD] = ROUTE_PATTERN_VERSION
    if has_endpoint:
        # The endpoint's address is read from the record's webhook block, as in webhook mode.
        infra_snake["webhook"] = {
            "state": hooks.ACTIVE,
            "attempt_id": uuid.uuid4().hex,
            "requested_at": hooks.iso(datetime.now(UTC)),
        }
    item.update(infra_snake)
    # The plan finished after the row was deleted (a tenant erasure): the caller deletes it all.
    _row_still_there(
        repository.update_connector(tenant_id, connector_id, infra_snake, user_id), connector_id
    )
    # The landing bucket is a storage root like any customer bucket: registered now that
    # its name is on the record, so no other connector can be pointed at it. An overlap
    # fails the run; what it built is deleted (the bucket is kept, as on any delete).
    try:
        repository.register_storage(
            tenant_id, connector_id, str(infra_snake.get("landing_bucket_name") or ""), ""
        )
    except StorageOverlap as overlap:
        message = (
            f"The landing bucket {infra_snake.get('landing_bucket_name')} is already "
            f"registered to another connector of this tenant ({overlap}). "
            "Delete this connector and create it again."
        )
        release_after_erasure(tenant_id=tenant_id, connector_id=connector_id, item=item)
        repository.update_connector(
            tenant_id, connector_id, {"status": "error", "status_message": message}, user_id
        )
        raise ProvisioningFailedError(message) from overlap
    progress.step(run_state.REGISTER)
    _register_connector_runtime_resources(
        tenant_id=tenant_id, connector_id=connector_id, resources=infra_snake, user_id=user_id
    )
    progress.step(run_state.CONNECTIVITY)
    # Confirmed on the landing bucket itself, which this run made: its EventBridge
    # notifications are what carry every copy to the ingest function. A type that awaits
    # its customer's setup skips the check: nothing is connected yet to confirm.
    awaiting = declaration.setup is not None
    verified = awaiting or _eventbridge_ready(provisioner, bucket)
    progress.step(run_state.FINISH)
    if not repository.get_connector(connector_id, tenant_id):
        raise ConnectorErased(connector_id)
    final = progress.final_block()
    if awaiting:
        _pause_intake(infra_snake, tenant_id)
        _set_intake(
            tenant_id,
            user_id,
            item,
            {
                "status": run_state.AWAITING_SETUP_STATUS,
                "status_message": "",
                "connectivity_passed": False,
                "provisioning": final,
            },
            reason=run_state.AWAITING_SETUP_STATUS,
        )
    else:
        _gate_activation_on_connectivity(
            tenant_id=tenant_id,
            user_id=user_id,
            item=item,
            active_provisioner=provisioner,
            infra_snake=infra_snake,
            passed=verified,
            provisioning=final,
        )
    progress.succeeded(final)
    return {**infra_snake, "status": item.get("status")}


def _pause_intake(infra_snake: dict, tenant_id: str) -> None:
    """Pause what moves objects into Media Lake: the ingest mapping, the tick schedule and
    the public endpoint (503 to the sender until the setup check resumes it).

    The things a pause of any connector turns off (``manage_toggle``), so the same
    resume turns them on again when the customer's setup is confirmed.
    """
    esm_uuid = infra_snake.get("event_source_mapping_uuid")
    if esm_uuid:
        provisioner.lambda_client.update_event_source_mapping(UUID=esm_uuid, Enabled=False)
    tick = infra_snake.get("tick_schedule_name")
    if tick:
        provisioner.set_tick_schedule_enabled(tick, enabled=False)
    endpoint_id = infra_snake.get(hooks.ENDPOINT_ID_FIELD)
    if endpoint_id:
        # Paused too: the setup check resumes it (with the rest) when it passes.
        import webhook_endpoints  # noqa: PLC0415

        webhook_endpoints.set_endpoint_status(tenant_id, str(endpoint_id), "paused")


def _eventbridge_ready(active_provisioner, bucket_name: str) -> bool:
    """Confirm EventBridge notifications are enabled on the connector's bucket.

    Uses the provisioner's own client (the same credentials that just enabled it), so
    this cannot false-negative a working connector the way a control-plane-cred probe of
    customer-bucket reads would. Returns False only if the configuration is genuinely
    absent or unreadable.
    """
    try:
        notif = active_provisioner.s3.get_bucket_notification_configuration(Bucket=bucket_name)
        return "EventBridgeConfiguration" in notif
    except Exception as exc:  # noqa: BLE001 — treated as "not confirmed"
        logger.warning(
            "Could not confirm EventBridge configuration for connector bucket",
            extra={"bucket": bucket_name, "error": str(exc)},
        )
        return False


def _set_intake(
    tenant_id: str, user_id: str, item: dict, updates: dict, *, reason: str = "connectivity"
) -> None:
    """Write the run's verdict on intake; record Enabled/Disabled if it changes status.

    ``item`` is updated in place. A verdict that leaves the status as it was is
    bookkeeping (no event, no ``config_rev``). Any status but ``active`` is intake
    paused, so it records the disabled event, whatever the ``reason`` (``connectivity``,
    or ``awaiting_setup`` for a type whose customer has not deployed their side).
    """
    if updates["status"] == item.get("status"):
        repository.update_connector(tenant_id, item["connector_id"], updates, user_id)
        item.update(updates)
        return
    event_type = (
        lifecycle_events.ENABLED if updates["status"] == "active" else lifecycle_events.DISABLED
    )
    record_events, entries = recording(event_type, user_id, extra={"reason": reason})
    current = repository.get_connector(item["connector_id"], tenant_id) or item
    after = repository.apply_change(
        tenant_id,
        item["connector_id"],
        updates,
        user_id,
        current=current,
        record_events=record_events,
    )
    item.update(updates)
    item["config_rev"] = after.get("config_rev")
    connector_outbox.publish(entries)


def _create_full_sync_schedule(
    *, tenant_id: str, user_id: str, item: dict, config: dict, bucket_name: str
) -> str:
    """Create the connector's full-sync schedule when its settings ask for one.

    Returns the message to leave on the record when it could not be created ("" when
    there is nothing to report): the connector ingests without it.
    """
    from domain.sync_engine import platform_schedules_sync  # noqa: PLC0415

    from handler import declaration_for  # noqa: PLC0415

    connector_id = item["connector_id"]
    if not (config.get("fullSyncSchedule") and platform_schedules_sync(declaration_for(item))):
        return ""
    try:
        apply_full_sync_schedule(
            tenant_id=tenant_id,
            connector_id=connector_id,
            bucket_name=bucket_name,
            schedule=config["fullSyncSchedule"],
            user_id=user_id,
        )
    except Exception as exc:  # noqa: BLE001 — reported on the record instead
        logger.warning(
            "Full sync schedule not created",
            extra={"connector_id": connector_id, "error": str(exc)},
        )
        return f"The full sync schedule could not be created: {exc}"
    return ""


def connectivity_verified(active_provisioner, item: dict) -> bool:
    """Whether the connector's connectivity is confirmed (see the gate below)."""
    eb_ready = _eventbridge_ready(active_provisioner, config_of(item).get("bucketName", ""))
    return connectivity_passed(
        can_assume_role=True,  # provisioning succeeded (cross-account assumed the role)
        can_list_bucket=True,  # the connector's scoped role has bucket read; provisioning succeeded
        can_read_objects=True,
        event_bridge_configured=eb_ready,
    )


def _gate_activation_on_connectivity(
    *,
    tenant_id: str,
    user_id: str,
    item: dict,
    active_provisioner,
    infra_snake: dict,
    passed: bool | None = None,
    status_message: str = "",
    provisioning: dict | None = None,
) -> None:
    """Activate ingestion only once connectivity is confirmed.

    Successful provisioning already establishes the trustworthy connectivity facets — for
    cross-account the role was assumable (provisioning ran through the satellite
    provisioner) and EventBridge notifications were just enabled on the bucket. We verify
    EventBridge is really configured and gate on ``connectivity_passed``. If it does not
    pass, the ingestion ESM is paused and the connector is left ``inactive`` until the
    connectivity test passes and it is re-enabled — no object is ingested in
    the meantime. We deliberately do NOT probe customer-bucket reads with control-plane
    credentials (that would false-negative and disable a working connector).

    ``passed`` is the verdict when the caller already took it (it reports the check as
    its own step); ``provisioning`` is the run's final block, written with the status so
    the record leaves ``provisioning`` and reads ``succeeded`` in one write.
    """
    connector_id = item["connector_id"]
    if passed is None:
        passed = connectivity_verified(active_provisioner, item)
    run_block = {"provisioning": provisioning} if provisioning else {}
    if passed:
        _set_intake(
            tenant_id,
            user_id,
            item,
            {
                "status": "active",
                "connectivity_passed": True,
                # Cleared, not left. ``status_message`` is the only channel a caller
                # that fired provisioning asynchronously has, so a stale
                # "Awaiting asynchronous provisioning" on an active connector
                # contradicts the very field beside it. A failed schedule is the one
                # thing it may carry.
                "status_message": status_message,
                **run_block,
            },
        )
        return

    # Connectivity not confirmed — pause ingestion until it passes.
    esm_uuid = infra_snake.get("event_source_mapping_uuid")
    if esm_uuid:
        try:
            active_provisioner.lambda_client.update_event_source_mapping(
                UUID=esm_uuid, Enabled=False
            )
        except Exception as exc:  # noqa: BLE001 — best-effort; status still reflects the gate
            logger.warning(
                "Failed to pause ingestion ESM pending connectivity",
                extra={"connector_id": connector_id, "error": str(exc)},
            )
    _set_intake(
        tenant_id,
        user_id,
        item,
        {
            "status": "inactive",
            "connectivity_passed": False,
            **({"status_message": status_message} if status_message else {}),
            **run_block,
        },
    )
    logger.info(
        "Connector provisioned but ingestion paused pending connectivity",
        extra={"connector_id": connector_id},
    )


def provision_connector_infrastructure(
    *,
    tenant_id: str,
    connector_id: str,
    user_id: str,
    item: dict,
) -> dict:
    """Provision a connector's infrastructure and gate its activation.

    Mutates ``item`` in place with the provisioned identifiers, as the create route
    relies on for its response body, and returns those identifiers in snake_case.

    **Idempotent.** A connector that already carries a ``lambda_function_name`` is
    already provisioned and is returned untouched. This is what makes the worker
    safe to invoke more than once — asynchronous invocation is at-least-once, and
    a second run must not build a second Lambda, queue and rule that nothing
    subsequently references or tears down.

    The connector's ``config`` is validated against the declaration of the version
    about to be deployed before anything is built, and stored normalized (defaults
    applied). The API has already validated it; a record written without the API (the
    managed-intake seeder) is checked here.

    The run reports itself on the record (``provisioning``: the step in progress, written
    before each step) and as ``connector.provisioning`` frames (:class:`ProvisioningRun`);
    the record leaves ``provisioning`` for the status the connectivity gate decides in the
    write that marks the run ``succeeded``.

    Raises ``NoWorkerVersionError``, ``UndeclaredVersionError``, ``InvalidSettingsError``
    or ``ProvisioningFailedError``; in every case the connector record has already been
    marked ``error`` and its ``provisioning`` block ``failed``.
    """
    if item.get("lambda_function_name"):
        logger.info(
            "Connector already provisioned; nothing to do",
            extra={
                "connector_id": connector_id,
                "lambda_function_name": item["lambda_function_name"],
            },
        )
        return {}

    # The shape (so the total) is known once the version's declaration is read.
    progress = ProvisioningRun(
        tenant_id=tenant_id, connector_id=connector_id, user_id=user_id, item=item, plan_keys=[]
    )

    # Provision per-connector infrastructure (Lambda, SQS queues, EventBridge rule)
    try:
        connector_type = item.get("connector_type", "")

        # The Worker is always deployed from a published Version Catalog
        # artifact on its own scoped role — there is no shared-Lambda fallback, so a
        # published version MUST exist before a connector can provision.
        version_entry = repository.get_latest_version(connector_type)
        if not version_entry:
            repository.update_connector(
                tenant_id, item["connector_id"], {"status": "error"}, user_id
            )
            raise NoWorkerVersionError(
                f"No published Worker version exists for connector type '{connector_type}'. "
                "Publish a Worker version to the Version Catalog before creating a connector."
            )
        version_s3_bucket = version_entry.s3_bucket
        version_s3_key = version_entry.s3_key
        deployed_version = f"{connector_type}#{version_entry.version}"

        declaration = declaration_of(version_entry.template)
        if not declaration.declared:
            message = (
                f"{deployed_version} does not declare its settings, so nothing can give "
                "its worker any. Publish a version on the declared model."
            )
            repository.update_connector(
                tenant_id, connector_id, {"status": "error", "status_message": message}, user_id
            )
            raise UndeclaredVersionError(message)
        try:
            # The settings a customer types back after their setup (``setup.outputs``) are
            # not there yet: this run ends ``awaiting_setup`` precisely to wait for them.
            config = declaration.with_optional_outputs().validate_config(config_of(item))
            check_deliverable(config)
        except ConfigInvalid as exc:
            message = f"The connector's settings are invalid for {deployed_version}: {exc}"
            repository.update_connector(
                tenant_id, connector_id, {"status": "error", "status_message": message}, user_id
            )
            raise InvalidSettingsError(message) from exc
        if config != config_of(item):
            repository.update_connector(tenant_id, connector_id, {"config": config}, user_id)
            item["config"] = config

        progress.plan(plan_keys_for(declaration))

        # What the version declares decides what is built, not the type's name: a landing
        # type gets both shapes and a bucket; a poll connector is a worker Scheduler
        # ticks, with none of S3's queue machinery.
        if is_landing(declaration):
            return _provision_landing_connector(
                tenant_id=tenant_id,
                user_id=user_id,
                item=item,
                declaration=declaration,
                version_entry=version_entry,
                deployed_version=deployed_version,
                progress=progress,
            )
        if declaration.supports("poll"):
            return _provision_poll_connector(
                tenant_id=tenant_id,
                user_id=user_id,
                item=item,
                declaration=declaration,
                version_entry=version_entry,
                deployed_version=deployed_version,
                progress=progress,
            )

        # S3's provisioning reads the declared settings.
        bucket_name = config["bucketName"]
        bucket_region = config.get("bucketRegion") or AWS_REGION

        # Determine if we need a cross-account provisioner
        active_provisioner = provisioner  # Default: primary account provisioner
        deployment_region = item.get("deployment_region") or bucket_region
        bucket_account_id = config.get("bucketAccountId") or ""

        # If the bucket is in a different account, look up satellite credentials
        if bucket_account_id and bucket_account_id != os.environ.get("AWS_ACCOUNT_ID", ""):
            sat = satellite_directory.satellite_for_account(tenant_id, bucket_account_id)
            logger.info(
                "Looked up cross-account satellite",
                extra={"bucket_account_id": bucket_account_id, "found": sat is not None},
            )
            role_arn = (sat or {}).get("provisioningRoleArn") or ""
            ext_id = (sat or {}).get("externalId") or ""
            if role_arn and ext_id:
                try:
                    active_provisioner = ConnectorProvisioner.for_satellite(
                        region=deployment_region,
                        account_id=bucket_account_id,
                        role_arn=role_arn,
                        external_id=ext_id,
                    )
                    logger.info(
                        "Using cross-account provisioner",
                        extra={"account_id": bucket_account_id, "region": deployment_region},
                    )
                except Exception as e:
                    logger.error(
                        "Failed to create cross-account provisioner, using primary",
                        extra={"error": str(e), "error_type": type(e).__name__},
                    )
        elif deployment_region != os.environ.get("AWS_REGION", "us-east-1"):
            # Same account but different region — create a provisioner for that region
            active_provisioner = ConnectorProvisioner(region=deployment_region)

        logger.info(
            "Provisioner selected",
            extra={
                "is_cross_account": active_provisioner is not provisioner,
                "bucket_account_id": bucket_account_id,
                "primary_account_id": os.environ.get("AWS_ACCOUNT_ID", ""),
                "deployment_region": deployment_region,
            },
        )

        # For cross-account provisioning, layers from the primary account/region
        # won't be accessible. Skip them — the connector Lambda code package is
        # self-contained via the S3 deployment artifact.
        is_cross_account = active_provisioner is not provisioner
        connector_layers = [] if is_cross_account else _parse_lambda_layers()
        if route_refilter.part_ingest(item) and active_provisioner._is_satellite:
            # First-part intake is same-account only. A cross-account connector is
            # created through the customer's provisioning role, and its rule on the
            # customer's bus (``infra/cross_account_connector.py``) does not carry S3's
            # multipart-upload part-created / aborted events, so first-part intake
            # would never fire. Refuse rather than provision a connector that silently
            # ingests only on completion.
            raise ValueError(
                "First-part intake (partIngest) is not supported for cross-account connectors"
            )

        # What an earlier, killed run of this connector left (the names are fixed, so a
        # build over it would conflict). Nothing is there on a first run.
        clear_unfinished_build(
            active_provisioner,
            tenant_id=tenant_id,
            connector_id=item["connector_id"],
            bucket_name=bucket_name,
        )
        # A satellite's resources are in an account this registry cannot sweep.
        registration = (
            None
            if is_cross_account
            else EagerRegistration(
                tenant_id=tenant_id,
                connector_id=item["connector_id"],
                user_id=user_id,
                region=deployment_region,
            )
        )
        with created_hook(registration), step_hook(progress.step):
            try:
                infra = active_provisioner.provision_connector(
                    connector_id=item["connector_id"],
                    tenant_id=tenant_id,
                    bucket_name=bucket_name,
                    bucket_region=bucket_region,
                    prefix=config.get("prefix"),
                    version_s3_bucket=version_s3_bucket,
                    version_s3_key=version_s3_key,
                    deployed_version=deployed_version,
                    lambda_layers=connector_layers,
                    connector_config=config,
                    max_concurrency=config.get("maxConcurrency"),
                    version_retention=item.get("effective_version_retention"),
                    asset_service_url=get_base_url() if base_url_configured() else "",
                    asset_api_execute_arn=os.environ.get("ASSET_API_EXECUTE_ARN", ""),
                    # Terminal-failure direct-write to Human Review is same-account only; a
                    # cross-account Worker falls back to the Tier-1 DLQ + redrive-worker path.
                    human_review_table=(
                        "" if is_cross_account else os.environ.get("HUMAN_REVIEW_TABLE", "")
                    ),
                    # Async checksum compute is same-account only (the shared worker reads objects
                    # in the primary account); cross-account connectors stay hashless-until-native.
                    checksum_compute_queue_url=(
                        "" if is_cross_account else os.environ.get("CHECKSUM_COMPUTE_QUEUE_URL", "")
                    ),
                    checksum_compute_queue_arn=(
                        "" if is_cross_account else os.environ.get("CHECKSUM_COMPUTE_QUEUE_ARN", "")
                    ),
                    event_bus_name=os.environ["EVENT_BUS_NAME"],
                    health_sns_topic_arn=os.environ.get("HEALTH_SNS_TOPIC_ARN", ""),
                    # Connector-targeted uploads: opt-in at onboarding provisions the
                    # write half of the per-connector role (Put/PutTagging/multipart,
                    # prefix-jail-scoped).
                    upload_permission=config.get("uploadPermission", "read_only"),
                    ownership=item.get("ownership") or "customer",
                    connector_type=str(item.get("connector_type") or ""),
                    # S3 GetPart first-part intake (opt-in at onboarding).
                    part_ingest=route_refilter.part_ingest(item),
                )
            except Exception as plan_failure:
                if registration is not None:
                    registration.forget_rolled_back(plan_failure)
                raise
        # Store provisioned resource identifiers back on the connector
        # ``infra`` currently returns camelCase keys from the provisioner — map
        # them to snake_case so they are stored uniformly with all other
        # attributes in DynamoDB.
        infra_snake = {INFRA_KEY_RENAMES.get(k, k): v for k, v in infra.items()}
        # Stamp when the Worker version was put in service. Only the UPGRADE
        # path wrote version_deployed_at, so a freshly provisioned connector
        # reported a deployed_version with no deploy time at all — the detail
        # page's "Version Deployed" read as unknown until the first upgrade.
        # Initial provisioning IS a deployment of that version.
        if infra_snake.get("deployed_version") and not item.get("version_deployed_at"):
            infra_snake["version_deployed_at"] = datetime.now(UTC).isoformat()
        # The route was just built with the current pattern; record which one, so a
        # later pattern change re-filters it (route_refilter.ROUTE_PATTERN_VERSION).
        infra_snake[ROUTE_VERSION_FIELD] = ROUTE_PATTERN_VERSION
        item.update(infra_snake)
        # The row may have been deleted while the plan ran (a tenant erasure): stop, and
        # delete what the plan made, instead of activating a connector nobody owns.
        _row_still_there(
            repository.update_connector(tenant_id, item["connector_id"], infra_snake, user_id),
            item["connector_id"],
        )
        # Record runtime-created resources for teardown sweeping (best-effort).
        progress.step(run_state.REGISTER)
        _register_connector_runtime_resources(
            tenant_id=tenant_id,
            connector_id=item["connector_id"],
            resources=infra_snake,
            user_id=user_id,
        )
        # Only activate ingestion once connectivity is confirmed.
        progress.step(run_state.CONNECTIVITY)
        verified = connectivity_verified(active_provisioner, item)
        progress.step(run_state.FINISH)
        # The full-sync schedule applies at create as well as on update. The connector
        # ingests without it, so a failure is reported on the connector, not raised.
        schedule_message = _create_full_sync_schedule(
            tenant_id=tenant_id, user_id=user_id, item=item, config=config, bucket_name=bucket_name
        )
        # The schedule is the last resource a run makes: check the row once more.
        if not repository.get_connector(item["connector_id"], tenant_id):
            raise ConnectorErased(item["connector_id"])
        final = progress.final_block()
        _gate_activation_on_connectivity(
            tenant_id=tenant_id,
            user_id=user_id,
            item=item,
            active_provisioner=active_provisioner,
            infra_snake=infra_snake,
            passed=verified,
            status_message=schedule_message,
            provisioning=final,
        )
        progress.succeeded(final)
    except ConnectorErased:
        release_after_erasure(tenant_id=tenant_id, connector_id=connector_id, item=item)
        raise
    except ProvisioningError as e:
        # Already classified, and the record is already marked. Re-raising keeps the
        # 409 a 409: folding it into the handler below would report a missing Worker
        # version as an infrastructure failure and tell the caller to retry.
        progress.failed(e.code, str(e))
        raise
    except Exception as e:
        logger.error(
            "Failed to provision connector infrastructure",
            extra={"connector_id": item["connector_id"], "error": str(e)},
        )
        _register_rollback_leftovers(
            tenant_id=tenant_id, connector_id=item["connector_id"], user_id=user_id, failure=e
        )
        # provision_connector rolls back any resources it created before raising,
        # so no orphaned infrastructure is left behind. The connector record is
        # kept in "error" state so the user can see the failure and retry/delete.
        failure = ProvisioningFailedError(
            "Connector infrastructure could not be set up. Any partially created "
            "resources were automatically rolled back. Please try again, or delete "
            "this connector and contact an administrator if the problem persists."
        )
        progress.failed(failure.code, str(failure))
        raise failure from e

    return infra_snake


def dispatch_run(item: dict, user_id: str) -> dict:
    """Hand a ``provisioning`` record to the worker; returns the record as it now is.

    The record already carries its run (``provisioning``: ``running``, step 1). Fires the
    worker with the run's id, which it must claim. Lambda refusing the invocation marks
    the run ``failed`` (``PROVISIONING_DISPATCH_FAILED``) instead of leaving a record no
    worker will ever pick up. Publishes the run's first frame.
    """
    import webhook_flow  # noqa: PLC0415

    tenant_id, connector_id = str(item["tenant_id"]), str(item["connector_id"])
    stored = run_state.of(item)
    try:
        webhook_flow.dispatch_provisioning(
            {
                "tenantId": tenant_id,
                "connectorId": connector_id,
                "userId": user_id,
                "runId": stored.get("run_id") or "",
            }
        )
    except Exception as exc:  # noqa: BLE001 — recorded on the connector, which is the channel
        logger.error(
            "Provisioning dispatch failed",
            extra={"connector_id": connector_id, "error": type(exc).__name__},
        )
        ProvisioningRun(
            tenant_id=tenant_id, connector_id=connector_id, user_id=user_id, item=item, plan_keys=[]
        ).failed(
            "PROVISIONING_DISPATCH_FAILED",
            "Provisioning could not be started. Retry it, or delete this connector.",
        )
        return item
    publish_progress(connector_id, tenant_id, str(item.get("status") or ""), stored)
    return item


def request_webhook_activation(item: dict, user_id: str) -> None:
    """Ask for the store webhook of a webhook-mode connector once it is provisioned.

    The connector is created and polling exactly as in poll mode; the store webhook is
    set up off the request path (``webhook_flow``). A refusal or a failure is recorded
    on the connector's ``webhook`` block, never on the provisioning run: the connector
    is provisioned either way.
    """
    from domain.ingest_mode import WEBHOOK, ingest_mode  # noqa: PLC0415

    import webhook_flow  # noqa: PLC0415
    from handler import declaration_for  # noqa: PLC0415
    from repository import WebhookTransitionRefused  # noqa: PLC0415

    try:
        current = repository.get_connector(item["connector_id"], item["tenant_id"])
        if current is None:
            return  # erased since the run ended: no store webhook for a connector that is gone
        if not (
            uses_store_webhook(declaration_for(current))
            and ingest_mode(config_of(current)) == WEBHOOK
        ):
            return
        webhook_flow.request_activation(current, user_id=user_id, now=webhook_flow.now_utc())
    except WebhookTransitionRefused:  # pragma: no cover - a new record has no attempt
        logger.error(
            "Webhook activation not requested", extra={"connector_id": item["connector_id"]}
        )
    except Exception as exc:  # noqa: BLE001 — the connector is provisioned; the webhook is retried by the user
        logger.error(
            "Webhook activation not requested",
            extra={"connector_id": item.get("connector_id"), "error": str(exc)},
        )


def as_deploying(item: dict, version: str, config: dict) -> dict:
    """The record as it will read once ``version`` runs on ``config``.

    An upgrade or rollback refreshes the role before it swaps the code, while the record
    still names the old version. The policy has to be the one the target version needs
    (TAMS publishes events and writes ``SOURCESTATE#`` with ``UpdateItem``; an older version
    deletes its cut rows), so the refresh reads this record instead of the stored one.
    """
    return {**item, "deployed_version": version, "config": config}


def refresh_connector_role_policy(item: dict) -> bool:
    """Re-apply the current scoped-role policy to an already-provisioned connector.

    A connector role's policy is written when the role is created and never again, so a
    grant added afterwards — ``kms:Decrypt`` for SSE-KMS objects is the case that made
    this necessary — reaches new connectors only. This re-writes the policy from the
    same builder the create path uses, with the same inputs provisioning passes.

    Returns ``True`` when a policy was written. Not provisioned yet, missing queue
    identifiers, or a Worker in another account (a satellite, whose queue ARN names
    that account and whose role only its own provisioner can write) return ``False``.
    """
    connector_id = item.get("connector_id", "")
    if item.get("landing_bucket_name") and item.get("lambda_function_name") and connector_id:
        # A landing connector: one role, the landing policy. The poll builder below would
        # write a policy with none of the landing bucket's grants.
        from handler import declaration_for  # noqa: PLC0415

        provisioner.refresh_landing_role_policy(
            connector_id,
            tenant_id=str(item.get("tenant_id") or ""),
            connector_type=str(item.get("connector_type") or ""),
            grants=landing_role_grants(item, declaration_for(item)),
        )
        return True
    if item.get("tick_schedule_name") and item.get("lambda_function_name") and connector_id:
        # A poll connector: its worker runs in this deployment only (no queue to read
        # a region or account from), and its policy comes from its own builder.
        from handler import declaration_for  # noqa: PLC0415

        provisioner.refresh_poll_role_policy(
            connector_id,
            tenant_id=str(item.get("tenant_id") or ""),
            connector_type=str(item.get("connector_type") or ""),
            **poll_role_inputs(item, declaration_for(item)),
        )
        return True
    queue_arn = item.get("sqs_queue_arn", "")
    dlq_t1_arn = item.get("dlq_tier1_arn", "")
    config = config_of(item)
    bucket_name = config.get("bucketName", "")
    if not (
        item.get("lambda_function_name")
        and connector_id
        and queue_arn
        and dlq_t1_arn
        and bucket_name
    ):
        return False

    queue_parts = queue_arn.split(":")
    queue_region = queue_parts[3] if len(queue_parts) > 5 else ""
    queue_account = queue_parts[4] if len(queue_parts) > 5 else ""
    primary_account = os.environ.get("AWS_ACCOUNT_ID") or provisioner.account_id
    if queue_account != primary_account:
        logger.info(
            "Satellite connector — its role is written by the satellite provisioner",
            extra={"connector_id": connector_id, "queue_account": queue_account},
        )
        return False

    # A Worker in another region of this account was built by a provisioner for that
    # region and without the same-account-only grants (Human Review write, checksum
    # enqueue) — see provision_connector_infrastructure. Rebuild it the same way, or
    # the refresh would grant what provisioning deliberately withheld and scope the KMS
    # grant to the wrong region's S3.
    other_region = bool(queue_region) and queue_region != AWS_REGION
    active_provisioner = ConnectorProvisioner(region=queue_region) if other_region else provisioner
    active_provisioner.refresh_connector_role_policy(
        connector_id,
        bucket_name=bucket_name,
        queue_arn=queue_arn,
        dlq_t1_arn=dlq_t1_arn,
        event_bus_name=os.environ["EVENT_BUS_NAME"],
        asset_api_execute_arn=os.environ.get("ASSET_API_EXECUTE_ARN", ""),
        human_review_table="" if other_region else os.environ.get("HUMAN_REVIEW_TABLE", ""),
        checksum_compute_queue_arn=(
            "" if other_region else os.environ.get("CHECKSUM_COMPUTE_QUEUE_ARN", "")
        ),
        upload_permission=config.get("uploadPermission", "read_only"),
        prefix=config.get("prefix"),
        tenant_id=str(item.get("tenant_id") or ""),
        connector_type=str(item.get("connector_type") or ""),
        part_ingest=route_refilter.part_ingest(item),
    )
    return True


def _deployment_v2_bus_arn() -> str:
    """This deployment's EventsV2 bus ARN (``EVENT_BUS_ARN``), or ``""`` (classic)."""
    arn = os.environ.get("EVENT_BUS_ARN", "")
    return arn if ":event-busv2/" in arn else ""


def _apply_bus_arn(variables: dict) -> bool:
    """Point a worker that publishes to the platform bus at its EventsV2 bus too.

    Only a worker that already has ``EVENT_BUS_NAME`` publishes; it gets this
    deployment's V2 ARN, overwriting any stale value. Returns whether it changed.
    """
    arn = _deployment_v2_bus_arn()
    if not arn or not variables.get("EVENT_BUS_NAME") or variables.get("EVENT_BUS_ARN") == arn:
        return False
    variables["EVENT_BUS_ARN"] = arn
    return True


def refresh_worker_runtime(item: dict) -> tuple[bool, bool]:
    """Move an already-provisioned Worker to this deployment's bus ARN and layers.

    Returns ``(bus_refreshed, layers_refreshed)``.

    - ``EVENT_BUS_ARN``: a Worker provisioned before EventsV2 publishes to the classic
      bus only, and once the pipelines' triggers are EventsV2 subscribers nothing
      forwards classic to V2, so its events would reach no trigger.
    - ``Layers``: a Worker keeps the layer versions it was created with. A platform
      deploy that publishes new layers (the shared-utilities layer that carries the
      EventsV2 transport, for one) would otherwise leave it on the old code, and an
      upgrade cannot help because the connector version is unchanged ("Already at").
      The Worker gets exactly the layers provisioning attaches today, as an upgrade
      does (:func:`deploy_connector_version`).

    Same-account, same-Region Workers only: the bus and the layer ARNs are this
    deployment's, and a satellite's events stay classic
    (``shared_utilities.event_routing``). One ``UpdateFunctionConfiguration`` carries
    both changes; idempotent (an up-to-date Worker is left alone). Never raises: this
    runs beside the role refresh on a re-fired provisioning, which must not fail on it.
    """
    function_name = item.get("lambda_function_name") or ""
    if not function_name:
        return False, False
    if item.get("satellite_account_id") or item.get("satellite_region"):
        return False, False
    queue_parts = str(item.get("sqs_queue_arn") or "").split(":")
    if len(queue_parts) > 5:
        primary_account = os.environ.get("AWS_ACCOUNT_ID") or provisioner.account_id
        if queue_parts[4] != primary_account or (queue_parts[3] and queue_parts[3] != AWS_REGION):
            return False, False
    try:
        layers = list(_parse_lambda_layers())
        if not layers and not _deployment_v2_bus_arn():
            return False, False
        lambda_client = provisioner.lambda_client
        configuration = lambda_client.get_function_configuration(FunctionName=function_name)
        variables = dict(configuration.get("Environment", {}).get("Variables", {}))
        settings: dict = {}
        if _apply_bus_arn(variables):
            settings["Environment"] = {"Variables": variables}
        current = [layer.get("Arn") for layer in configuration.get("Layers") or []]
        # An empty list never strips a Worker's layers (no layer configured here).
        if layers and current != layers:
            settings["Layers"] = layers
        if not settings:
            return False, False
        lambda_client.update_function_configuration(FunctionName=function_name, **settings)
    except Exception as exc:  # noqa: BLE001 — best-effort; the next re-fire retries it
        logger.warning(
            "Could not refresh the worker's bus variable and layers",
            extra={"connector_id": item.get("connector_id"), "error": str(exc)},
        )
        return False, False
    bus_refreshed, layers_refreshed = "Environment" in settings, "Layers" in settings
    logger.info(
        "Worker runtime refreshed",
        extra={
            "connector_id": item.get("connector_id"),
            "bus_environment_refreshed": bus_refreshed,
            "layers_refreshed": layers_refreshed,
            "layers_before": current,
            "layers_after": settings.get("Layers", current),
        },
    )
    return bus_refreshed, layers_refreshed


def _satellite_provisioner_for(item: dict, *, region: str, account_id: str):
    """The provisioner for a Worker in a satellite account, from the tenant's record.

    ``None`` when the tenant has no ACTIVE satellite for that account (the Worker
    cannot be reached, so nothing can be deployed to it).
    """
    tenant_id = str(item.get("tenant_id") or "")
    if not tenant_id:
        return None
    # The tenant's satellites are read from the config API, never its table.
    sat = satellite_directory.satellite_for_account(tenant_id, account_id)
    role_arn = (sat or {}).get("provisioningRoleArn") or ""
    external_id = (sat or {}).get("externalId") or ""
    if not (role_arn and external_id):
        return None
    return ConnectorProvisioner.for_satellite(
        region=region, account_id=account_id, role_arn=role_arn, external_id=external_id
    )


class SettingsRefused(Exception):
    """The connector's settings cannot move to the target version.

    ``status`` / ``code`` / ``details`` are the HTTP shape the upgrade and rollback
    routes answer with; a worker reads ``code``.
    """

    def __init__(self, status: int, code: str, message: str, details: list | None = None):
        super().__init__(message)
        self.status, self.code, self.details = status, code, details


def _invalid(message: str, exc: ConfigInvalid) -> SettingsRefused:
    return SettingsRefused(
        400,
        "INVALID_CONFIG",
        message,
        details=[{"field": e["path"], "message": e["message"]} for e in exc.errors],
    )


def settings_for_version(item: dict, version_entry) -> dict:
    """The connector's settings validated against the version it moves to.

    A version without a declaration has no way to receive settings, and a version
    whose declaration the stored settings do not satisfy would start misconfigured:
    both are refused before anything is deployed.
    """
    target = f"{version_entry.connector_type}#{version_entry.version}"
    declaration = declaration_of(version_entry.template)
    if not declaration.declared:
        raise SettingsRefused(
            409,
            "UNDECLARED_VERSION",
            f"{target} predates declared settings; a connector on the declared model cannot run it",
        )
    # A connector still ``awaiting_setup`` has not been given the settings the customer
    # types back (``setup.outputs``): they cannot hold up its upgrade.
    judged = (
        declaration.with_optional_outputs()
        if item.get("status") == "awaiting_setup"
        else declaration
    )
    try:
        config = judged.validate_config(config_of(item))
        check_deliverable(config)
    except ConfigInvalid as exc:
        raise _invalid(f"The connector's settings do not satisfy {target}", exc) from exc
    if hooks.is_landing_connector(item):
        # A landing connector moves with its ingest function. Refused here, before the role
        # or any code changes, when the target pins no ingest package or one not published.
        if declaration.landing_bucket is None:
            raise SettingsRefused(
                409,
                "TARGET_HAS_NO_LANDING_BUCKET",
                f"{target} does not declare a landing bucket, so a connector with one cannot run it",
            )
        pin = declaration.landing_bucket
        if pinned_ingest_entry(declaration) is None:
            raise SettingsRefused(
                409,
                "NO_INGEST_VERSION",
                f"The ingest package {pin.ingest_connector}#{pin.ingest_version} that {target} "
                "pins is not published. Publish it before moving a connector to this version.",
            )
    elif declaration.landing_bucket is not None:
        # The other direction: a connector built without a landing bucket has no bucket, no
        # ingest function and no role for one, and a version move builds none of them.
        raise SettingsRefused(
            409,
            "TARGET_NEEDS_LANDING_BUCKET",
            f"{target} copies into a landing bucket, which this connector was not built with. "
            "Delete this connector and create a new one on that version.",
        )
    return config


def worker_provisioner(item: dict):
    """The provisioner that reaches the connector's Worker, wherever it runs.

    This account and region (the deployment's own), another region of this account,
    or a satellite account through the tenant's provisioning role — read from the
    account and region in the Worker's queue ARN. Raises ``RuntimeError`` when the
    Worker is in a satellite the tenant no longer has active.
    """
    queue_parts = str(item.get("sqs_queue_arn") or "").split(":")
    region = queue_parts[3] if len(queue_parts) > 5 and queue_parts[3] else AWS_REGION
    account = queue_parts[4] if len(queue_parts) > 5 else ""
    primary_account = os.environ.get("AWS_ACCOUNT_ID") or provisioner.account_id
    if account and account != primary_account:
        active = _satellite_provisioner_for(item, region=region, account_id=account)
        if active is None:
            raise RuntimeError(f"no active satellite for account {account}")
        return active
    if region != AWS_REGION:
        return ConnectorProvisioner(region=region)
    return provisioner


def deploy_connector_version(
    item: dict, version_entry, deployed_version: str, config: dict
) -> dict:
    """Swap an existing Worker's code to ``version_entry`` with its settings and version marker.

    Wherever the Worker runs: this account and region, another region of this account,
    or a satellite account (through the tenant's provisioning role). Outside this
    account and region the Worker cannot read the primary artifact bucket, so the
    artifact is passed as ``ZipFile`` — exactly as provisioning does. In this account and
    region the Worker also moves to the layers provisioning attaches today.

    The environment is built and checked first: one Lambda would refuse is a
    :class:`SettingsRefused` before the code changes, so the worker never runs new code
    on old settings. Raises ``RuntimeError`` when the Worker's account is a satellite the
    tenant no longer has active (nothing can be deployed to it), and lets AWS errors
    through.

    A poll connector's declared worker functions are brought to what the target version
    declares first (:func:`converge_worker_functions`). Answers the record fields that
    changed with them, which the caller stores with the version.
    """
    function_name = item.get("lambda_function_name") or ""
    if not function_name:
        raise RuntimeError("connector has no Worker Lambda")
    active = worker_provisioner(item)
    lambda_client = active.lambda_client
    waiter = lambda_client.get_waiter("function_updated_v2")

    configuration = lambda_client.get_function_configuration(FunctionName=function_name)
    variables = environment_with_settings(
        configuration.get("Environment", {}).get("Variables", {}), config
    )
    variables["DEPLOYED_VERSION"] = deployed_version
    # A worker provisioned before its metrics namespace was set gets it on upgrade, so a
    # live-source version's metrics land where the gateway reads them. Never overridden.
    variables.setdefault(METRICS_NAMESPACE_VARIABLE, CONNECTOR_METRICS_NAMESPACE)
    # Likewise this deployment's identifier, which a poll version that creates sources
    # in the remote system tags them with (a worker provisioned before it had none).
    if item.get("tick_schedule_name"):
        variables.setdefault(DEPLOYMENT_NAME_VARIABLE, str(provisioner.deployment_name))
        # A poll version that publishes its own events (TAMS 1.0.0) puts them on the
        # platform bus; a worker provisioned on an earlier version has no bus variable.
        bus = os.environ.get("EVENT_BUS_NAME", "")
        if bus:
            variables.setdefault("EVENT_BUS_NAME", bus)
        _apply_bus_arn(variables)
    # A version change also brings a Worker created before the SDK retry policy onto it.
    variables = with_sdk_retry_env(variables, configuration.get("Timeout"))
    if item.get("tick_schedule_name") and (
        item.get("worker_function_names") or declaration_of(version_entry.template).functions
    ):
        # A poll worker reaches each declared function through its queue's URL: the
        # target version's functions get one, those it no longer declares lose theirs.
        declared = declaration_of(version_entry.template).functions
        for name in _listed(item.get("worker_function_names")):
            variables.pop(f"{name.rsplit('-fn-', 1)[-1].upper()}_QUEUE_URL", None)
        variables.update(
            function_queue_variables(provisioner, str(item.get("connector_id") or ""), declared)
        )
    try:
        check_environment(variables)
    except ConfigInvalid as exc:
        raise _invalid(
            f"The connector's settings do not fit {deployed_version}'s worker", exc
        ) from exc
    function_fields = converge_worker_functions(item, version_entry, variables, config)
    if hooks.is_landing_connector(item):
        # The ingest function moves with the control function and the declared ones, to the
        # package THIS version pins (:func:`settings_for_version` refused one not published).
        function_fields = {
            **function_fields,
            **_move_ingest_function(item, declaration_of(version_entry.template)),
        }

    if active is provisioner:
        code: dict = {"S3Bucket": version_entry.s3_bucket, "S3Key": version_entry.s3_key}
    else:
        body = boto3.client("s3").get_object(
            Bucket=version_entry.s3_bucket, Key=version_entry.s3_key
        )["Body"]
        code = {"ZipFile": body.read()}
    lambda_client.update_function_code(FunctionName=function_name, **code)
    waiter.wait(FunctionName=function_name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
    settings: dict = {"Environment": {"Variables": variables}}
    if active is provisioner:
        # A worker keeps the layer versions it was created with, and a newer connector
        # version may import a shared_utilities module that only the deployment's
        # current layer has (TAMS 1.0.0 and live_sources.metrics). In this account and
        # region the worker moves to the layers provisioning attaches today. Elsewhere
        # those layer ARNs are not reachable, exactly as at provisioning, so the
        # worker's layers are left alone; an empty list never strips them.
        layers = list(_parse_lambda_layers())
        if layers:
            settings["Layers"] = layers
    lambda_client.update_function_configuration(FunctionName=function_name, **settings)
    waiter.wait(FunctionName=function_name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
    hooks_queue_url = item.get("hooks_queue_url")
    if hooks_queue_url:
        # Webhook mode: the hooks queue's visibility follows the worker's timeout (six
        # times it, at least 120 s), or Lambda would redeliver batches still running.
        active.set_hooks_visibility_timeout(
            str(hooks_queue_url), active.worker_timeout_seconds(function_name)
        )
    return function_fields


def pinned_ingest_entry(declaration):
    """The published ingest package ``declaration`` pins, or ``None`` when it is not published."""
    pin = declaration.landing_bucket
    if pin is None:
        return None
    return repository.get_version_from_catalog(pin.ingest_connector, pin.ingest_version)


def _move_ingest_function(item: dict, declaration) -> dict:
    """Swap a landing connector's ingest function to the package ``declaration`` pins.

    Code, the version marker in its environment and the deployment's current layers: its
    other settings (the landing bucket, the queue, the prefix filter) do not change with
    a version. Answers the record field that names the ingest package now deployed.
    """
    entry = pinned_ingest_entry(declaration)
    function_name = str(item.get("ingest_function_name") or "")
    if entry is None or not function_name:
        raise RuntimeError("the ingest package this version pins is not available")
    lambda_client = provisioner.lambda_client
    waiter = lambda_client.get_waiter("function_updated_v2")
    marker = f"{entry.connector_type}#{entry.version}"
    configuration = lambda_client.get_function_configuration(FunctionName=function_name)
    variables = dict(configuration.get("Environment", {}).get("Variables", {}))
    variables["DEPLOYED_VERSION"] = marker
    lambda_client.update_function_code(
        FunctionName=function_name, S3Bucket=entry.s3_bucket, S3Key=entry.s3_key
    )
    waiter.wait(FunctionName=function_name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
    settings: dict = {"Environment": {"Variables": variables}}
    layers = list(_parse_lambda_layers())
    if layers:
        settings["Layers"] = layers
    lambda_client.update_function_configuration(FunctionName=function_name, **settings)
    waiter.wait(FunctionName=function_name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
    return {"ingest_deployed_version": marker}


def _function_mappings(lambda_client, function_name: str) -> list[dict]:
    """The event source mappings that feed a function (all pages)."""
    out: list[dict] = []
    kwargs: dict = {"FunctionName": function_name}
    while True:
        page = lambda_client.list_event_source_mappings(**kwargs)
        out.extend(page.get("EventSourceMappings") or [])
        if not page.get("NextMarker"):
            return out
        kwargs["Marker"] = page["NextMarker"]


def converge_worker_functions(item: dict, version_entry, variables: dict, config: dict) -> dict:
    """Bring a poll connector's worker functions to what ``version_entry`` declares.

    - A function the version no longer declares is removed with its mapping, log group
      and queues (a rollback to a version without it, say). Messages still on its queue
      are dropped with the queue.
    - A function it keeps gets the version's code, handler, limits and environment
      (``variables``, the main worker's, plus ``WORKER_FUNCTION``), and its mapping's
      concurrency cap from ``config``.
    - A function it adds is built as provisioning builds one, on the worker's role.

    Answers the record's worker-function fields when anything changed, else ``{}``.
    Poll connectors run in this deployment's account and Region only, so the primary
    provisioner reaches them.
    """
    if not item.get("tick_schedule_name"):
        return {}
    declared = declaration_of(version_entry.template).functions
    existing = _listed(item.get("worker_function_names"))
    if not declared and not existing:
        return {}
    names = provisioner._names
    connector_id = str(item["connector_id"])
    by_name = {names.worker_function(connector_id, f.name): f for f in declared}
    queue_urls = _listed(item.get("worker_function_queue_urls"))
    mapping_uuids = _listed(item.get("worker_function_mapping_uuids"))
    lambda_client = provisioner.lambda_client
    waiter = lambda_client.get_waiter("function_updated_v2")

    for function_name in [n for n in existing if n not in by_name]:
        stale_queues = [
            u for u in queue_urls if u.rsplit("/", 1)[-1] in (function_name, f"{function_name}-dlq")
        ]
        stale_mappings = [m["UUID"] for m in _function_mappings(lambda_client, function_name)]
        retained = provisioner._delete_worker_functions(
            {
                "workerFunctionNames": function_name,
                "workerFunctionQueueUrls": ",".join(stale_queues),
                "workerFunctionMappingUUIDs": ",".join(stale_mappings),
            }
        )
        if retained:
            logger.warning(
                "A worker function the version no longer declares was not fully removed",
                extra={"connector_id": connector_id, "retained": [r[1] for r in retained]},
            )
        queue_urls = [u for u in queue_urls if u not in stale_queues]
        mapping_uuids = [m for m in mapping_uuids if m not in stale_mappings]
        existing = [n for n in existing if n != function_name]

    layers = list(_parse_lambda_layers())
    for function_name in existing:
        fn = by_name[function_name]
        lambda_client.update_function_code(
            FunctionName=function_name, S3Bucket=version_entry.s3_bucket, S3Key=version_entry.s3_key
        )
        waiter.wait(FunctionName=function_name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
        environment = {**variables, "WORKER_FUNCTION": fn.name}
        check_environment(environment)
        settings: dict = {
            "Handler": fn.handler,
            "Timeout": fn.timeout_seconds,
            "MemorySize": fn.memory_mb,
            "EphemeralStorage": {"Size": fn.ephemeral_storage_mb},
            "Environment": {"Variables": with_sdk_retry_env(environment, fn.timeout_seconds)},
        }
        if layers:
            settings["Layers"] = layers
        lambda_client.update_function_configuration(FunctionName=function_name, **settings)
        waiter.wait(FunctionName=function_name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
        cap = fn.max_concurrency(config)
        for mapping in _function_mappings(lambda_client, function_name):
            lambda_client.update_event_source_mapping(
                UUID=mapping["UUID"],
                BatchSize=fn.batch_size,
                ScalingConfig={"MaximumConcurrency": cap} if cap else {},
            )

    missing = [f for n, f in by_name.items() if n not in existing]
    if missing:
        run = PlanRun(
            provisioner=provisioner,
            spec=WorkerFunctionsSpec(
                connector_id=connector_id,
                tenant_id=str(item.get("tenant_id") or ""),
                version_s3_bucket=version_entry.s3_bucket,
                version_s3_key=version_entry.s3_key,
                lambda_layers=layers,
                connector_config=config,
                functions=tuple(missing),
                lambda_settings=(version_entry.template or {}).get("lambda"),
            ),
            values={
                "environment": variables,
                "role_arn": str(item.get("connector_role_arn") or ""),
            },
        )
        registration = EagerRegistration(
            tenant_id=str(item.get("tenant_id") or ""),
            connector_id=connector_id,
            user_id="system:upgrade",
        )
        try:
            with created_hook(registration):
                run_plan(
                    run,
                    (worker_function_queues, worker_functions),
                    failure_message="Building a declared worker function failed — rolling back",
                )
        except Exception as plan_failure:
            registration.forget_rolled_back(plan_failure)
            raise
        existing += _listed(run.created.get("workerFunctionNames"))
        queue_urls += _listed(run.created.get("workerFunctionQueueUrls"))
        mapping_uuids += _listed(run.created.get("workerFunctionMappingUUIDs"))
        _register_connector_runtime_resources(
            tenant_id=str(item.get("tenant_id") or ""),
            connector_id=connector_id,
            user_id="system:upgrade",
            resources={
                WORKER_FUNCTION_FIELDS[k]: v
                for k, v in run.created.items()
                if k in WORKER_FUNCTION_FIELDS
            },
        )
    # Every declared function's queue, as SQS named it, for the main worker.
    for fn in declared:
        queue_name = names.worker_function_queue(connector_id, fn.name)
        url = next((u for u in queue_urls if u.rsplit("/", 1)[-1] == queue_name), None)
        if url:
            variables[fn.queue_url_variable] = url
    return {
        "worker_function_names": ",".join(existing),
        "worker_function_queue_urls": ",".join(queue_urls),
        "worker_function_mapping_uuids": ",".join(mapping_uuids),
    }


def set_worker_function_concurrency(item: dict, fn, config: dict) -> None:
    """Cap (or uncap) a declared worker function's concurrent runs from ``config``."""
    name = provisioner._names.worker_function(str(item["connector_id"]), fn.name)
    if name not in _listed(item.get("worker_function_names")):
        return
    cap = fn.max_concurrency(config)
    for mapping in _function_mappings(provisioner.lambda_client, name):
        provisioner.lambda_client.update_event_source_mapping(
            UUID=mapping["UUID"], ScalingConfig={"MaximumConcurrency": cap} if cap else {}
        )
    logger.info(
        "Worker function concurrency set",
        extra={"connector_id": item.get("connector_id"), "function": name, "cap": cap},
    )
