"""Connector CRUD + connectivity test + external ID rotation routes."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from botocore.exceptions import ClientError
from domain import force_delete, lifecycle_events, route_refilter
from domain import provisioning as run_state
from domain import webhook_lifecycle as hooks
from domain.connectivity import connectivity_passed, hint_for
from domain.declaration import (
    ConfigInvalid,
    declaration_of,
    merge_patch,
    uses_store_webhook,
    version_policy_refusal,
)
from domain.deletion_disposition import disposition_summary
from domain.external_id_rotation import DEFAULT_GRACE_HOURS, rotation_record
from domain.ingest_mode import WEBHOOK, ingest_mode, tick_minutes, webhook_state
from domain.integration_checks import due_checks
from domain.integration_fit import integration_requirements, misfit
from domain.naming import is_media_lake_bucket
from domain.prefix_scope import prefixes_overlap
from domain.route_refilter import (
    ROUTE_PATTERN_VERSION,
    STALE_FIELD,
    VERSION_FIELD,
    routes_need_refilter,
)
from domain.satellite_mapping import (
    UnsupportedRegionError,
    map_connector_to_satellite,
)
from domain.storage_identity import StorageOverlap
from domain.sync_engine import platform_schedules_sync
from domain.version_retention import (
    EFFECTIVE_FIELD,
    RETENTION_CHANGED,
    effective_policy,
    policy_changed,
    retention_changed_detail,
)
from domain.worker_settings import check_deliverable
from infra import connector_outbox, delete_cleanup, satellite_directory
from infra.worker_config import push_worker_config, set_worker_max_concurrency
from infra.worker_dispatch import CONNECTOR_NOT_PROVISIONED, WorkerCallFailed, invoke_worker
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import (
    ConflictError,
    ForbiddenError,
    MediaLakeError,
    NotFoundError,
)
from shared_utilities.pagination import parse_page_size

import webhook_endpoints
import webhook_flow
from backlog import buffered_event_counts
from handler import (
    CONNECTOR_PRESERVE_KEYS,
    _get_sqs_client,
    _publish_event,
    _to_detail,
    _to_summary,
    app,
    config_of,
    declaration_for,
    idempotency,
    logger,
    metrics,
    provisioner,
    recording,
    repository,
    tracer,
)
from integration_lookup import (
    IntegrationLookupError,
    IntegrationLookupUnavailable,
    lookup_integration,
    test_integration,
)
from models import (
    ConnectivityTestResult,
    CreateConnectorRequest,
    DeleteConnectorRequest,
    UpdateConnectorRequest,
)
from provisioner import ConnectorProvisioner
from provisioning_flow import (
    _connector_registry,
    _deregister_connector_schedule,
    apply_full_sync_schedule,
    clear_unfinished_build,
    dispatch_run,
    landing_teardown_resources,
    new_run_id,
    plan_keys_for,
    refresh_connector_role_policy,
    set_worker_function_concurrency,
    worker_function_resources,
)
from provisioning_guard import refuse_while_awaiting_setup, refuse_while_provisioning
from repository import ConnectorChanged, WebhookTransitionRefused, _snake_case_dict
from setup_flow import SetupCheckRefused, run_setup_check

CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")


def _deregister_connector_runtime_resources(
    *,
    tenant_id: str,
    connector_id: str,
    resources: dict,
    keep: set[tuple[str, str]] | None = None,
) -> None:
    """Remove connector runtime-resource records on deprovision (best-effort).

    ``keep`` holds ``(resource_type, physical_id)`` of resources the deprovision could
    not delete: their rows stay, so the uninstall sweeper still deletes them.
    """
    keep = keep or set()
    registry = _connector_registry()
    if registry is None:
        return
    try:
        from shared_utilities.runtime_registry import ResourceType, is_keep_only

        def _dereg(resource_type, physical_id):
            if not physical_id or (str(resource_type), physical_id) in keep:
                return
            registry.deregister(
                tenant_id=tenant_id,
                service="connectors",
                resource_type=resource_type,
                physical_id=physical_id,
            )

        lambda_name = resources.get("lambda_function_name", "")
        _dereg(ResourceType.LAMBDA, lambda_name)
        if lambda_name:
            _dereg(ResourceType.LOG_GROUP, f"/aws/lambda/{lambda_name}")
        _dereg(ResourceType.EVENT_SOURCE_MAPPING, resources.get("event_source_mapping_uuid", ""))
        _dereg(ResourceType.EVENT_SOURCE_MAPPING, resources.get("dlq_escalator_mapping_uuid", ""))
        _dereg(ResourceType.EVENTBRIDGE_RULE, resources.get("event_bridge_rule_name", ""))
        for arn in (resources.get("event_bridge_subscriber_arns") or "").split(","):
            _dereg(ResourceType.EVENTSV2_SUBSCRIBER, arn)
        _dereg(ResourceType.SCHEDULER_SCHEDULE, resources.get("scheduled_sync_name", ""))
        _dereg(ResourceType.SCHEDULER_SCHEDULE, resources.get("tick_schedule_name", ""))
        for arn_key in ("sqs_queue_arn", "dlq_tier1_arn", "dlq_tier2_arn"):
            arn = resources.get(arn_key, "")
            if arn:
                _dereg(ResourceType.SQS_QUEUE, arn.split(":")[-1])
        _dereg(
            ResourceType.IAM_ROLE,
            (resources.get("connector_role_arn", "") or "").split("/")[-1],
        )
        for alarm in [resources.get("error_alarm_name", ""), *resources.get("alarm_names", [])]:
            _dereg(ResourceType.CLOUDWATCH_ALARM, alarm)
        # Whatever else the build registered, by the one mapping that registers it: a
        # landing connector's ingest function and log group, its hooks queues, mapping and
        # key, and the declared worker functions' rows. A kept (keep-only) resource is
        # never deregistered here: its row is the record that it still exists.
        from provisioning_flow import _runtime_rows  # noqa: PLC0415

        for resource_type, physical_id, _arn, _fields in _runtime_rows(resources):
            if not is_keep_only(resource_type):
                _dereg(resource_type, physical_id)
        if (resources.get("tiering") or {}).get("enabled"):
            # deprovision_connector removed the tier lifecycle rules from the bucket.
            _deregister_tier_rules(
                connector_id, tenant_id, config_of(resources).get("bucketName", "")
            )
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning(
            "Failed to deregister connector runtime resources",
            extra={"connector_id": connector_id, "error": str(exc)},
        )


def _invalid_config(exc: ConfigInvalid):
    """400 naming each problem by its path, so a form can show it beside its setting."""
    return error_response(
        400,
        "INVALID_CONFIG",
        "The connector's settings are invalid",
        details=[{"field": e["path"], "message": e["message"]} for e in exc.errors],
    )


def _outputs_optional(declaration):
    """The declaration with each setting ``setup.outputs`` names no longer required.

    The customer types those settings back after they deploy their side, so the form
    cannot ask for them at create, and an ``awaiting_setup`` connector has none yet.
    """
    return declaration.with_optional_outputs()


def _version_policy_refused(declaration, version_retention, import_history, record=None):
    """400 when the request's version policy does not apply to the type's storage.

    ``record`` (an existing connector) covers one case the declaration cannot: a connector
    that predates declared settings and has a customer's S3 bucket on its record.
    """
    if record is not None and not declaration.declared:
        storage = lifecycle_events.s3_storage_of(record)
        if storage is not None and storage.get("ownership") != lifecycle_events.LANDING_OWNERSHIP:
            return None
    reason = version_policy_refusal(
        declaration, version_retention=version_retention, import_history=import_history
    )
    if reason is None:
        return None
    return error_response(400, "VERSION_POLICY_NOT_APPLICABLE", reason)


def _transition_refused():
    """``409`` while the store webhook is being set up or turned off."""
    return error_response(
        409,
        hooks.WEBHOOK_TRANSITION_IN_PROGRESS,
        "The store webhook is being set up or turned off; try again when it has finished",
    )


def _webhooks_unavailable():
    return error_response(
        503,
        hooks.WEBHOOKS_UNAVAILABLE,
        "Webhook mode is not available in this deployment (the hooks API is not deployed)",
        field="ingestMode",
    )


def _wants_webhook(declaration, config: dict | None) -> bool:
    """Whether settings ask for webhook mode on a type that can have it (``notify``)."""
    return uses_store_webhook(declaration) and ingest_mode(config) == WEBHOOK


def _unfit_integration(tenant_id: str, declaration, config: dict, *, only_changed_from=None):
    """A 400/503 when an integration the settings name does not fit its declaration.

    ``None`` when every named integration fits (or none is named). With
    ``only_changed_from`` (the settings before an update), integrations already in
    effect are not re-asked about: an unchanged setting is not a new binding.
    """
    before = (
        {
            r.integration_id
            for r in integration_requirements(declaration.parameters, only_changed_from)
        }
        if only_changed_from is not None
        else set()
    )
    for requirement in integration_requirements(declaration.parameters, config):
        if requirement.integration_id in before:
            continue
        try:
            fit = lookup_integration(tenant_id, requirement.integration_id)
        except IntegrationLookupError as exc:
            return error_response(
                400, exc.code, str(exc), details=[{"field": requirement.field, "message": str(exc)}]
            )
        except IntegrationLookupUnavailable as exc:
            logger.error(
                "Integration could not be checked; the connector change is refused",
                extra={"integration_id": requirement.integration_id, "error": str(exc)},
            )
            return error_response(
                503,
                "INTEGRATIONS_UNAVAILABLE",
                "The integration could not be checked with the integrations service; retry",
            )
        why = misfit(requirement, fit)
        if why:
            return error_response(
                400,
                "INTEGRATION_MISMATCH",
                f"The integration named by {requirement.field!r} does not fit this connector: "
                f"it {why}",
                details=[{"field": requirement.field, "message": f"{why}"}],
            )
    return None


#: What a refused integration check says, by the refusal or probe reason.
_CHECK_MESSAGES = {
    "MISSING": "A {purpose} integration is required when this option is on",
    "SAME_INTEGRATION": "The {purpose} integration must be a different integration from {other}",
    "INTEGRATION_NOT_FOUND": "The {purpose} integration was not found",
}


#: How a check's purpose reads in a refusal's sentence, when it is not its own name.
_PURPOSE_WORDS = {"webhook_signing": "webhook"}


def _failed_integration_check(
    tenant_id: str, declaration, before, after: dict, *, purposes: set[str] | None = None
):
    """A 400/503 when a declared integration check that is due refuses the change.

    ``before`` is ``None`` on create. Checks run in declaration order, the first
    refusal answers, and nothing is provisioned or pushed before this returns ``None``.
    The connection test runs in the integrations service; this service sends only the
    integration id and an expectation and reads back pass or fail and a reason.
    ``purposes`` limits the run to checks of those purposes (a webhook activation retry
    runs only the ``webhook`` one).
    """
    for due in due_checks(declaration, before, after):
        if purposes is not None and due.check.purpose not in purposes:
            continue
        reason = due.refusal
        message = None
        if reason is None:
            try:
                outcome = test_integration(tenant_id, due.integration_id, due.expect or {})
            except IntegrationLookupError as exc:
                reason = exc.code
            except IntegrationLookupUnavailable as exc:
                logger.error(
                    "Integration connection test unavailable; the connector change is refused",
                    extra={"integration_id": due.integration_id, "error": str(exc)},
                )
                return error_response(
                    503,
                    "INTEGRATIONS_UNAVAILABLE",
                    "The integration could not be checked with the integrations service; retry",
                )
            else:
                if outcome.passed:
                    continue
                reason = outcome.reason
                message = (
                    f"The {_PURPOSE_WORDS.get(due.check.purpose, due.check.purpose)} "
                    f"integration failed its connection test: {outcome.message}"
                )
        if message is None:
            message = _CHECK_MESSAGES.get(reason, "The {purpose} integration was refused").format(
                purpose=due.check.purpose, other=due.check.distinct_from
            )
        return error_response(
            400,
            due.error_code,
            message,
            details=[{"field": due.field, "reason": reason, "message": message}],
        )
    return None


def _overlapping_s3_connector(tenant_id: str, config: dict) -> dict | None:
    """An S3 connector that already watches this bucket under an overlapping prefix.

    Two connectors on one bucket with overlapping prefixes would register every object
    twice. S3-specific, like the rest of S3's provisioning.
    """
    bucket = config.get("bucketName")
    if not bucket:
        return None
    token: str | None = None
    while True:
        items, token = repository.list_connectors(
            tenant_id=tenant_id, connector_type="s3", limit=200, next_token=token
        )
        for other in items:
            if other.get("status") == "deleted":
                continue
            other_config = config_of(other)
            if other_config.get("bucketName") == bucket and prefixes_overlap(
                other_config.get("prefix") or "", config.get("prefix") or ""
            ):
                return other
        if not token:
            return None


@app.get("/connectors")
@tracer.capture_method
def list_connectors():
    """List connectors for the caller's tenant."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    status_filter = app.current_event.get_query_string_value("status")
    type_filter = app.current_event.get_query_string_value("type")
    limit = parse_page_size(
        app.current_event.query_string_parameters, "limit", default=20, maximum=100
    )
    next_token = app.current_event.get_query_string_value("nextToken")
    limit = max(1, min(limit, 100))
    metrics.add_metric(name="ListConnectors", unit=MetricUnit.Count, value=1)

    items, cursor = repository.list_connectors(
        tenant_id=tenant_id,
        status=status_filter,
        connector_type=type_filter,
        limit=limit,
        next_token=next_token,
    )
    active_items = [item for item in items if item.get("status") != "deleted"]
    summaries = [_to_summary(item) for item in active_items]

    # Best-effort: fetch ingestion backlog counts in parallel for connectors that
    # have an ingestion queue URL stored. Failures leave the field as None.
    try:
        queue_pairs = [
            (item["connector_id"], item["sqs_queue_url"])
            for item in active_items
            if item.get("sqs_queue_url")
        ]
        if queue_pairs:
            counts = buffered_event_counts(_get_sqs_client(), queue_pairs)
            for summary in summaries:
                cid = summary.get("connectorId")
                if cid in counts:
                    summary["bufferedEventCount"] = counts[cid]
    except Exception as _exc:  # noqa: BLE001
        logger.warning(
            "Failed to fetch buffered event counts for list",
            extra={"error": str(_exc)},
        )

    return paginated_response(
        summaries,
        next_cursor=cursor,
        page_size=limit,
        preserve_keys=CONNECTOR_PRESERVE_KEYS,
    )


