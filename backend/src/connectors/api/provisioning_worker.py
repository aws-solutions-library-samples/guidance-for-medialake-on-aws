"""Asynchronous connector provisioning — the same flow ``POST /connectors`` runs.

Invoked with ``{"tenantId": ..., "connectorId": ...}`` for a connector record that
already exists and is awaiting infrastructure, or with
``{"action": "seed_managed_intake", "tenantId", "bucketName", "bucketRegion",
"seedRevision"}`` to seed the managed intake connector first (``managed_intake``). The
managed-intake seeder needs this: it cannot call the API, and a create may exceed API
Gateway's 29-second cap and leave it half-provisioned with no way to find out.

**This module lives in the API bundle deliberately.** Provisioning needs the
``repository``, ``provisioner`` and version-catalog wiring that ``handler.py``
builds, and sharing the bundle means the worker cannot drift onto different code
than the route — it is the same file, not a copy of it. What differs is the
timeout: the API function is capped at 35s, which is the whole reason this path
exists, so the worker runs on the 5-minute background profile.

"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain import provisioning as run_state
from domain.settings_migration import (
    LEGACY_ATTRIBUTES,
    OWNERSHIP_VALUES,
    SettingsNotDerivable,
    ownership_from_record,
    settings_from_record,
)
from domain.worker_settings import config_of

from handler import _publish_event, extract_version_info, repository
from provisioning_flow import (
    ConnectorErased,
    ProvisioningError,
    ProvisioningRun,
    SettingsRefused,
    apply_full_sync_schedule,
    as_deploying,
    deploy_connector_version,
    new_run_id,
    provision_connector_infrastructure,
    refresh_connector_role_policy,
    refresh_worker_runtime,
    request_webhook_activation,
    settings_for_version,
    worker_provisioner,
)

logger = Logger()
tracer = Tracer()


def upgrade(event: dict[str, Any]) -> dict[str, Any]:
    """``{"action": "upgrade", tenantId, connectorId, targetVersion, userId}``.

    What ``POST /connectors/{id}/upgrade`` does, for a caller that is not a user:
    the service-identity migration moves every Worker onto a version that sends the
    signed identity proof. Same order as the route — role policy first, so a refusal
    leaves the connector as it was — then the code swap, then the record. Returns a
    result rather than raising for the expected outcomes (not found, already there,
    not provisioned); a failed swap raises, so the caller sees it.
    """
    tenant_id = event.get("tenantId") or ""
    connector_id = event.get("connectorId") or ""
    target_version = event.get("targetVersion") or ""
    user_id = event.get("userId") or "system"
    connector = repository.get_connector(connector_id, tenant_id) if tenant_id else None
    if not connector:
        return {"status": "skipped", "reason": "NOT_FOUND", "connectorId": connector_id}
    deployed_version = connector.get("deployed_version") or ""
    if not connector.get("lambda_function_name") or not deployed_version:
        return {"status": "skipped", "reason": "NOT_PROVISIONED", "connectorId": connector_id}
    connector_type, _, _ = extract_version_info(deployed_version)
    version_entry = repository.get_version_from_catalog(connector_type, target_version)
    if not version_entry:
        return {"status": "failed", "reason": "VERSION_NOT_IN_CATALOG", "connectorId": connector_id}
    new_version = f"{connector_type}#{target_version}"
    if new_version == deployed_version:
        return {"status": "skipped", "reason": "ALREADY_AT_VERSION", "connectorId": connector_id}
    try:
        config = settings_for_version(connector, version_entry)
    except SettingsRefused as refused:
        return {
            "status": "failed",
            "reason": refused.code,
            "message": str(refused),
            "connectorId": connector_id,
        }
    # The role the target version needs, not the one the running version has.
    refresh_connector_role_policy(as_deploying(connector, new_version, config))
    function_fields = deploy_connector_version(connector, version_entry, new_version, config)
    changed = {"config": config} if config != config_of(connector) else {}
    # The declared worker functions the deploy built, kept or removed.
    changed.update(function_fields or {})
    if changed:
        repository.update_connector(tenant_id, connector_id, changed, user_id)
    repository.update_connector_version(
        connector_id, new_version, user_id, deployed_version, tenant_id
    )
    repository.increment_deployment_count(connector_type, target_version)
    _publish_event(
        "ConnectorVersionUpgraded",
        tenant_id,
        user_id,
        {
            "connectorId": connector_id,
            "previousVersion": deployed_version,
            "newVersion": new_version,
        },
    )
    logger.info(
        "Connector upgraded",
        extra={"connector_id": connector_id, "from": deployed_version, "to": new_version},
    )
    return {"status": "upgraded", "connectorId": connector_id, "from": deployed_version}


def _below(deployed_version: str, target_version: str) -> bool:
    """Whether ``type#x.y.z`` is an older version than ``x.y.z`` (never moves one back)."""

    def parts(version: str) -> tuple[int, ...] | None:
        try:
            return tuple(int(p) for p in version.split("#", 1)[-1].split("."))
        except ValueError:
            return None

    current, target = parts(deployed_version), parts(target_version)
    return current is not None and target is not None and current < target


