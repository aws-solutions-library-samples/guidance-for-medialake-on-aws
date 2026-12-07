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
from datetime import UTC, datetime

import boto3
from domain import lifecycle_events, route_refilter
from domain.connectivity import connectivity_passed
from domain.declaration import ConfigInvalid, declaration_of
from domain.route_refilter import ROUTE_PATTERN_VERSION
from domain.route_refilter import VERSION_FIELD as ROUTE_VERSION_FIELD
from domain.worker_settings import (
    DEPLOYMENT_NAME_VARIABLE,
    check_deliverable,
    check_environment,
    config_of,
    environment_with_settings,
)
from infra import connector_outbox, satellite_directory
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


def _register_connector_runtime_resources(
    *,
    tenant_id: str,
    connector_id: str,
    resources: dict,
    user_id: str,
    source_bucket: str = "",
) -> None:
    """Record runtime-created connector resources for teardown sweeping.

    Best-effort: never fails connector creation. Read by the DeprovisionStack
    sweeper on ``cdk destroy`` to remove resources CloudFormation does not own
    (per-connector Lambda and its log group, SQS queues, EventBridge rule,
    alarms, IAM role, both event source mappings, and the bucket inventory
    configuration).

    ``source_bucket`` is the connector's SOURCE bucket and is required to tear
    down the inventory configuration — an inventory config is identified by
    ``(bucket, id)`` and has no standalone identity. It is passed in rather than
    read from ``resources`` because the provisioner's return payload does not
    carry it; the connector record does.
    """
    registry = _connector_registry()
    if registry is None:
        return
    try:
        from shared_utilities.runtime_registry import ResourceType

        def _reg(resource_type, physical_id, arn="", **extra):
            if not physical_id:
                return
            registry.register(
                tenant_id=tenant_id,
                service="connectors",
                resource_type=resource_type,
                physical_id=physical_id,
                arn=arn,
                region=resources.get("satellite_region") or AWS_REGION,
                account_id=resources.get("satellite_account_id", ""),
                parent_entity_id=connector_id,
                created_by=user_id,
                **extra,
            )

        lambda_name = resources.get("lambda_function_name", "")
        _reg(
            ResourceType.LAMBDA,
            lambda_name,
            arn=resources.get("lambda_function_arn", ""),
        )
        # The ingest Lambda's log group. Lambda creates it on first invocation and
        # does NOT delete it with the function, so without this row it outlives
        # every teardown. Ordered ahead of the function by DELETION_ORDER
        # (log_group 15 < lambda 20), which is correct: the writer goes last.
        if lambda_name:
            _reg(ResourceType.LOG_GROUP, f"/aws/lambda/{lambda_name}")
        # BOTH event source mappings. The DLQ escalator mapping is a second,
        # independent ESM (queue -> escalator) that was stored on the connector
        # record but never registered, so nothing tore it down.
        _reg(ResourceType.EVENT_SOURCE_MAPPING, resources.get("event_source_mapping_uuid", ""))
        _reg(ResourceType.EVENT_SOURCE_MAPPING, resources.get("dlq_escalator_mapping_uuid", ""))
        # Connector rules live on the DEFAULT bus (the provisioner's put_rule
        # passes no EventBusName), so no event_bus_name is recorded and the
        # sweeper's default is correct. Contrast pipelines, whose rules are on
        # the deployment's custom bus and MUST carry it.
        _reg(ResourceType.EVENTBRIDGE_RULE, resources.get("event_bridge_rule_name", ""))
        # EventsV2 subscribers replace the rule where the deployment runs V2.
        for arn in (resources.get("event_bridge_subscriber_arns") or "").split(","):
            _reg(ResourceType.EVENTSV2_SUBSCRIBER, arn)
        # Bucket inventory configuration. Registered only with the bucket, since
        # the sweeper cannot address it otherwise — and it now raises rather than
        # silently reporting success if the bucket is missing.
        inventory_id = resources.get("inventory_config_id", "")
        if inventory_id and source_bucket:
            _reg(
                ResourceType.S3_INVENTORY_CONFIG,
                inventory_id,
                extra={"bucket_name": source_bucket},
            )
        elif inventory_id:
            logger.warning(
                "Inventory config not registered for teardown — no source bucket",
                extra={"connector_id": connector_id, "inventory_config_id": inventory_id},
            )
        # SQS queues — store the URL in extra so the sweeper can delete directly.
        for url_key, arn_key in (
            ("sqs_queue_url", "sqs_queue_arn"),
            ("dlq_tier1_url", "dlq_tier1_arn"),
            ("dlq_tier2_url", "dlq_tier2_arn"),
        ):
            arn = resources.get(arn_key, "")
            url = resources.get(url_key, "")
            if arn:
                _reg(
                    ResourceType.SQS_QUEUE,
                    arn.split(":")[-1],
                    arn=arn,
                    extra={"queue_url": url} if url else {},
                )
        role_arn = resources.get("connector_role_arn", "") or ""
        _reg(
            ResourceType.IAM_ROLE,
            role_arn.split("/")[-1],
            arn=role_arn,
            # A same-account role carries the stack-owned boundary; recording it is
            # what lets the sweeper delete the role before the policy at teardown.
            permissions_boundary_arn=_connector_role_boundary_for(role_arn),
        )
        for alarm in [resources.get("error_alarm_name", ""), *resources.get("alarm_names", [])]:
            _reg(ResourceType.CLOUDWATCH_ALARM, alarm)
        # A poll connector's tick schedule (default group; recorded explicitly, as for
        # the scheduled sync, so the sweeper never addresses the wrong group).
        _reg(
            ResourceType.SCHEDULER_SCHEDULE,
            resources.get("tick_schedule_name", ""),
            extra={"group_name": "default"},
        )
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning(
            "Failed to register connector runtime resources",
            extra={"connector_id": connector_id, "error": str(exc)},
        )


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
    if not integration_arn and "/*/assets" in asset_arn:
        integration_arn = asset_arn.split("/*/assets", 1)[0] + "/POST/integrations/*/resolve"
    return {
        "state_pk": connector_pk(str(item.get("tenant_id") or ""), str(item["connector_id"])),
        "connectors_table": CONNECTORS_TABLE,
        "integration_ids": declaration.integration_references(config_of(item)),
        "execute_api_arns": [asset_arn, integration_arn],
        "integrations_cmk_arn": os.environ.get("INTEGRATIONS_CMK_ARN", ""),
        # A worker that creates sources for its derived assets keeps a row per cut it
        # must drop once the cut is purged.
        "delete_rows": declaration.supports("create_derived_asset_sources"),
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
                    str(item.get("connector_type") or "")
                ),
            }
            if declaration.supports("publish_events")
            else {}
        ),
    }