@app.get("/connectors/available-buckets")
@tracer.capture_method
def list_available_buckets():
    """List S3 buckets available for connector creation.

    Discovers buckets in the primary account and all active satellite accounts.
    For cross-account satellites, assumes the MediaLakeExecutionRole to list buckets.

    Buckets that Media Lake itself deployed — the CDK-declared buckets (assets,
    logs, config, the Uploads intake bucket, …) and any bucket the platform
    provisions at runtime — are excluded from the result so they never appear in
    the connector picker / dropdown. They are platform-internal and must not be
    offered as a customer S3 connector source. Classification is by the
    deployment's ``{resource_prefix}-{environment}-`` naming stem
    (see :func:`domain.naming.is_media_lake_bucket`).

    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="ListAvailableBuckets", unit=MetricUnit.Count, value=1)

    # Resolve this deployment's naming stem once. Both are injected into the
    # connectors API Lambda by the CDK (see ``connector_service_stack.py``);
    # ``ENVIRONMENT`` is auto-injected by the Lambda factory. When either is
    # absent (an unexpected misconfiguration) ``is_media_lake_bucket`` returns
    # False for every bucket, so discovery degrades to the prior behaviour
    # rather than hiding everything.
    resource_prefix = os.environ.get("RESOURCE_PREFIX", "")
    environment = os.environ.get("ENVIRONMENT", "")

    def _is_media_lake_bucket(name: str) -> bool:
        return is_media_lake_bucket(name, resource_prefix=resource_prefix, environment=environment)

    # Get existing connectors to mark already-connected buckets
    existing, _ = repository.list_connectors(tenant_id=tenant_id, limit=200)
    connected_buckets = {
        config_of(c).get("bucketName") for c in existing if c.get("status") != "deleted"
    }

    primary_account_id = os.environ.get("AWS_ACCOUNT_ID", "")
    if not primary_account_id:
        import re as _re

        fn_arn = os.environ.get("AWS_LAMBDA_FUNCTION_ARN", "")
        m = _re.search(r":(\d{12}):", fn_arn)
        primary_account_id = m.group(1) if m else ""

    buckets: list[dict] = []

    # 1. List buckets in the primary account
    s3_client = boto3.client("s3")
    try:
        response = s3_client.list_buckets()
        for b in response.get("Buckets", []):
            bucket_name = b["Name"]
            # Hide Media Lake / CDK-deployed buckets from the connector picker.
            if _is_media_lake_bucket(bucket_name):
                continue
            try:
                location = s3_client.get_bucket_location(Bucket=bucket_name)
                region = location.get("LocationConstraint") or "us-east-1"
            except ClientError:
                # Unknown, not a guess: the bucket's settings detect it at create.
                region = None

            buckets.append(
                {
                    "name": bucket_name,
                    "region": region,
                    "accountId": primary_account_id,
                    "source": "primary",
                    "createdAt": b.get("CreationDate", "").isoformat()
                    if b.get("CreationDate")
                    else None,
                    "alreadyConnected": bucket_name in connected_buckets,
                }
            )
    except ClientError as e:
        logger.warning("Failed to list primary account buckets", extra={"error": str(e)})

    # 2. List buckets in cross-account satellites (read from the config API)
    try:
        cross_account = [
            s
            for s in satellite_directory.active_satellites(tenant_id)
            if s.get("type") in ("cross-account-same-region", "cross-account-cross-region")
        ]
        seen_accounts: set[str] = set()
        for sat in cross_account:
            acct = sat.get("accountId", "")
            exec_role = sat.get("executionRoleArn") or ""
            ext_id = sat.get("externalId") or ""
            display_name = sat.get("displayName", "")

            if not acct or acct == primary_account_id or acct in seen_accounts:
                continue
            seen_accounts.add(acct)

            if not exec_role or not ext_id:
                continue

            # AssumeRole into the target account
            try:
                sts = boto3.client("sts")
                creds = sts.assume_role(
                    RoleArn=exec_role,
                    RoleSessionName="ml-list-buckets",
                    ExternalId=ext_id,
                    DurationSeconds=900,
                )["Credentials"]
                # Audit every cross-account AssumeRole — no secrets logged.
                logger.info(
                    "cross-account AssumeRole succeeded",
                    extra={
                        "audit": "assume_role",
                        "role_arn": exec_role,
                        "account_id": acct,
                        "session": "ml-list-buckets",
                    },
                )

                cross_s3 = boto3.client(
                    "s3",
                    aws_access_key_id=creds["AccessKeyId"],
                    aws_secret_access_key=creds["SecretAccessKey"],
                    aws_session_token=creds["SessionToken"],
                )
                cross_resp = cross_s3.list_buckets()
                for b in cross_resp.get("Buckets", []):
                    bucket_name = b["Name"]
                    # Hide Media Lake-deployed buckets in the satellite account
                    # too — satellite-side platform buckets are provisioned with
                    # the same {resource_prefix}-{environment}- naming stem.
                    if _is_media_lake_bucket(bucket_name):
                        continue
                    try:
                        loc = cross_s3.get_bucket_location(Bucket=bucket_name)
                        region = loc.get("LocationConstraint") or "us-east-1"
                    except ClientError:
                        region = None

                    buckets.append(
                        {
                            "name": bucket_name,
                            "region": region,
                            "accountId": acct,
                            "source": "cross-account",
                            "satelliteDisplayName": display_name,
                            "createdAt": b.get("CreationDate", "").isoformat()
                            if b.get("CreationDate")
                            else None,
                            "alreadyConnected": bucket_name in connected_buckets,
                        }
                    )
            except ClientError as e:
                logger.warning(
                    "Failed to list buckets in cross-account",
                    extra={"account_id": acct, "error": str(e)},
                )
    except Exception as e:
        logger.warning("Failed to query satellites for bucket discovery", extra={"error": str(e)})

    return json_response(buckets)


def _deployment_fields(tenant_id: str, config: dict) -> dict:
    """Where an S3 connector's bucket is deployed: its account, Region and satellite.

    A ``bucketAccountId`` other than this deployment's names a cross-account bucket.
    The bucket's Region is detected and matched to one of the tenant's active
    satellites, read from the config API. A bucket in this account and another Region
    with no satellite keeps the request's Region. Any other mapping failure is logged
    and the request's Region kept. Decided before the record exists, so the record (and
    ``ConnectorCreated``) are complete from the start. A detected Region that differs
    from the settings' is settled in them (``fields["config"]``): it is an immutable
    setting, which only a person's update is held to. S3-specific, like the rest of
    S3's provisioning.

    Raises:
        UnsupportedRegionError: a cross-account bucket that no satellite serves.
    """
    fields: dict = {}
    bucket_account_id = config.get("bucketAccountId") or ""
    if bucket_account_id and bucket_account_id != os.environ.get("AWS_ACCOUNT_ID", ""):
        fields["deployment_account_id"] = bucket_account_id
        fields["deployment_region"] = config.get("bucketRegion") or ""

    primary_region = os.environ.get("AWS_REGION", "us-east-1")
    primary_account_id = os.environ.get("AWS_ACCOUNT_ID", "")
    if not primary_account_id:
        return fields
    bucket_account = bucket_account_id or primary_account_id
    try:
        s3_client = boto3.client("s3")
        mapping = map_connector_to_satellite(
            bucket_name=config.get("bucketName") or "",
            account_id=bucket_account,
            tenant_id=tenant_id,
            primary_region=primary_region,
            primary_account_id=primary_account_id,
            get_bucket_location=lambda bucket: s3_client.get_bucket_location(Bucket=bucket).get(
                "LocationConstraint"
            ),
            query_active_satellites=satellite_directory.active_satellites,
        )
    except UnsupportedRegionError:
        if bucket_account != primary_account_id:
            raise
        # A bucket in this account but another Region needs no satellite: the
        # provisioner deploys there directly.
        return fields
    except Exception as e:  # noqa: BLE001 - mapping is best-effort, as before
        logger.warning(
            "Satellite mapping failed — proceeding with default region", extra={"error": str(e)}
        )
        return fields
    if mapping:
        fields.update(
            {
                "deployment_region": mapping.deployment_region,
                "deployment_account_id": mapping.deployment_account_id,
                "satellite_id": mapping.satellite_id,
                "satellite_mode": mapping.satellite_mode,
            }
        )
        if mapping.deployment_region != config.get("bucketRegion"):
            fields["config"] = {**config, "bucketRegion": mapping.deployment_region}
        logger.info(
            "Connector mapped to satellite",
            extra={
                "satellite_id": mapping.satellite_id,
                "deployment_region": mapping.deployment_region,
            },
        )
    return fields


# --- What a connector type checks and does around create ---------------------------


def _refuse_overlapping_bucket(tenant_id: str, config: dict):
    """409 when another connector of the tenant watches an overlapping prefix."""
    overlap = _overlapping_s3_connector(tenant_id, config)
    if overlap is None:
        return None
    name = overlap.get("name") or overlap["connector_id"]
    return error_response(
        409,
        "CONNECTOR_OVERLAP",
        f"Connector {name!r} already watches this bucket under an overlapping prefix",
        details=[{"field": "prefix", "message": f"overlaps the prefix of {name!r} on this bucket"}],
    )


@dataclass(frozen=True)
class _CreateRules:
    """A connector type's own steps around ``POST /connectors``.

    ``refuse`` answers a refusal (an error response) or ``None``; ``placement`` decides
    where the storage's resources live and answers the record's deployment fields (it
    may also return a normalised ``config``), or is ``None`` when the type has nothing
    to place; ``after_create`` runs once the record exists. Every rule calls the module
    function by name at call time, so a type's checks stay in one place here.
    """

    refuse: Callable[[str, dict], Any] = lambda _tenant_id, _config: None
    #: ``(tenant_id, before, after)`` on a settings change; a refusal or ``None``.
    refuse_change: Callable[[str, dict, dict], Any] = lambda _tenant_id, _before, _after: None
    placement: Callable[[str, dict], dict] | None = None
    after_create: Callable[[str, dict, str], Any] = lambda _tenant_id, _item, _user_id: None


#: Connector type -> its create rules. A type that is not listed has none.
_CREATE_RULES: dict[str, _CreateRules] = {
    "s3": _CreateRules(
        refuse=lambda tenant_id, config: _refuse_overlapping_bucket(tenant_id, config),
        placement=lambda tenant_id, config: _deployment_fields(tenant_id, config),
        after_create=lambda tenant_id, item, user_id: refresh_effective_version_retention(
            tenant_id, item, user_id
        ),
    ),
}


def _create_rules(connector_type: str) -> _CreateRules:
    return _CREATE_RULES.get(connector_type, _CreateRules())


@app.post("/connectors")
@tracer.capture_method
def create_connector():
    """Create a connector of a declared type with validated settings."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id
    request = parse_request_body(app, CreateConnectorRequest)
    metrics.add_metric(name="CreateConnector", unit=MetricUnit.Count, value=1)

    # Idempotency check — return cached response for duplicate requests
    if idempotency:
        idem_key = idempotency.get_idempotency_key()
        if idem_key:
            cached = idempotency.check_and_store(idem_key, None)
            if cached:
                logger.info(
                    "Idempotent request — returning cached response", extra={"key": idem_key}
                )
                return json_response(cached, status_code=202, preserve_keys=CONNECTOR_PRESERVE_KEYS)

    # The type's newest version is the one provisioning deploys, so its declaration is
    # the one the settings must satisfy.
    connector_type = request.connectorType
    version_entry = repository.get_latest_version(connector_type)
    if version_entry is None:
        return error_response(
            400,
            "UNKNOWN_CONNECTOR_TYPE",
            f"No published version of connector type {connector_type!r}",
            field="connectorType",
        )
    declaration = declaration_of(version_entry.template)
    if not declaration.declared:
        return error_response(
            400,
            "UNDECLARED_CONNECTOR_TYPE",
            f"Connector type {connector_type!r} {version_entry.version} does not declare its "
            "settings, so it cannot be created",
            field="connectorType",
        )
    refused_policy = _version_policy_refused(
        declaration,
        request.versionRetention,
        request.importHistory if request.importHistory else None,
    )
    if refused_policy is not None:
        return refused_policy
    try:
        config = _outputs_optional(declaration).validate_config(request.config)
        check_deliverable(config)
    except ConfigInvalid as exc:
        return _invalid_config(exc)
    unfit = _unfit_integration(tenant_id, declaration, config)
    if unfit is not None:
        return unfit
    refused = _failed_integration_check(tenant_id, declaration, None, config)
    if refused is not None:
        return refused
    wants_webhook = _wants_webhook(declaration, config)
    if wants_webhook and not webhook_flow.hooks_available():
        return _webhooks_unavailable()

    rules = _create_rules(connector_type)
    refused_by_type = rules.refuse(tenant_id, config)
    if refused_by_type is not None:
        return refused_by_type
    # Where the storage is deployed is part of its identity, so it is decided before
    # the record exists and the record (and ConnectorCreated) are complete.
    deployment_fields: dict = {}
    if rules.placement is not None:
        try:
            deployment_fields = rules.placement(tenant_id, config)
        except UnsupportedRegionError as e:
            available = [
                {
                    "satelliteId": s.satellite_id,
                    "region": s.region,
                    "accountId": s.account_id,
                    "displayName": s.display_name,
                }
                for s in e.available_satellites
            ]
            return error_response(
                400,
                "UNSUPPORTED_REGION",
                str(e),
                details=[
                    {"field": "bucketRegion", "message": e.bucket_region},
                    {"field": "availableSatellites", "message": str(available)},
                ],
            )
        config = deployment_fields.pop("config", config)
    if declaration.source_storage is not None:
        # Where the files come from, resolved from the settings now, so every lifecycle
        # event carries it from the first one.
        deployment_fields["source_storage"] = declaration.source_storage.resolve(config)
    # The record is born ``provisioning``, on step 1 of its run: the settings are saved.
    plan_keys = plan_keys_for(declaration)
    deployment_fields["provisioning"] = run_state.initial_block(
        run_state.total_steps(plan_keys),
        datetime.now(UTC),
        run_id=new_run_id(),
        step_keys=run_state.step_keys_for(plan_keys),
    )

    # One write: the record, its storage registration and ConnectorCreated (the
    # transactional outbox). The registry refuses a race the scan above cannot see.
    record_created, created_events = recording(
        lifecycle_events.CREATED, user_id, extra={"connectorType": connector_type}
    )
    try:
        item = repository.create_connector(
            tenant_id,
            {
                "name": request.name,
                "description": request.description,
                "connector_type": connector_type,
                "config": config,
                # No worker exists yet, so the record takes no intake until its run ends
                # (``lifecycle_events.ingest_state_of``).
                "status": run_state.PROVISIONING_STATUS,
                **(
                    {"version_retention": request.versionRetention.model_dump(mode="json")}
                    if request.versionRetention is not None
                    else {}
                ),
                **({"import_history": request.importHistory} if request.importHistory else {}),
            },
            user_id,
            extra_fields=deployment_fields,
            record_events=record_created,
        )
    except StorageOverlap as exc:
        return error_response(
            409,
            "CONNECTOR_STORAGE_OVERLAP",
            str(exc),
            details=[
                {
                    "bucketName": exc.bucket,
                    "prefix": exc.prefix,
                    "existingConnectorId": exc.existing_connector_id,
                    "existingPrefix": exc.existing_prefix,
                }
            ],
        )
    logger.info("Connector created", extra={"connector_id": item["connector_id"]})
    connector_outbox.publish(created_events)
    rules.after_create(tenant_id, item, user_id)

    # The infrastructure (Lambda, SQS queues, EventBridge rule) takes about 30 seconds, which
    # API Gateway's 29-second cap does not allow: the record is answered as ``provisioning``
    # and the provisioning worker builds it, reporting each step on the record and on the
    # tenant's realtime channel. The flow lives in ``provisioning_flow``, so the worker, the
    # managed-intake seeder and a retry run the same code.
    item = dispatch_run(item, user_id)

    detail = _to_detail(item)

    # Store actual response for idempotency (second step)
    if idempotency:
        idem_key = idempotency.get_idempotency_key()
        if idem_key:
            idempotency.store_response(idem_key, detail)

    return json_response(detail, status_code=202, preserve_keys=CONNECTOR_PRESERVE_KEYS)