def _worker_max_concurrency(connector: dict) -> int | None:
    """The cap the Worker's event-source mapping actually has, or ``None`` for none."""
    mapping_uuid = connector.get("event_source_mapping_uuid")
    if not mapping_uuid:
        return None
    try:
        mapping = worker_provisioner(connector).lambda_client.get_event_source_mapping(
            UUID=mapping_uuid
        )
    except Exception as exc:  # noqa: BLE001 — the setting is then left unset
        logger.warning(
            "Event-source mapping unreadable; maxConcurrency left unset",
            extra={"connector_id": connector.get("connector_id"), "error": str(exc)},
        )
        return None
    cap = (mapping.get("ScalingConfig") or {}).get("MaximumConcurrency")
    return int(cap) if cap else None


def migrate_settings(event: dict[str, Any]) -> dict[str, Any]:
    """``{"action": "migrate-settings", tenantId, connectorId, targetVersion, userId}``.

    Moves one S3 connector record written before declared settings onto them, then
    its Worker onto ``targetVersion`` (the first S3 version that declares them):

    1. a record without ``config`` gets the settings its attributes describe
       (:func:`domain.settings_migration.settings_from_record`), validated against the
       target version's declaration, and its ``ownership``; the attributes that
       carried them are removed. A record that has ``config`` (the managed-intake
       seeder writes it) keeps it and only loses those attributes;
    2. a provisioned Worker below the target is upgraded exactly as ``upgrade`` does;
    3. a full-sync schedule is re-created from the settings — schedules created
       before carried no tenant or bucket, so every run failed.

    Expected outcomes are returned (``migrated``, ``skipped``, ``failed`` with a
    ``reason``); nothing is written when the settings cannot be derived or validated.
    """
    tenant_id = event.get("tenantId") or ""
    connector_id = event.get("connectorId") or ""
    target_version = event.get("targetVersion") or ""
    user_id = event.get("userId") or "system"
    result: dict[str, Any] = {"connectorId": connector_id}
    connector = repository.get_connector(connector_id, tenant_id) if tenant_id else None
    if not connector or connector.get("status") == "deleted":
        return {**result, "status": "skipped", "reason": "NOT_FOUND"}
    if connector.get("connector_type", "s3") != "s3":
        return {**result, "status": "skipped", "reason": "NOT_S3"}
    version_entry = repository.get_version_from_catalog("s3", target_version)
    if not version_entry:
        return {**result, "status": "failed", "reason": "VERSION_NOT_IN_CATALOG"}
    legacy_present = [name for name in LEGACY_ATTRIBUTES if name in connector]
    has_config = isinstance(connector.get("config"), dict)
    if connector.get("ownership") not in OWNERSHIP_VALUES:
        # First, and on its own: the delete guard reads ``ownership``, so a managed
        # connector must not become deletable because its settings fail to migrate.
        owned = repository.update_connector(
            tenant_id,
            connector_id,
            {"ownership": ownership_from_record(connector)},
            user_id,
            expected_updated_at=connector.get("updated_at"),
        )
        if owned is None:
            return {**result, "status": "failed", "reason": "CHANGED_CONCURRENTLY"}
        connector = owned
    if legacy_present or not has_config:
        config = config_of(connector)
        if not has_config:
            try:
                config = settings_from_record(
                    connector,
                    primary_account_id=os.environ.get("AWS_ACCOUNT_ID", ""),
                    max_concurrency=_worker_max_concurrency(connector),
                )
            except SettingsNotDerivable as exc:
                return {
                    **result,
                    "status": "failed",
                    "reason": "NOT_DERIVABLE",
                    "message": str(exc),
                }
            try:
                config = settings_for_version({**connector, "config": config}, version_entry)
            except SettingsRefused as refused:
                return {
                    **result,
                    "status": "failed",
                    "reason": refused.code,
                    "message": str(refused),
                    "details": refused.details,
                }
        updates: dict[str, Any] = {name: None for name in legacy_present}
        updates["config"] = config
        updates["ownership"] = ownership_from_record(connector)
        updated = repository.update_connector(
            tenant_id,
            connector_id,
            updates,
            user_id,
            expected_updated_at=connector.get("updated_at"),
        )
        if updated is None:
            # Edited between the read and this write; the next run decides again.
            return {**result, "status": "failed", "reason": "CHANGED_CONCURRENTLY"}
        connector = updated
        result["settingsMigrated"] = not has_config
        result["attributesRemoved"] = legacy_present

    deployed_version = connector.get("deployed_version") or ""
    if connector.get("lambda_function_name") and _below(deployed_version, target_version):
        upgraded = upgrade(
            {
                "tenantId": tenant_id,
                "connectorId": connector_id,
                "targetVersion": target_version,
                "userId": user_id,
            }
        )
        result["upgrade"] = upgraded
        if upgraded.get("status") == "failed":
            return {**result, "status": "failed", "reason": upgraded.get("reason")}

    schedule = config_of(connector).get("fullSyncSchedule")
    if schedule and connector.get("lambda_function_name") and not has_config:
        try:
            apply_full_sync_schedule(
                tenant_id=tenant_id,
                connector_id=connector_id,
                bucket_name=config_of(connector).get("bucketName", ""),
                schedule=schedule,
                user_id=user_id,
            )
            result["scheduleRecreated"] = True
        except Exception as exc:  # noqa: BLE001 — reported; the connector still ingests
            logger.warning(
                "Full sync schedule not re-created",
                extra={"connector_id": connector_id, "error": str(exc)},
            )
            result["scheduleError"] = str(exc)[:400]
    return {**result, "status": "migrated"}