def _provision_poll_connector(
    *,
    tenant_id: str,
    user_id: str,
    item: dict,
    declaration,
    version_entry,
    deployed_version: str,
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
            **poll_role_inputs(item, declaration),
        )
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
        "deployed_version": infra["deployedVersion"],
        "version_deployed_at": datetime.now(UTC).isoformat(),
        "status": "active",
        "connectivity_passed": True,
        "status_message": "",
    }
    repository.update_connector(tenant_id, connector_id, infra_snake, user_id)
    item.update(infra_snake)
    _register_connector_runtime_resources(
        tenant_id=tenant_id, connector_id=connector_id, resources=infra_snake, user_id=user_id
    )
    return infra_snake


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


def _set_intake(tenant_id: str, user_id: str, item: dict, updates: dict) -> None:
    """Write the connectivity gate's verdict; record Enabled/Disabled if it changes status.

    ``item`` is updated in place. A verdict that leaves the status as it was is
    bookkeeping (no event, no ``config_rev``).
    """
    if updates["status"] == item.get("status"):
        repository.update_connector(tenant_id, item["connector_id"], updates, user_id)
        item.update(updates)
        return
    event_type = (
        lifecycle_events.ENABLED if updates["status"] == "active" else lifecycle_events.DISABLED
    )
    record_events, entries = recording(event_type, user_id, extra={"reason": "connectivity"})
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