@app.post("/connectors/<connector_id>/provision")
@tracer.capture_method
def retry_provisioning(connector_id: str):
    """Retry the provisioning of a connector whose last run failed."""
    ctx = get_current_context()
    tenant_id, user_id = ctx.tenant_id, ctx.user_id
    metrics.add_metric(name="RetryProvisioning", unit=MetricUnit.Count, value=1)
    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    now = datetime.now(UTC)
    if (
        run_state.of(item).get("state") == run_state.RUNNING or run_state.is_provisioning(item)
    ) and not run_state.is_stalled(item, now):
        return _provisioning_in_progress()
    if item.get("lambda_function_name"):
        return error_response(
            409,
            "ALREADY_PROVISIONED",
            "This connector already has its worker; nothing to provision",
        )
    version_entry = repository.get_latest_version(item.get("connector_type", ""))
    if version_entry is None:
        return error_response(
            409,
            "NO_WORKER_VERSION",
            f"No published Worker version exists for connector type {item.get('connector_type')!r}",
        )
    declaration = declaration_of(version_entry.template)
    plan_keys = plan_keys_for(declaration)
    block = run_state.initial_block(
        run_state.total_steps(plan_keys),
        now,
        run_id=new_run_id(),
        step_keys=run_state.step_keys_for(plan_keys),
    )
    # The status and the new run in one conditional write: of two retries only one wins.
    written = repository.update_connector(
        tenant_id,
        connector_id,
        {"status": run_state.PROVISIONING_STATUS, "status_message": None, "provisioning": block},
        user_id,
        expected_updated_at=item.get("updated_at"),
    )
    if written is None:
        return _provisioning_in_progress()
    written = dispatch_run(written, user_id)
    return json_response(
        _to_detail(written), status_code=202, preserve_keys=CONNECTOR_PRESERVE_KEYS
    )


def _provisioning_in_progress():
    return error_response(
        409,
        "CONNECTOR_PROVISIONING",
        "This connector is still being provisioned. Wait for it to finish.",
    )