#: ``purge-rows`` stops this long before its Lambda's timeout and sends itself again.
_PURGE_MARGIN_MS = 60_000


def purge_rows(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """``{"action": "purge-rows", tenantId, connectorId, userId}``: a forced delete's rows.

    The rest of the sweep the route started (``domain.force_delete``) when its request ran
    out of time. Only for a deleted connector: a stray event never removes a live one's
    rows. Sends itself again when its own time runs out.
    """
    from domain import force_delete  # noqa: PLC0415 — this action only

    from webhook_flow import dispatch_provisioning  # noqa: PLC0415 — this action only

    tenant_id = str(event.get("tenantId") or "")
    connector_id = str(event.get("connectorId") or "")
    if not tenant_id or not connector_id:
        return {"status": "rejected", "reason": "MISSING_IDENTIFIERS"}
    if not repository.is_deleted(tenant_id, connector_id):
        logger.error(
            "Row purge refused: the connector is not deleted",
            extra={"connector_id": connector_id},
        )
        return {"connectorId": connector_id, "status": "rejected", "reason": "NOT_DELETED"}
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    removed, done = repository.delete_partition_rows(
        tenant_id,
        connector_id,
        keep=force_delete.keeps_row,
        out_of_time=(lambda: remaining() < _PURGE_MARGIN_MS) if remaining else (lambda: False),
    )
    if not done:
        dispatch_provisioning(dict(event))
    logger.info(
        "Forced delete rows purged",
        extra={
            "connector_id": connector_id,
            "removed": removed,
            "done": done,
            "forced_by": event.get("userId"),
        },
    )
    return {
        "connectorId": connector_id,
        "status": "purged" if done else "continued",
        "removed": removed,
    }


@tracer.capture_lambda_handler
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Provision one connector's infrastructure (or, with ``action=upgrade``, upgrade
    it; with ``action=migrate-settings``, move it onto declared settings; with
    ``action=webhook-activate`` / ``webhook-deactivate``, set up or take down its store
    webhook: :mod:`webhook_flow`).

    Returns a result dict rather than an HTTP response — nothing reads it but the
    logs and the invocation record. The durable signal is on the connector itself:
    ``status`` and ``status_message``, which is all a caller that fired this
    asynchronously can ever consult.
    """
    if event.get("action") == "upgrade":
        return upgrade(event)
    if event.get("action") == "migrate-settings":
        return migrate_settings(event)
    if event.get("action") == "webhook-activate":
        from webhook_flow import run_activate  # noqa: PLC0415 — webhook mode only

        return run_activate(event, context)
    if event.get("action") == "webhook-deactivate":
        from webhook_flow import run_deactivate  # noqa: PLC0415 — webhook mode only

        return run_deactivate(event, context)
    if event.get("action") == "purge-rows":
        return purge_rows(event, context)

    tenant_id = event.get("tenantId") or event.get("tenant_id") or ""
    connector_id = event.get("connectorId") or event.get("connector_id") or ""
    user_id = event.get("userId") or event.get("user_id") or "system"

    if event.get("action") == "seed_managed_intake":
        # The connectors stack's seed custom resource: create or refresh the managed
        # intake connector (record, storage registration and event in one write),
        # then provision it below like any other.
        from managed_intake import seed_managed_connector

        seeded = seed_managed_connector(
            tenant_id=tenant_id,
            bucket_name=str(event.get("bucketName") or ""),
            bucket_region=str(event.get("bucketRegion") or ""),
            revision=str(event.get("seedRevision") or "1"),
        )
        if seeded is None:
            return {"status": "skipped", "reason": "OPERATOR_OWNED", "connectorId": connector_id}
        connector_id = seeded["connector_id"]

    if not tenant_id or not connector_id:
        # A malformed payload cannot be fixed by retrying, and raising would burn
        # two retries and land it on the DLQ as if provisioning had failed.
        logger.error(
            "Provisioning invoked without tenantId and connectorId",
            extra={"event_keys": sorted(event.keys())},
        )
        return {"status": "rejected", "reason": "MISSING_IDENTIFIERS"}

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        # The connector was deleted between the fire and this invocation. Nothing to
        # provision and nothing to record it against — succeed quietly rather than
        # retrying against a record that will never appear.
        logger.warning(
            "Connector not found; nothing to provision",
            extra={"connector_id": connector_id, "tenant_id": tenant_id},
        )
        return {"status": "skipped", "reason": "NOT_FOUND", "connectorId": connector_id}

    if item.get("lambda_function_name"):
        # Asynchronous invocation is at-least-once. The flow no-ops in this case too;
        # returning here keeps the second delivery out of the logs as a failure.
        #
        # What an already-provisioned connector DOES get is its role's current policy.
        # The role is written once at creation, so a grant added since never reached
        # it; re-firing this worker (the managed-intake seeder does on every seed
        # revision) is how an existing Worker picks such a grant up.
        refreshed = refresh_connector_role_policy(item)
        # Likewise its EventsV2 bus variable and its layers: a Worker provisioned before
        # EventsV2 would keep publishing to the classic bus only, and one created before
        # a platform deploy keeps that deploy's older layers (the connector version is
        # unchanged, so an upgrade is refused and cannot move them).
        bus_refreshed, layers_refreshed = refresh_worker_runtime(item)
        logger.info(
            "Connector already provisioned",
            extra={
                "connector_id": connector_id,
                "role_policy_refreshed": refreshed,
                "bus_environment_refreshed": bus_refreshed,
                "layers_refreshed": layers_refreshed,
            },
        )
        return {
            "status": "already_provisioned",
            "connectorId": connector_id,
            "rolePolicyRefreshed": refreshed,
            "busEnvironmentRefreshed": bus_refreshed,
            "layersRefreshed": layers_refreshed,
        }

    # At-least-once delivery, and Lambda retries a crashed run: only the delivery the
    # record's run id names may run, and only once.
    run_id = str(event.get("runId") or "")
    now = datetime.now(UTC)
    if not repository.claim_provisioning(
        tenant_id,
        connector_id,
        run_id=run_id,
        now_iso=now.isoformat(),
        fresh_block=run_state.initial_block(0, now, run_id=new_run_id()),
    ):
        logger.info(
            "Provisioning run not claimable (already running, ended or replaced)",
            extra={"connector_id": connector_id, "run_id": run_id},
        )
        return {"status": "skipped", "reason": "NOT_CLAIMED", "connectorId": connector_id}
    # The record as claimed: it carries the run's id, start and claim.
    item = repository.get_connector(connector_id, tenant_id) or item

    try:
        infra = provision_connector_infrastructure(
            tenant_id=tenant_id,
            connector_id=connector_id,
            user_id=user_id,
            item=item,
        )
    except ConnectorErased:
        # The tenant was erased while the run was going: the flow deleted what it built.
        logger.warning(
            "Connector erased during provisioning; the run stopped and cleaned up",
            extra={"connector_id": connector_id, "tenant_id": tenant_id},
        )
        return {"status": "skipped", "reason": "CONNECTOR_ERASED", "connectorId": connector_id}
    except ProvisioningError as e:
        # The flow marked the run ``failed`` (status ``error``, the error on the block)
        # and rolled its resources back. The message stays on ``status_message`` as well.
        repository.update_connector(
            tenant_id,
            connector_id,
            {"status": "error", "status_message": str(e)},
            user_id,
        )
        if e.retryable and not run_id:
            # A caller without a run id (the managed-intake seeder) has no retry route:
            # raise so Lambda retries and, if it keeps failing, the invocation lands on
            # the DLQ. The claim lets a ``failed`` run start again.
            logger.exception(
                "Connector provisioning failed",
                extra={"connector_id": connector_id},
            )
            raise
        # A run the API started is retried by the user (``POST /connectors/{id}/provision``),
        # so Lambda does not: a retry would be refused by the claim anyway.
        logger.error(
            "Provisioning failed",
            extra={"connector_id": connector_id, "code": e.code, "error": str(e)},
        )
        return {"status": "failed", "reason": e.code, "connectorId": connector_id}
    except Exception as exc:  # noqa: BLE001 — the record must not stay ``provisioning``
        logger.exception("Provisioning crashed", extra={"connector_id": connector_id})
        ProvisioningRun(
            tenant_id=tenant_id, connector_id=connector_id, user_id=user_id, item=item, plan_keys=[]
        ).failed(ProvisioningError.code, "Connector infrastructure could not be set up.")
        if not run_id:
            raise
        return {"status": "failed", "reason": type(exc).__name__, "connectorId": connector_id}

    request_webhook_activation(item, user_id)

    # ConnectorCreated was recorded with the connector itself (transactional outbox).

    logger.info(
        "Connector provisioned asynchronously",
        extra={
            "connector_id": connector_id,
            "status": item.get("status"),
            "lambda_function_name": infra.get("lambda_function_name", ""),
        },
    )
    return {
        "status": item.get("status", "unknown"),
        "connectorId": connector_id,
        "lambdaFunctionName": infra.get("lambda_function_name", ""),
    }