def _gate_activation_on_connectivity(
    *,
    tenant_id: str,
    user_id: str,
    item: dict,
    active_provisioner,
    infra_snake: dict,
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
    """
    connector_id = item["connector_id"]
    eb_ready = _eventbridge_ready(active_provisioner, config_of(item).get("bucketName", ""))
    passed = connectivity_passed(
        can_assume_role=True,  # provisioning succeeded (cross-account assumed the role)
        can_list_bucket=True,  # the connector's scoped role has bucket read; provisioning succeeded
        can_read_objects=True,
        event_bridge_configured=eb_ready,
    )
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
                # contradicts the very field beside it.
                "status_message": "",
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
    _set_intake(tenant_id, user_id, item, {"status": "inactive", "connectivity_passed": False})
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

    Raises ``NoWorkerVersionError``, ``UndeclaredVersionError``, ``InvalidSettingsError``
    or ``ProvisioningFailedError``; in every case the connector record has already been
    marked ``error``.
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
            config = declaration.validate_config(config_of(item))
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

        # What the version declares decides what is built, not the type's name: a poll
        # connector is a worker Scheduler ticks, with none of S3's queue machinery.
        if declaration.supports("poll"):
            return _provision_poll_connector(
                tenant_id=tenant_id,
                user_id=user_id,
                item=item,
                declaration=declaration,
                version_entry=version_entry,
                deployed_version=deployed_version,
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
            inventory_destination_bucket=os.environ.get("ARTIFACT_BUCKET", ""),
            # Connector-targeted uploads: opt-in at onboarding provisions the
            # write half of the per-connector role (Put/PutTagging/multipart,
            # prefix-jail-scoped).
            upload_permission=config.get("uploadPermission", "read_only"),
            ownership=item.get("ownership") or "customer",
            connector_type=str(item.get("connector_type") or ""),
            # S3 GetPart first-part intake (opt-in at onboarding).
            part_ingest=route_refilter.part_ingest(item),
        )
        # Store provisioned resource identifiers back on the connector
        # ``infra`` currently returns camelCase keys from the provisioner — map
        # them to snake_case so they are stored uniformly with all other
        # attributes in DynamoDB.
        _INFRA_KEY_RENAMES = {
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
            "inventoryConfigId": "inventory_config_id",
            "satelliteRegion": "satellite_region",
            "satelliteAccountId": "satellite_account_id",
            "alarmNames": "alarm_names",
            "lambdaFunctionArn": "lambda_function_arn",
        }
        infra_snake = {_INFRA_KEY_RENAMES.get(k, k): v for k, v in infra.items()}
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
        repository.update_connector(tenant_id, item["connector_id"], infra_snake, user_id)
        item.update(infra_snake)
        # Record runtime-created resources for teardown sweeping (best-effort).
        _register_connector_runtime_resources(
            tenant_id=tenant_id,
            connector_id=item["connector_id"],
            resources=infra_snake,
            user_id=user_id,
            # The inventory configuration is addressed as (bucket, id); the
            # provisioner's payload carries only the id.
            source_bucket=bucket_name,
        )
        # Only activate ingestion once connectivity is confirmed.
        _gate_activation_on_connectivity(
            tenant_id=tenant_id,
            user_id=user_id,
            item=item,
            active_provisioner=active_provisioner,
            infra_snake=infra_snake,
        )
        # The full-sync schedule applies at create as well as on update. The connector
        # ingests without it, so a failure is reported on the connector, not raised.
        if config.get("fullSyncSchedule"):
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
                message = f"The full sync schedule could not be created: {exc}"
                repository.update_connector(
                    tenant_id, connector_id, {"status_message": message}, user_id
                )
                item["status_message"] = message
    except ProvisioningError:
        # Already classified, and the record is already marked. Re-raising keeps the
        # 409 a 409: folding it into the handler below would report a missing Worker
        # version as an infrastructure failure and tell the caller to retry.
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
        repository.update_connector(tenant_id, item["connector_id"], {"status": "error"}, user_id)
        raise ProvisioningFailedError(
            "Connector infrastructure could not be set up. Any partially created "
            "resources were automatically rolled back. Please try again, or delete "
            "this connector and contact an administrator if the problem persists."
        ) from e

    return infra_snake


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
    try:
        config = declaration.validate_config(config_of(item))
        check_deliverable(config)
    except ConfigInvalid as exc:
        raise _invalid(f"The connector's settings do not satisfy {target}", exc) from exc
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
) -> None:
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
    try:
        check_environment(variables)
    except ConfigInvalid as exc:
        raise _invalid(
            f"The connector's settings do not fit {deployed_version}'s worker", exc
        ) from exc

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