@app.get("/connectors/<connector_id>")
@tracer.capture_method
def get_connector(connector_id: str):
    """Get connector details."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetConnector", unit=MetricUnit.Count, value=1)
    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    return json_response(_to_detail(item), preserve_keys=CONNECTOR_PRESERVE_KEYS)


def _apply_platform_settings(
    *, tenant_id: str, user_id: str, connector: dict, before: dict, after: dict
) -> None:
    """Apply what changed among the settings the platform acts on itself:
    ``maxConcurrency`` (the event-source mapping's cap), ``fullSyncSchedule`` (the
    platform's scheduled sync), the tick interval (``pollIntervalMinutes``, or
    ``reconcileIntervalMinutes`` once a webhook is committed:
    :func:`domain.ingest_mode.tick_minutes`), a poll connector's
    ``integration_reference`` settings (its role's secret grants) and an S3
    connector's ``prefix`` / ``prefixFilter`` (its event route's filter).

    The tick is compared under the record's one ``webhook.state``, so a change of
    ``ingestMode`` alone never moves it: the activation commit and the deactivation do."""
    state = webhook_state(connector)
    if connector.get("tick_schedule_name") and tick_minutes(before, state) != tick_minutes(
        after, state
    ):
        provisioner.set_tick_interval(
            connector["tick_schedule_name"], minutes=tick_minutes(after, state)
        )
    if connector.get("tick_schedule_name"):
        declaration = declaration_for(connector)
        if declaration.integration_references(before) != declaration.integration_references(after):
            # A mutable integration setting (a write integration, say) names a secret the
            # worker role must be able to read: the grants follow the settings.
            refresh_connector_role_policy({**connector, "config": after})
        # A declared worker function's concurrency cap follows its setting.
        for fn in declaration.functions:
            if fn.max_concurrency(before) != fn.max_concurrency(after):
                set_worker_function_concurrency(connector, fn, after)
    changed = _route_fields_changed(before, after)
    rule_name = connector.get("event_bridge_rule_name") or ""
    subscriber_arns = connector.get("event_bridge_subscriber_arns") or ""
    if routes_need_refilter(changed) and (rule_name or subscriber_arns):
        # The route (classic rule or EventsV2 subscribers) matches by bucket and
        # prefix; a prefix change must move it, or it keeps matching the old scope.
        provisioner.update_connector_filter(
            rule_name=rule_name,
            # A landing connector's route is on its landing bucket, not a setting.
            bucket_name=str(connector.get("landing_bucket_name") or after.get("bucketName", "")),
            prefix=after.get("prefix"),
            subscriber_arns=subscriber_arns,
            part_ingest=route_refilter.part_ingest(connector),
        )
    if before.get("maxConcurrency") != after.get("maxConcurrency"):
        set_worker_max_concurrency(connector, after.get("maxConcurrency"))
    if before.get("fullSyncSchedule") != after.get("fullSyncSchedule") and platform_schedules_sync(
        declaration_for(connector)
    ):
        apply_full_sync_schedule(
            tenant_id=tenant_id,
            connector_id=connector["connector_id"],
            bucket_name=after.get("bucketName", ""),
            schedule=after.get("fullSyncSchedule"),
            user_id=user_id,
        )


def _route_fields_changed(before: dict, after: dict) -> set[str]:
    """The record fields a settings change moves that an S3 connector's route matches on."""
    return {
        field
        for field, key in (("prefix", "prefix"), ("prefix_filter", "prefixFilter"))
        if before.get(key) != after.get(key)
    }


def _apply_settings_to_worker(
    *, tenant_id: str, user_id: str, current: dict, before: dict, after: dict
) -> None:
    """Make a settings change real on the running connector before it is recorded.

    The worker gets the new ``CONNECTOR_CONFIG``, then the platform settings change.
    All or nothing: when a step fails, every step already taken is put back to
    ``before`` and the failure re-raised, so neither the record nor the worker claims
    settings the other does not have. A failure while putting things back is logged —
    the original failure is the one the caller reports.
    """
    if (
        before.get("fullSyncSchedule") != after.get("fullSyncSchedule")
        and after.get("fullSyncSchedule")
        and platform_schedules_sync(declaration_for(current))
    ):
        # Checked before anything changes: a schedule this deployment cannot run must
        # not leave a worker already holding the new settings.
        if not (os.environ.get("SYNC_LAMBDA_ARN") and os.environ.get("SCHEDULER_ROLE_ARN")):
            raise RuntimeError("scheduled sync is not configured in this deployment")
    push_worker_config(current, after)
    try:
        _apply_platform_settings(
            tenant_id=tenant_id, user_id=user_id, connector=current, before=before, after=after
        )
    except Exception:
        try:
            _apply_platform_settings(
                tenant_id=tenant_id, user_id=user_id, connector=current, before=after, after=before
            )
            push_worker_config(current, before)
        except Exception as undo:  # noqa: BLE001 — the original failure is the one to report
            logger.error(
                "Could not restore the connector's previous settings on its worker",
                extra={"connector_id": current.get("connector_id"), "error": str(undo)},
            )
        raise


def _undo(step: str, event: str, connector_id: str, action) -> None:
    """One best-effort undo of a pause or resume step, logged when it fails."""
    try:
        action()
    except Exception as exc:  # noqa: BLE001 — the next pause or resume converges it
        logger.error(event, extra={"connector_id": connector_id, "step": step, "error": str(exc)})


class _LandingIntakeRefused(Exception):
    """``set_landing_intake`` answered with a refusal (``response``) instead of switching."""

    def __init__(self, response: object) -> None:
        super().__init__("landing intake refused")
        self.response = response


def _pause_or_resume_webhook(
    *, tenant_id: str, user_id: str, current: dict, updates: dict, now
) -> tuple[dict | None, object | None]:
    """Pause or resume a connector whose store webhook is committed.

    The worker dispatch is the last step, after every step that can still be undone:
    once its ``pause`` or ``resume`` message is on the queue it cannot be taken back.
    Pause: tick off, endpoint ``paused``, the conditional record write, ``webhook_pause``.
    Resume: endpoint ``active``, tick on, the record write, ``webhook_resume``. A failed
    step undoes every earlier one and answers ``502 CONNECTOR_TRIGGER_FAILED`` (``409``
    for a record write a transition refused); no worker invoke follows a failed step.
    The hooks event-source mapping is never touched, so the worker consumes the message.
    Returns ``(record, None)`` or ``(None, response)``.
    """
    connector_id = current["connector_id"]
    pausing = updates["status"] == "inactive"
    schedule = current.get("tick_schedule_name")
    endpoint_id = str(current.get(hooks.ENDPOINT_ID_FIELD) or "")
    undo_event = "webhook_pause_undo_failed" if pausing else "webhook_resume_undo_failed"
    trigger_failed = error_response(
        502, "CONNECTOR_TRIGGER_FAILED", "The connector's schedule could not be changed; retry"
    )

    def tick(enabled: bool) -> None:
        if schedule:
            provisioner.set_tick_schedule_enabled(schedule, enabled=enabled)

    def endpoint(status: str) -> None:
        webhook_endpoints.set_endpoint_status(tenant_id, endpoint_id, status)

    done: list[tuple[str, object]] = []

    def undo_all() -> None:
        for step, action in reversed(done):
            _undo(step, undo_event, connector_id, action)

    if hooks.is_landing_connector(current):
        # A landing connector has the ingest trigger as well: it, the tick and the
        # endpoint move together (``set_landing_intake`` undoes its own partial work).
        from routes.manage_toggle import set_landing_intake  # noqa: PLC0415

        def landing_intake(enabled: bool) -> None:
            _result, refusal = set_landing_intake(current, tenant_id=tenant_id, enabled=enabled)
            if refusal is not None:
                raise _LandingIntakeRefused(refusal)

        steps = [
            (
                "intake",
                lambda: landing_intake(not pausing),
                lambda: landing_intake(pausing),
            )
        ]
    elif pausing:
        steps = [
            ("tick", lambda: tick(False), lambda: tick(True)),
            ("endpoint", lambda: endpoint("paused"), lambda: endpoint("active")),
        ]
    else:
        steps = [
            ("endpoint", lambda: endpoint("active"), lambda: endpoint("paused")),
            ("tick", lambda: tick(True), lambda: tick(False)),
        ]
    for step, action, reverse in steps:
        try:
            action()
        except _LandingIntakeRefused as refused:
            # The helper already answered (409 pending mapping or 502) and undid itself.
            undo_all()
            return None, refused.response
        except Exception as exc:  # noqa: BLE001 — refused, so nothing claims it applied
            logger.error(
                "Webhook pause or resume step failed; the status is not recorded",
                extra={
                    "connector_id": connector_id,
                    "step": step,
                    "schedule": schedule,
                    "error": str(exc),
                },
            )
            undo_all()
            return None, trigger_failed
        done.append((step, reverse))
    try:
        result = repository.update_connector(
            tenant_id, connector_id, updates, user_id, webhook_guard=now
        )
    except WebhookTransitionRefused:
        undo_all()
        return None, _transition_refused()
    except Exception:
        undo_all()
        raise
    if not result:
        undo_all()
        raise NotFoundError(f"Connector {connector_id} not found")
    try:
        invoke_worker(current, "webhook_pause" if pausing else "webhook_resume", asynchronous=True)
    except Exception as exc:  # noqa: BLE001 — nothing was enqueued; put everything back
        logger.error(
            "Webhook pause or resume not dispatched; the status is put back",
            extra={"connector_id": connector_id, "error": str(exc)},
        )
        _undo(
            "record",
            undo_event,
            connector_id,
            lambda: repository.update_connector(
                tenant_id,
                connector_id,
                {"status": current.get("status") or ("active" if pausing else "inactive")},
                user_id,
            ),
        )
        undo_all()
        return None, trigger_failed
    return result, None


def _undo_settings(*, tenant_id: str, user_id: str, current: dict, before: dict, after: dict):
    """Put the worker back on ``before`` after the record refused ``after`` (best-effort)."""
    try:
        _apply_settings_to_worker(
            tenant_id=tenant_id, user_id=user_id, current=current, before=after, after=before
        )
    except Exception as undo:  # noqa: BLE001 — the refusal is what the caller reports
        logger.error(
            "Could not restore the connector's previous settings on its worker",
            extra={"connector_id": current.get("connector_id"), "error": str(undo)},
        )


@app.patch("/connectors/<connector_id>")
@tracer.capture_method
def update_connector_config(connector_id: str):
    """Update a connector's name, description, status or settings.

    ``config`` is a JSON merge patch over the stored settings, validated as a whole
    against the declaration of the version the connector runs; immutable settings
    cannot change. The change is applied to the worker first and recorded after.

    For a type that declares ``notify``: no settings or status change while the store
    webhook is being set up or turned off (``409 WEBHOOK_TRANSITION_IN_PROGRESS``,
    checked here and again by the record write); a switch of ``ingestMode`` to
    ``webhook`` requests the activation and one to ``poll`` the deactivation, in the
    same record write; and pausing or resuming a committed webhook also pauses or
    resumes its endpoint and store webhook.
    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id
    request = parse_request_body(app, UpdateConnectorRequest)
    metrics.add_metric(name="UpdateConnector", unit=MetricUnit.Count, value=1)

    if all(
        value is None
        for value in (
            request.name,
            request.description,
            request.status,
            request.config,
            request.versionRetention,
            request.importHistory,
            request.tiering,
        )
    ):
        raise BadRequestError("No fields to update")

    current = repository.get_connector(connector_id, tenant_id)
    if not current:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(current)) is not None:
        return blocked
    if (
        request.status is not None
        and (
            blocked := refuse_while_awaiting_setup(
                current, command="resume" if request.status == "active" else "pause"
            )
        )
        is not None
    ):
        return blocked

    now = webhook_flow.now_utc()
    # The store-webhook lifecycle applies to a ``notify`` type whose endpoint the create
    # run did not make (a landing type with a ``setup`` has its endpoint for good).
    notify = uses_store_webhook(declaration_for(current))
    if (
        notify
        and (request.config is not None or request.status is not None)
        and hooks.transition_in_progress(current, now)
    ):
        return _transition_refused()

    updates: dict = {
        key: value
        for key, value in (
            ("name", request.name),
            ("description", request.description),
            ("status", request.status),
        )
        if value is not None
    }
    # Platform-owned version policy and storage tiering, beside the declared settings.
    if request.versionRetention is not None or request.importHistory is not None:
        refused_policy = _version_policy_refused(
            declaration_for(current), request.versionRetention, request.importHistory, current
        )
        if refused_policy is not None:
            return refused_policy
        if request.versionRetention is not None:
            updates["version_retention"] = _snake_case_dict(
                request.versionRetention.model_dump(mode="json", exclude_none=True)
            )
        if request.importHistory is not None:
            updates["import_history"] = request.importHistory
    if request.tiering is not None:
        updates["tiering"] = _tiering_update(
            connector_id, current, request.tiering.model_dump(mode="json", exclude_none=True)
        )
    before = config_of(current)
    after = before
    pushed = False

    if request.config is not None:
        declaration = declaration_for(current)
        if not declaration.declared:
            return error_response(
                409,
                "UNDECLARED_VERSION",
                f"{current.get('deployed_version') or 'This connector'} predates declared "
                "settings; create a new connector to change them",
            )
        # The settings the customer types back after their deploy may be absent until they
        # do, while the connector waits for its setup and after it is active.
        judged = (
            _outputs_optional(declaration)
            if current.get("status") in (run_state.AWAITING_SETUP_STATUS, "active", "syncing")
            else declaration
        )
        try:
            after = judged.validate_config(merge_patch(before, request.config))
            check_deliverable(after)
        except ConfigInvalid as exc:
            return _invalid_config(exc)
        outputs = set(declaration.setup.outputs) if declaration.setup is not None else set()
        fixed = [
            name
            for name in declaration.changed_immutable(before, after)
            # An output setting is set once, after the customer's deploy; later it is fixed.
            if not (name in outputs and not before.get(name))
        ]
        if fixed:
            return error_response(
                400,
                "IMMUTABLE_SETTING",
                "These settings are fixed when a connector is created: " + ", ".join(fixed),
                details=[
                    {"field": name, "message": "fixed when the connector was created"}
                    for name in fixed
                ],
            )
        unfit = _unfit_integration(tenant_id, declaration, after, only_changed_from=before)
        if unfit is not None:
            return unfit
        refused = _failed_integration_check(tenant_id, declaration, before, after)
        if refused is not None:
            return refused
        refused_change = _create_rules(str(current.get("connector_type") or "")).refuse_change(
            tenant_id, before, after
        )
        if refused_change is not None:
            return refused_change
        if (
            _wants_webhook(declaration, after)
            and not _wants_webhook(declaration, before)
            and not webhook_flow.hooks_available()
        ):
            return _webhooks_unavailable()
        if after != before:
            try:
                _apply_settings_to_worker(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    current=current,
                    before=before,
                    after=after,
                )
            except ConfigInvalid as exc:
                # The worker's whole environment would exceed Lambda's cap; refused
                # before anything changed.
                return _invalid_config(exc)
            except Exception as exc:  # noqa: BLE001 — refused, so nothing claims it applied
                logger.error(
                    "Settings not applied to the worker; the change is not recorded",
                    extra={"connector_id": connector_id, "error": str(exc)},
                )
                return error_response(
                    502,
                    "WORKER_UPDATE_FAILED",
                    f"The settings could not be applied to the connector's worker: {exc}",
                )
            pushed = True
            updates["config"] = after
            if declaration.source_storage is not None:
                updates["source_storage"] = declaration.source_storage.resolve(after)
            if routes_need_refilter(_route_fields_changed(before, after)) and (
                current.get("event_bridge_rule_name") or current.get("event_bridge_subscriber_arns")
            ):
                # The route was re-filtered with the settings: record the pattern
                # version it now carries, so the deploy-time refilter skips it.
                updates[VERSION_FIELD] = ROUTE_PATTERN_VERSION
                updates[STALE_FIELD] = False

    if not updates:
        # Nothing changes: the settings patch was already in effect.
        return json_response(_to_detail(current), preserve_keys=CONNECTOR_PRESERVE_KEYS)

    switch_on = notify and ingest_mode(after) == WEBHOOK and ingest_mode(before) != WEBHOOK
    switch_off = notify and ingest_mode(before) == WEBHOOK and ingest_mode(after) != WEBHOOK
    landing = hooks.is_landing_connector(current)
    pause_webhook = (
        notify
        and updates.get("status") in ("active", "inactive")
        and webhook_state(current) in hooks.EFFECTIVE_STATES
        and bool(current.get(hooks.ENDPOINT_ID_FIELD))
        and not switch_off
    )
    if landing and not pause_webhook and updates.get("status") in ("active", "inactive"):
        # The ingest trigger, the tick and the endpoint (when it has one) move together,
        # before the record says so; a failed step puts the others back and nothing is
        # recorded. A landing connector in webhook mode takes ``_pause_or_resume_webhook``
        # below, which moves the same switches and then the store webhook.
        from routes.manage_toggle import set_landing_intake  # noqa: PLC0415

        _switched, refusal = set_landing_intake(
            current, tenant_id=tenant_id, enabled=updates["status"] == "active"
        )
        if refusal is not None:
            if pushed:
                _undo_settings(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    current=current,
                    before=before,
                    after=after,
                )
            return refusal
    if (
        not pause_webhook
        and not landing
        and updates.get("status") in ("active", "inactive")
        and current.get("tick_schedule_name")
    ):
        # A poll connector has no event source: pausing it pauses its tick. Changed
        # first, so a record that says "paused" never has a worker still ticking.
        try:
            provisioner.set_tick_schedule_enabled(
                current["tick_schedule_name"], enabled=updates["status"] == "active"
            )
        except Exception as exc:  # noqa: BLE001 — refused, so nothing claims it applied
            logger.error(
                "Tick schedule not toggled; the status is not recorded",
                extra={"connector_id": connector_id, "error": str(exc)},
            )
            return error_response(
                502,
                "CONNECTOR_TRIGGER_FAILED",
                "The connector's schedule could not be changed; retry",
            )

    # ConnectorUpdated is recorded with the change (the transactional outbox), carrying
    # the whole connector as written and a config_rev increment. Conditioned on the
    # config_rev read above, so a concurrent change is a 409 rather than a lost update.
    event_detail: dict = {
        "updated_fields": sorted(key for key in updates if key != "webhook"),
        "updatedFields": sorted(key for key in updates if key != "webhook"),
    }
    if "config" in updates:
        event_detail["changedSettings"] = sorted(
            key
            for key in set(before) | set(updates["config"])
            if before.get(key) != updates["config"].get(key)
        )
    record_updated, updated_events = recording(
        lifecycle_events.UPDATED, user_id, extra=event_detail
    )
    recorded = False
    try:
        if pause_webhook:
            result, refusal = _pause_or_resume_webhook(
                tenant_id=tenant_id, user_id=user_id, current=current, updates=updates, now=now
            )
            if refusal is not None:
                if pushed:
                    _undo_settings(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        current=current,
                        before=before,
                        after=after,
                    )
                return refusal
        elif switch_on and hooks.can_activate(current, now):
            # Request step 4 in the same conditional write as the settings.
            result = webhook_flow.request_activation(
                current, user_id=user_id, now=now, updates=updates
            )
        elif switch_off and hooks.needs_deactivation(current, now):
            result, _row = webhook_flow.request_deactivation(
                current,
                user_id=user_id,
                now=now,
                reason=hooks.REASON_MODE_SWITCH,
                updates=updates,
            )
        else:
            if switch_off and hooks.webhook_block(current):
                # A failed activation was already rolled back: only its record goes.
                updates["webhook"] = None
            result = repository.update_connector(
                tenant_id,
                connector_id,
                updates,
                user_id,
                record_events=record_updated,
                current=current,
                **({"webhook_guard": now} if notify else {}),
            )
            recorded = True
        if result and not recorded:
            # A webhook transition wrote the change through its own conditional write:
            # the event and the config_rev increment follow in one more write.
            result = (
                repository.update_connector(
                    tenant_id,
                    connector_id,
                    {},
                    user_id,
                    record_events=record_updated,
                    current=result,
                )
                or result
            )
    except WebhookTransitionRefused:
        if pushed:
            _undo_settings(
                tenant_id=tenant_id, user_id=user_id, current=current, before=before, after=after
            )
        return _transition_refused()
    except ConnectorChanged as exc:
        if pushed:
            _undo_settings(
                tenant_id=tenant_id, user_id=user_id, current=current, before=before, after=after
            )
        raise ConflictError(str(exc)) from exc
    if not result:
        raise NotFoundError(f"Connector {connector_id} not found")
    connector_outbox.publish(updated_events)

    if "version_retention" in updates or before.get("prefix") != after.get("prefix"):
        refresh_effective_version_retention(tenant_id, result, user_id)

    # If status changed, toggle ESM enable/disable — cross-account aware. A
    # webhook-mode connector has no ``event_source_mapping_uuid`` (its hooks mapping is
    # recorded apart), so this leaves the hooks mapping enabled.
    if "status" in updates and updates["status"] in ("active", "inactive"):
        try:
            from infra.connector_event_source import set_connector_event_source_enabled

            enabled = updates["status"] == "active"
            toggle_result = set_connector_event_source_enabled(result, enabled=enabled)
            logger.info(
                "ESM toggled",
                extra={
                    "esm_uuid": toggle_result.uuid,
                    "enabled": enabled,
                    "esm_status": toggle_result.status.value,
                },
            )
        except Exception as e:
            logger.warning("Failed to toggle ESM", extra={"error": str(e)})

        # Set status_message based on status transition
        status_message = "Connector paused by user" if updates["status"] == "inactive" else None
        result = (
            repository.update_connector(
                tenant_id, connector_id, {"status_message": status_message}, user_id
            )
            or result
        )

    logger.info(
        "Connector updated", extra={"connector_id": connector_id, "fields": list(updates.keys())}
    )

    return json_response(_to_detail(result), preserve_keys=CONNECTOR_PRESERVE_KEYS)


#: ``details[].reason`` of a delete refused because the worker's clean-up failed.
CLEANUP_FAILED = "CLEANUP_FAILED"


def _prepare_for_delete(item: dict):
    """Ask the worker of a ``cleanup`` type to prepare for deletion. ``None`` when the
    delete may go on; otherwise the answer to send: ``409 CLEANUP_IN_PROGRESS`` while the
    worker has more to do (send the delete again), or the worker's own failure."""
    try:
        if not (
            declaration_for(item).supports(delete_cleanup.CLEANUP_ACTION)
            and delete_cleanup.has_worker(item)
        ):
            return None
    except Exception as e:  # noqa: BLE001 — a catalog read must not block the delete
        logger.warning(
            "Connector declaration unresolved for the delete cleanup",
            extra={"connector_id": item.get("connector_id"), "error": str(e)},
        )
        return None
    try:
        progress = delete_cleanup.run(item)
    except WorkerCallFailed as failure:
        if failure.code == CONNECTOR_NOT_PROVISIONED:
            return None  # its worker is gone: nothing is left to prepare
        logger.warning(
            "Connector cleanup failed; the delete can be retried",
            extra={"connector_id": item.get("connector_id"), "code": failure.code},
        )
        return error_response(
            failure.status,
            failure.code,
            f"The connector could not be prepared for deletion ({failure.message}). "
            "Nothing was deleted; try again.",
            # A stable marker beside the worker's own code, so a client can tell this
            # refusal from any other and offer the forced delete.
            details=[{"reason": CLEANUP_FAILED}],
        )
    if progress.done:
        return None
    logger.info(
        "Connector cleanup continues",
        extra={"connector_id": item.get("connector_id"), "phase": progress.phase},
    )
    return error_response(
        409,
        "CLEANUP_IN_PROGRESS",
        "The connector is being cleaned up before it is deleted. This takes a few "
        "requests for a large connector: send the delete again to continue.",
    )


#: Tries a transient worker failure gets during a tenant erasure before it is given up.
ERASURE_CLEANUP_ATTEMPTS = 3
#: Wait before the next try (seconds), doubled each time.
ERASURE_CLEANUP_BACKOFF_SECONDS = 2.0


def _transient(failure: WorkerCallFailed) -> bool:
    """A failure another try may clear: throttling, a timeout, or a server-side error."""
    return failure.status == 429 or failure.status >= 500


def cleanup_for_erasure(
    item: dict,
    *,
    time_left: Callable[[], float],
    min_seconds: float,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Run a type's own ``cleanup`` before the tenant erasure tears the connector down.

    What ``DELETE /connectors/{id}`` does first (:func:`_prepare_for_delete`), for the
    erasure worker: a type that declares ``cleanup`` stops its work and removes what it
    holds outside the platform (a Box connector's webhooks in the customer's Box account),
    while the connector's credentials still exist. The worker answers in bounded calls
    that resume where the last stopped, so this repeats until it answers ``done``.

    Returns ``True`` when the cleanup is finished **or cannot be done**; ``False`` when
    less than ``min_seconds`` is left, so the erasure continues on a fresh message.

    A cleanup that fails never blocks the erasure. A transient failure (throttled, timed
    out, a 5xx) is tried :data:`ERASURE_CLEANUP_ATTEMPTS` times; any other failure
    (the credential was revoked, the remote side is already gone) is final at once. Either
    way a WARNING names the connector and the erasure goes on: a revoked credential
    cannot clean up, and the remote side is the customer's to tidy. A connector with no
    worker left (``CONNECTOR_NOT_PROVISIONED``) has nothing to clean up.
    """
    connector_id = item.get("connector_id")
    try:
        if not (
            declaration_for(item).supports(delete_cleanup.CLEANUP_ACTION)
            and delete_cleanup.has_worker(item)
        ):
            return True
    except Exception as e:  # noqa: BLE001 — a catalog read must not block the erasure
        logger.warning(
            "Connector declaration unresolved for the erasure cleanup; skipped",
            extra={"connector_id": connector_id, "error": str(e)},
        )
        return True
    attempt = 0
    while True:
        if time_left() < min_seconds:
            return False
        try:
            progress = delete_cleanup.run(item)
        except WorkerCallFailed as failure:
            if failure.code == CONNECTOR_NOT_PROVISIONED:
                return True  # its worker is gone: nothing is left to prepare
            attempt += 1
            if _transient(failure) and attempt < ERASURE_CLEANUP_ATTEMPTS:
                sleep(ERASURE_CLEANUP_BACKOFF_SECONDS * 2 ** (attempt - 1))
                continue
            logger.warning(
                "Connector cleanup failed during tenant erasure; erasing without it "
                "(remote state of this connector, such as webhooks, may remain)",
                extra={
                    "connector_id": connector_id,
                    "code": failure.code,
                    "status": failure.status,
                    "attempts": attempt,
                    "error": failure.message,
                },
            )
            return True
        attempt = 0
        if progress.done:
            return True
        logger.info(
            "Connector cleanup continues during tenant erasure",
            extra={"connector_id": connector_id, "phase": progress.phase},
        )


def _force_leftovers(item: dict) -> list[dict]:
    """What a forced delete of ``item`` may leave outside the platform (its declaration)."""
    try:
        declaration = declaration_for(item)
    except Exception as e:  # noqa: BLE001 — an unresolved catalog read must not block it
        logger.warning(
            "Connector declaration unresolved for a forced delete",
            extra={"connector_id": item.get("connector_id"), "error": str(e)},
        )
        return force_delete.may_remain(["cleanup"], copies=False)
    return force_delete.may_remain(
        declaration.capabilities, copies=declaration.landing_bucket is not None
    )


def _register_retained(
    *, tenant_id: str, connector_id: str, user_id: str, retained: list[tuple[str, str]]
) -> None:
    """Record for the sweeper what a forced delete could not delete (best-effort).

    Each resource should already be registered when it was made; a forced delete writes the
    row again (idempotent) so one a killed build never recorded is still swept.
    """
    registry = _connector_registry()
    if registry is None:
        return
    for resource_type, physical_id in retained:
        if not physical_id:
            continue
        try:
            registry.register(
                tenant_id=tenant_id,
                service="connectors",
                resource_type=resource_type,
                physical_id=physical_id,
                parent_entity_id=connector_id,
                created_by=user_id,
            )
        except Exception as e:  # noqa: BLE001 — bookkeeping never fails the delete
            logger.warning(
                "Retained resource not registered",
                extra={
                    "connector_id": connector_id,
                    "resource_type": resource_type,
                    "physical_id": physical_id,
                    "error": str(e),
                },
            )


#: What a forced delete spends removing rows itself, under API Gateway's 29 s.
FORCE_ROW_BUDGET_SECONDS = 8


def _purge_rows(tenant_id: str, connector_id: str, user_id: str) -> tuple[int, bool]:
    """Remove a forced delete's rows; ``(removed, pending)``. Rows left when the budget
    is spent go to the provisioning worker's ``purge-rows`` (best-effort)."""
    deadline = time.monotonic() + FORCE_ROW_BUDGET_SECONDS
    try:
        removed, done = repository.delete_partition_rows(
            tenant_id,
            connector_id,
            keep=force_delete.keeps_row,
            out_of_time=lambda: time.monotonic() > deadline,
        )
    except Exception as e:  # noqa: BLE001 — best-effort, like the rest of the teardown
        logger.warning(
            "Failed to remove the connector's rows on a forced delete",
            extra={"connector_id": connector_id, "error": str(e)},
        )
        removed, done = 0, False
    if done:
        return removed, False
    try:
        webhook_flow.dispatch_provisioning(
            {
                "action": "purge-rows",
                "tenantId": tenant_id,
                "connectorId": connector_id,
                "userId": user_id,
            }
        )
    except Exception as e:  # noqa: BLE001 — the rows stay; a later forced purge is possible
        logger.error(
            "Forced delete row purge not dispatched",
            extra={"connector_id": connector_id, "error": str(e)},
        )
    return removed, True


@dataclass(frozen=True)
class TeardownOutcome:
    """What a teardown left: ``not_deleted`` (failures, rows kept for the sweeper) and
    ``kept`` (resources of a keep-only type, such as the landing bucket: recorded and
    listed on purpose, never deleted by any path)."""

    not_deleted: list[tuple[str, str]]
    kept: list[tuple[str, str]]


def teardown_connector_runtime(
    tenant_id: str, connector_id: str, item: dict, *, keep_worker: bool = False
) -> list[tuple[str, str]]:
    """``teardown_connector`` answering only what could NOT be deleted.

    The tenant erasure and a killed run's cleanup read an answer as "left behind by
    failure"; a kept landing bucket is not that, and is answered by ``teardown_connector``.
    """
    return teardown_connector(tenant_id, connector_id, item, keep_worker=keep_worker).not_deleted


def teardown_connector(
    tenant_id: str, connector_id: str, item: dict, *, keep_worker: bool = False, user_id: str = ""
) -> TeardownOutcome:
    """Delete a connector's runtime resources and their registry records.

    The one teardown both ``DELETE /connectors/{id}`` and the tenant erasure worker run:
    the provisioner that can reach the connector's account and region deletes the tick
    schedule, event source mappings, worker function and log group, EventsV2 subscribers,
    rule, ingestion queue and DLQ, alarm, tier rules, upload CORS rule
    and role, then the registry records of what is gone are removed.

    ``keep_worker`` leaves the worker function, log group and role for a webhook-mode
    connector's asynchronous deactivation, which deletes them itself.

    A build that never finished (no worker function on the record) is also cleared from
    the registry rows written as each resource was made.

    Returns the ``(resource_type, physical_id)`` of what could not be deleted (their
    registry records are kept, so the uninstall sweeper still finds them). Raises when the
    provisioner cannot be reached or fails outright.
    """
    delete_provisioner = _provisioner_for(tenant_id, item, purpose="delete")

    # ``deprovision_connector`` is a provisioner method; its argument keys
    # still use camelCase (legacy provisioner interface). Map our
    # snake_case storage keys to the provisioner's expected names.
    retained = delete_provisioner.deprovision_connector(
        connector_id,
        {
            "eventBridgeRuleName": item.get("event_bridge_rule_name", ""),
            "eventBridgeSubscriberArns": item.get("event_bridge_subscriber_arns", ""),
            "sqsQueueUrl": item.get("sqs_queue_url", ""),
            "dlqTier1Url": item.get("dlq_tier1_url", ""),
            "dlqTier2Url": item.get("dlq_tier2_url", ""),
            "eventSourceMappingUUID": item.get("event_source_mapping_uuid", ""),
            "dlqEscalatorMappingUUID": item.get("dlq_escalator_mapping_uuid", ""),
            "bucketName": config_of(item).get("bucketName", ""),
            "lambdaFunctionName": item.get("lambda_function_name", ""),
            "tickScheduleName": item.get("tick_schedule_name", ""),
            **worker_function_resources(item),
            # A landing connector's ingest function, hooks queues, mapping, endpoint and
            # key; and its bucket, which is kept (answered below as kept, not as failed).
            **landing_teardown_resources(item),
        },
        **({"keep_worker": True} if keep_worker else {}),
    )
    from shared_utilities.runtime_registry import is_keep_only  # noqa: PLC0415

    # A keep-only resource (the landing bucket) is kept on purpose: it is not a failure to
    # delete, so it is listed apart and its registry row is written, not removed.
    kept = [r for r in (retained or ()) if is_keep_only(r[0])]
    not_deleted = [r for r in (retained or ()) if not is_keep_only(r[0])]
    if not item.get("lambda_function_name"):
        # The build never finished (killed, or failed and not retried): the record
        # names nothing, so what it made is read from the registry rows written as
        # each resource was made.
        not_deleted += list(
            clear_unfinished_build(
                delete_provisioner,
                tenant_id=tenant_id,
                connector_id=connector_id,
                bucket_name=config_of(item).get("bucketName", ""),
            )
        )
    keep = set(not_deleted)
    if keep_worker:
        # The asynchronous deactivation deletes (and deregisters) these itself.
        function_name = str(item.get("lambda_function_name") or "")
        keep |= {
            ("lambda", function_name),
            ("log_group", f"/aws/lambda/{function_name}"),
            ("iam_role", (item.get("connector_role_arn", "") or "").split("/")[-1]),
        }
    # Remove runtime-resource registry records (best-effort) — except for what
    # could not be deleted, whose rows stay so the uninstall sweeper still finds it.
    _deregister_connector_runtime_resources(
        tenant_id=tenant_id,
        connector_id=connector_id,
        resources=item,
        keep=keep,
    )
    if kept:
        # Recorded under the keep-only bucket type: listed by the registry, never deleted
        # by any sweep. Written on every delete, forced or not.
        _register_retained(
            tenant_id=tenant_id,
            connector_id=connector_id,
            user_id=user_id,
            retained=kept,
        )
    return TeardownOutcome(not_deleted=not_deleted, kept=kept)


@app.delete("/connectors/<connector_id>")
@tracer.capture_method
def delete_connector(connector_id: str):
    """Delete a connector (soft-delete)."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id
    metrics.add_metric(name="DeleteConnector", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, DeleteConnectorRequest)
    confirm = request.confirm
    mode = request.mode
    force = request.force
    # A forced delete skips the worker's clean-up: tenant administrators only, on top of
    # the route's ``connectors:delete`` (the authorizer's).
    if force and not ctx.has_permission(force_delete.FORCE_DELETE_PERMISSION):
        raise ForbiddenError(
            f"Deleting a connector anyway requires {force_delete.FORCE_DELETE_PERMISSION}"
        )

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    # A run in progress is not interrupted; a ``failed`` one is deleted like any other.
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked
    # Refused before the confirmation branch, so the UI never offers a deletion it
    # cannot perform. A managed-bucket connector is the ingest path for the intake
    # bucket the platform deploys; removing it would leave saved media landing in
    # S3 with nothing to register it, and the next install would recreate it with a
    # new id, orphaning every upload alias pointing at the old one.
    if item.get("ownership") == "managed":
        raise BadRequestError(
            "This connector watches a system Media Lake manages and cannot be deleted"
        )
    if item.get("status") == "syncing":
        raise BadRequestError("Cannot delete while syncing")
    # Which path a webhook-mode connector's delete takes: refused while its
    # store webhook is being set up or turned off, on the preview too.
    now = webhook_flow.now_utc()
    path = hooks.delete_path(item, now)
    if path == "refuse":
        return _transition_refused()

    if not confirm:
        return json_response(
            {
                "connectorId": connector_id,
                "name": item.get("name"),
                "objectCount": item.get("object_count", 0),
                "totalSize": item.get("total_size", 0),
                "status": item.get("status"),
                "requiresConfirmation": True,
                # Explicit per-disposition warning + the source-objects-untouched invariant.
                **disposition_summary(mode),
                **({"forced": True, "mayRemain": _force_leftovers(item)} if force else {}),
            }
        )

    # A type that declares ``cleanup`` stops its work and removes its own state first. A
    # worker that fails or has not finished leaves the connector as it was: send the delete
    # again. A forced delete skips it; the platform removes the rows itself below.
    if force:
        logger.warning(
            "Connector delete forced: the worker's clean-up is skipped",
            extra={"connector_id": connector_id, "forced_by": user_id, "mode": mode},
        )
    else:
        refused_cleanup = _prepare_for_delete(item)
        if refused_cleanup is not None:
            return refused_cleanup

    if path == "webhook":
        # The bounded part of the webhook delete: ``deactivating`` (a refused transaction
        # changes nothing), the endpoint revoke, the asynchronous deactivation with its
        # snapshot. The worker stays for that job, which deletes it last.
        try:
            webhook_flow.begin_delete(item, user_id=user_id, now=now)
        except WebhookTransitionRefused:
            return _transition_refused()
        item = repository.get_connector(connector_id, tenant_id) or item

    # One write: the connector marked deleted, its storage released for a new connector,
    # and ConnectorDeleted (with the delete mode the assets domain acts on) recorded.
    # The assets keep naming this connector; the mode decides what happens to them.
    if item.get("status") == "deleted":
        raise NotFoundError(f"Connector {connector_id} not found")
    # What the deleted connector could do, so a consumer acts only where it matters: the
    # assets domain ends the open media timelines of a `sources` connector's assets
    # (nothing will observe them again) without sweeping every other connector's assets.
    try:
        capabilities = sorted(declaration_for(item).capabilities)
    except Exception as e:  # noqa: BLE001 — a catalog read must not fail the delete
        logger.warning(
            "Connector capabilities unresolved for the delete event",
            extra={"connector_id": connector_id, "error": str(e)},
        )
        capabilities = []
    record_deleted, deleted_events = recording(
        lifecycle_events.DELETED, user_id, extra={"capabilities": capabilities}
    )
    try:
        repository.apply_change(
            tenant_id,
            connector_id,
            {
                "status": "deleted",
                "deleted_at": datetime.now(UTC).isoformat(),
                "deletion_mode": mode,
            },
            user_id,
            current=item,
            record_events=record_deleted,
            release_storage=True,
        )
    except ConnectorChanged as exc:
        raise ConflictError(str(exc)) from exc

    # Deprovision per-connector infrastructure
    not_deleted: list[tuple[str, str]] = []
    kept_resources: list[tuple[str, str]] = []
    try:
        outcome = teardown_connector(
            tenant_id, connector_id, item, keep_worker=path == "webhook", user_id=user_id
        )
        not_deleted, kept_resources = outcome.not_deleted, outcome.kept
        if force and not_deleted:
            _register_retained(
                tenant_id=tenant_id,
                connector_id=connector_id,
                user_id=user_id,
                retained=not_deleted,
            )
    except Exception as e:
        logger.warning(
            "Failed to deprovision connector infrastructure",
            extra={"connector_id": connector_id, "error": str(e)},
        )

    # Remove scheduled sync if present
    try:
        provisioner.remove_scheduled_sync(connector_id)
        _deregister_connector_schedule(tenant_id=tenant_id, connector_id=connector_id)
    except Exception as e:
        logger.warning("Failed to remove scheduled sync", extra={"error": str(e)})

    # The sources it watched and its worker's state of them go with it (after the
    # worker's tick is gone, so nothing writes them again). Their assets stay, as
    # the deletion mode decides for every connector asset.
    try:
        removed = repository.delete_source_rows(tenant_id, connector_id)
        if removed:
            logger.info(
                "Connector source rows removed",
                extra={"connector_id": connector_id, "rows": removed},
            )
    except Exception as e:  # noqa: BLE001 — best-effort, like the rest of the teardown
        logger.warning(
            "Failed to remove the connector's source rows",
            extra={"connector_id": connector_id, "error": str(e)},
        )

    # The worker's skipped clean-up would have removed its state rows: the platform
    # removes every row of the partition but the connector's record rows, within this
    # request's time, and hands what is left to the provisioning worker.
    rows_removed, rows_pending = 0, False
    if force:
        rows_removed, rows_pending = _purge_rows(tenant_id, connector_id, user_id)

    logger.info("Connector deleted", extra={"connector_id": connector_id, "mode": mode})

    # Published after deprovisioning, as before, so the assets domain acts on a
    # connector whose intake has stopped. Not sent here, the sweep sends it.
    connector_outbox.publish(deleted_events)

    body: dict[str, Any] = {"connectorId": connector_id, "status": "deleted", "mode": mode}
    if kept_resources:
        # Kept on purpose (the landing bucket holds the copies the assets point at):
        # listed so the person knows it still exists and is theirs to remove.
        body["kept"] = [
            {"resourceType": rt, "physicalId": pid} for rt, pid in sorted(set(kept_resources))
        ]
    if force:
        # What the teardown could not delete, now registered for the sweeper. (A webhook
        # connector's worker is deleted by its asynchronous deactivation, not listed here.)
        listed = set(not_deleted)
        body.update(
            {
                "forced": True,
                "forcedBy": user_id,
                "rowsRemoved": rows_removed,
                "rowsPending": rows_pending,
                "retained": [{"resourceType": rt, "physicalId": pid} for rt, pid in sorted(listed)],
                "mayRemain": _force_leftovers(item),
            }
        )
        logger.warning(
            "Connector force-deleted",
            extra={
                "connector_id": connector_id,
                "forced_by": user_id,
                "rows_removed": rows_removed,
                "retained": sorted(listed),
            },
        )
    return json_response(body)


@app.post("/connectors/<connector_id>/test")
@tracer.capture_method
def test_connectivity(connector_id: str):
    """Test connector connectivity and permissions."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="TestConnectivity", unit=MetricUnit.Count, value=1)

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked
    declaration = declaration_for(item)
    if declaration.setup is not None:
        # A type with a customer-side setup is tested by its worker's check, read-only:
        # only ``POST /connectors/{id}/setup/check`` can activate a connector.
        try:
            result = run_setup_check(item)
        except SetupCheckRefused as refused:
            return refused.response
        return json_response(
            {
                "passed": result.passed,
                "checks": [c.as_wire() for c in result.checks],
                "status": item.get("status"),
            }
        )
    # S3's test, reading S3's settings: for a connector on a customer's S3 bucket.
    storage = lifecycle_events.s3_storage_of(item)
    if storage is None or storage.get("ownership") == lifecycle_events.LANDING_OWNERSHIP:
        raise BadRequestError("This connector type has no connectivity test")

    config = config_of(item)
    bucket_name = config.get("bucketName", "")
    bucket_region = config.get("bucketRegion") or AWS_REGION
    prefix = config.get("prefix") or ""
    iam_role_arn = config.get("iamRoleArn")

    result = ConnectivityTestResult()
    errors_list: list[dict[str, str]] = []

    try:
        if iam_role_arn:
            sts = boto3.client("sts")
            try:
                sts.assume_role(
                    RoleArn=iam_role_arn, RoleSessionName="connectivity-test", DurationSeconds=900
                )
                result.canAssumeRole = True
            except ClientError as e:
                result.canAssumeRole = False
                errors_list.append(
                    {"step": "assumeRole", "error": str(e), "hint": hint_for("assumeRole")}
                )

        s3 = boto3.client("s3", region_name=bucket_region)
        try:
            s3.list_objects_v2(Bucket=bucket_name, Prefix=prefix, MaxKeys=1)
            result.canListBucket = True
        except ClientError as e:
            errors_list.append(
                {"step": "listBucket", "error": str(e), "hint": hint_for("listBucket")}
            )

        if result.canListBucket:
            try:
                resp = s3.list_objects_v2(Bucket=bucket_name, Prefix=prefix, MaxKeys=1)
                if resp.get("Contents"):
                    s3.head_object(Bucket=bucket_name, Key=resp["Contents"][0]["Key"])
                result.canReadObjects = True
            except ClientError as e:
                errors_list.append(
                    {"step": "readObject", "error": str(e), "hint": hint_for("readObject")}
                )

        try:
            notif = s3.get_bucket_notification_configuration(Bucket=bucket_name)
            # S3 reports EventBridge delivery as the presence of an (empty)
            # EventBridgeConfiguration and has no separate enabled flag, so
            # reading one reported every enabled bucket as not configured.
            result.eventBridgeConfigured = "EventBridgeConfiguration" in notif
        except ClientError as e:
            errors_list.append(
                {"step": "eventBridge", "error": str(e), "hint": hint_for("eventBridge")}
            )
    except Exception as e:
        errors_list.append({"step": "general", "error": str(e), "hint": hint_for("general")})

    result.errors = errors_list
    # Derived hard-gate verdict — the registration/activation path refuses to
    # activate a connector whose connectivity test does not pass.
    result.passed = connectivity_passed(
        can_assume_role=result.canAssumeRole,
        can_list_bucket=result.canListBucket,
        can_read_objects=result.canReadObjects,
        event_bridge_configured=result.eventBridgeConfigured,
    )
    return json_response(result)


@app.post("/connectors/<connector_id>/rotate-external-id")
@tracer.capture_method
def rotate_external_id(connector_id: str):
    """Rotate the External ID for cross-account IAM role assumption."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id
    metrics.add_metric(name="RotateExternalId", unit=MetricUnit.Count, value=1)

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked

    # Rotate without downtime: the previous External ID stays valid for a grace window
    # (default 24h) so an in-flight assume presenting the old id is not broken.
    record = rotation_record(
        tenant_id=tenant_id,
        current_external_id=item.get("external_id"),
        now=datetime.now(UTC),
    )
    repository.update_connector(tenant_id, connector_id, record, user_id)

    _publish_event(
        "ConnectorExternalIdRotated",
        tenant_id,
        user_id,
        {
            "connectorId": connector_id,
            "graceWindowHours": DEFAULT_GRACE_HOURS,
            "previousExternalIdExpiresAt": record["previous_external_id_expires_at"],
        },
    )

    return json_response(
        {
            "connectorId": connector_id,
            "newExternalId": record["external_id"],
            "previousExternalId": record["previous_external_id"],
            "previousExternalIdExpiresAt": record["previous_external_id_expires_at"],
            "rotatedAt": record["external_id_rotated_at"],
        }
    )


def _provisioner_for(tenant_id: str, item: dict, *, purpose: str) -> ConnectorProvisioner:
    """The provisioner that can reach ``item``'s bucket: this account's, the same account
    in another region, or the satellite's trust role for a cross-account bucket.

    Falls back to this account's provisioner when the satellite role cannot be assumed
    (teardown must still reach a satellite that is being decommissioned).
    """
    bucket_account_id = item.get("deployment_account_id", "")
    deployment_region = item.get("deployment_region") or config_of(item).get("bucketRegion", "")

    if bucket_account_id and bucket_account_id != os.environ.get("AWS_ACCOUNT_ID", ""):
        sat = satellite_directory.satellite_for_account(
            tenant_id, bucket_account_id, active_only=False
        )
        role_arn = (sat or {}).get("provisioningRoleArn") or ""
        ext_id = (sat or {}).get("externalId") or ""
        if role_arn and ext_id:
            try:
                return ConnectorProvisioner.for_satellite(
                    region=deployment_region or AWS_REGION,
                    account_id=bucket_account_id,
                    role_arn=role_arn,
                    external_id=ext_id,
                )
            except Exception as e:
                logger.warning(
                    f"Failed to create cross-account provisioner for {purpose}",
                    extra={"error": str(e)},
                )
    elif deployment_region and deployment_region != os.environ.get("AWS_REGION", "us-east-1"):
        return ConnectorProvisioner(region=deployment_region)
    return provisioner


def _tiering_update(connector_id: str, current: dict, patch: dict) -> dict:
    """The stored tiering block after ``patch``, with the lifecycle rules written or removed.

    Enabling writes Media Lake's tier rules into the bucket (merged with the customer's
    own) and registers them for teardown; disabling removes only ours. Both happen
    BEFORE the record changes, so a refusal (an unavailable connector, or S3 denying the
    lifecycle write) leaves the stored setting untouched.
    """
    from domain.tiering import (
        TieringSettingsError,
        availability,
        tiering_settings,
        validate_tiering,
    )

    merged = {**tiering_settings(current).as_dict()}
    merged.update({k: v for k, v in patch.items() if v is not None})
    try:
        block = validate_tiering(merged)
    except TieringSettingsError as exc:
        raise BadRequestError(str(exc)) from exc
    was_enabled = bool((current.get("tiering") or {}).get("enabled"))
    bucket = config_of(current).get("bucketName") or ""
    if block["enabled"] and not was_enabled:
        available, reason = availability(current)
        if not available:
            raise MediaLakeError(
                f"tiering cannot be enabled on this connector: {reason}",
                error_code="TIERING_UNAVAILABLE",
                status_code=422,
                details={"connectorId": connector_id, "reason": reason},
            )
        active = _provisioner_for(current.get("tenant_id") or "", current, purpose="tiering")
        try:
            rule_ids = active.provision_tier_lifecycle_rules(
                connector_id, bucket, config_of(current).get("prefix")
            )
        except Exception as exc:
            code = (
                str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
                or type(exc).__name__
            )
            raise MediaLakeError(
                "Media Lake could not write lifecycle rules to the bucket "
                f"({code}); the provisioning role needs s3:GetLifecycleConfiguration and "
                "s3:PutLifecycleConfiguration on it",
                error_code="TIERING_UNAVAILABLE",
                status_code=422,
                details={"connectorId": connector_id, "error": code},
            ) from exc
        _register_tier_rules(connector_id, current.get("tenant_id") or "", bucket, rule_ids)
    elif was_enabled and not block["enabled"]:
        active = _provisioner_for(current.get("tenant_id") or "", current, purpose="tiering")
        active.remove_tier_lifecycle_rules(connector_id, bucket)
        _deregister_tier_rules(connector_id, current.get("tenant_id") or "", bucket)
    return block


def _register_tier_rules(connector_id: str, tenant_id: str, bucket: str, rule_ids: list) -> None:
    """Record the rules for the deprovision sweeper (AGENTS.md: runtime resources)."""
    registry = _runtime_registry()
    if registry is None:
        return
    from shared_utilities.runtime_registry import ResourceType

    for rule_id in rule_ids:
        try:
            registry.register(
                tenant_id=tenant_id,
                service="connectors",
                resource_type=ResourceType.S3_LIFECYCLE_RULE,
                physical_id=rule_id,
                parent_entity_id=connector_id,
                extra={"bucket_name": bucket},
            )
        except Exception as exc:  # noqa: BLE001 — bookkeeping never fails the request
            logger.warning("tier rule registration failed", extra={"error": str(exc)})


def _deregister_tier_rules(connector_id: str, tenant_id: str, bucket: str) -> None:
    registry = _runtime_registry()
    if registry is None:
        return
    from domain.tiering import COLDER_CLASSES, rule_id
    from shared_utilities.runtime_registry import ResourceType

    names = provisioner._names  # noqa: SLF001 — the one naming authority
    for cls in COLDER_CLASSES:
        try:
            registry.deregister(
                tenant_id=tenant_id,
                service="connectors",
                resource_type=ResourceType.S3_LIFECYCLE_RULE,
                physical_id=rule_id(names.resource_prefix, names.environment, cls),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("tier rule deregistration failed", extra={"error": str(exc)})


def _runtime_registry():
    from provisioning_flow import _connector_registry  # noqa: PLC0415

    return _connector_registry()


def refresh_effective_version_retention(tenant_id: str, item: dict, user_id: str) -> dict | None:
    """Re-evaluate and store the connector's retention in force.

    Reads the bucket's versioning and lifecycle only when ``match_s3`` applies. Never
    raises: a failure is logged and the previous policy stays.
    """
    try:
        from explorer_gateway import S3ExplorerGateway  # noqa: PLC0415

        policy = effective_policy(item, s3_client=_RetentionS3(S3ExplorerGateway(), item))
        if policy_changed(item.get(EFFECTIVE_FIELD), policy):
            previous = item.get(EFFECTIVE_FIELD)
            repository.update_connector(
                tenant_id, item["connector_id"], {EFFECTIVE_FIELD: policy}, user_id
            )
            _publish_event(
                RETENTION_CHANGED,
                tenant_id,
                user_id,
                retention_changed_detail(item, previous, policy, trigger="connector_change"),
            )
            # The worker sends the retention with every registration; a worker that
            # does not exist yet gets it at provisioning (False here).
            push_worker_config(
                item, None, set_variables={"VERSION_RETENTION": json.dumps(policy, default=str)}
            )
            logger.info(
                "Effective version retention changed",
                extra={"connector_id": item["connector_id"], "policy": policy},
            )
        item[EFFECTIVE_FIELD] = policy
        return policy
    except Exception as e:  # noqa: BLE001 — retention never blocks a connector change
        logger.warning(
            "Could not evaluate version retention",
            extra={"connector_id": item.get("connector_id"), "error": str(e)},
        )
        return None


class _RetentionS3:
    """Builds the connector's S3 client only if ``match_s3`` asks the bucket anything."""

    def __init__(self, gateway, connector: dict) -> None:
        self._gateway = gateway
        self._connector = connector
        self._client = None

    def __getattr__(self, name: str):
        if self._client is None:
            self._client = self._gateway.client_for(self._connector)
        return getattr(self._client, name)
