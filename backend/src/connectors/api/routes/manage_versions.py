"""Version management routes: publish (catalog), status, upgrade, rollback."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from botocore.exceptions import ClientError, WaiterError
from domain.worker_settings import config_of
from shared_utilities import error_response, get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import NotFoundError

from handler import (
    _publish_event,
    app,
    extract_version_info,
    logger,
    metrics,
    repository,
    tracer,
)
from models import (
    AvailableVersion,
    CurrentVersion,
    PreviousVersionEntry,
    PublishedVersionResponse,
    PublishVersionRequest,
    RollbackResponse,
    UpgradeRequest,
    UpgradeResponse,
    VersionCatalogEntry,
    VersionStatusResponse,
)
from provisioning_flow import (
    SettingsRefused,
    as_deploying,
    deploy_connector_version,
    refresh_connector_role_policy,
    settings_for_version,
)
from provisioning_guard import refuse_while_provisioning
from repository import VersionAlreadyPublished


def _require_deployable_version(
    version_entry: VersionCatalogEntry,
    *,
    operation: str,
) -> None:
    """Reject catalog versions withdrawn after a runtime incompatibility."""
    if version_entry.status != "available":
        raise BadRequestError(
            f"Version {version_entry.connector_type}#{version_entry.version} "
            f"is deprecated and cannot be used for {operation}"
        )


@app.post("/connectors/versions")
@tracer.capture_method
def publish_version():
    """Publish a Worker version to the immutable Version Catalog (Platform Admin).

    Platform-admin authorization is enforced at the route-permission layer (consistent
    with the sibling upgrade/rollback routes).
    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id
    metrics.add_metric(name="PublishVersion", unit=MetricUnit.Count, value=1)

    req = parse_request_body(app, PublishVersionRequest)
    if not re.match(r"^\d+\.\d+\.\d+$", req.version):
        raise BadRequestError("version must be semantic X.Y.Z (no type prefix)")

    connector_type = req.connectorType
    now = datetime.now(UTC).isoformat()
    s3_key = req.s3Key or f"connectors/{connector_type}/{req.version}/handler.zip"
    s3_location = req.s3Location or f"s3://{req.s3Bucket}/{s3_key}"

    entry = VersionCatalogEntry(
        connector_type=connector_type,
        version=req.version,
        release_date=f"{req.releasedAt}T00:00:00Z",
        change_kind=req.changeKind,
        build_date=now,
        status="available",
        s3_location=s3_location,
        s3_bucket=req.s3Bucket,
        s3_key=s3_key,
        s3_hash=req.s3Hash,
        template=req.template,
        breaking=req.breaking,
        deployment_count=0,
        release_notes=req.releaseNotes,
    )
    try:
        repository.publish_version(entry)
    except VersionAlreadyPublished:
        return error_response(
            409,
            "VERSION_ALREADY_PUBLISHED",
            f"{connector_type}#{req.version} is already published",
        )

    _publish_event(
        "ConnectorVersionPublished",
        tenant_id,
        user_id,
        {"connectorType": connector_type, "version": req.version, "breaking": req.breaking},
    )
    logger.info(
        "Published connector version",
        extra={"connector_type": connector_type, "version": req.version},
    )
    return json_response(
        PublishedVersionResponse(
            connectorType=connector_type,
            version=req.version,
            versionId=f"{connector_type}#{req.version}",
            breaking=req.breaking,
            releaseDate=entry.release_date,
            status="available",
        ),
        status_code=201,
    )


@app.get("/connectors/<connector_id>/version-status")
@tracer.capture_method
def get_version_status(connector_id: str):
    """Get version status for a connector."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetVersionStatus", unit=MetricUnit.Count, value=1)

    connector = repository.get_connector(connector_id, tenant_id)
    if not connector:
        raise NotFoundError(f"Connector {connector_id} not found")

    deployed_version = connector.get("deployed_version")
    if not deployed_version:
        raise BadRequestError("Connector has no deployed version")

    try:
        connector_type, current_version, current_major = extract_version_info(deployed_version)
    except ValueError as e:
        return error_response(500, "INVALID_VERSION_FORMAT", str(e))

    latest = repository.get_latest_version(connector_type)
    if not latest:
        raise NotFoundError(f"No versions for type {connector_type}")

    available_major = int(latest.version.split(".")[0].lstrip("v"))
    # Retained rollback history (most-recent first) so the UI shows real version history
    # instead of a placeholder; the UI must show only real data.
    previous = repository.get_previous_versions(connector_id, tenant_id)
    return json_response(
        VersionStatusResponse(
            current=CurrentVersion(
                version=deployed_version,
                deployedAt=connector.get("version_deployed_at", ""),
                major=current_major,
            ),
            available=AvailableVersion(
                version=f"{connector_type}#{latest.version}",
                releaseDate=latest.release_date,
                major=available_major,
                breaking=latest.breaking,
            ),
            canUpgrade=latest.version != current_version,
            breakingChange=available_major > current_major,
            previousVersions=[
                PreviousVersionEntry(
                    version=pv.version, deployedAt=pv.deployed_at, deployedBy=pv.deployed_by
                )
                for pv in previous
            ],
        )
    )


@app.post("/connectors/<connector_id>/upgrade")
@tracer.capture_method
def upgrade_connector(connector_id: str):
    """Upgrade connector to a new version."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id
    metrics.add_metric(name="UpgradeConnector", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, UpgradeRequest)
    connector = repository.get_connector(connector_id, tenant_id)
    if not connector:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(connector)) is not None:
        return blocked

    deployed_version = connector.get("deployed_version")
    if not deployed_version:
        raise BadRequestError("No deployed version")

    try:
        connector_type, current_version, _ = extract_version_info(deployed_version)
    except ValueError as e:
        return error_response(500, "INVALID_VERSION_FORMAT", str(e))

    if request.targetVersion:
        target_raw = request.targetVersion
        # Accept both "1.1.0" and "s3#1.1.0" formats
        if "#" in target_raw:
            try:
                target_type, target_version, _ = extract_version_info(target_raw)
                if target_type != connector_type:
                    raise BadRequestError("Target type mismatch")
            except ValueError as e:
                raise BadRequestError(str(e)) from None
        else:
            target_version = target_raw
        version_entry = repository.get_version_from_catalog(connector_type, target_version)
    else:
        version_entry = repository.get_latest_version(connector_type)
        if version_entry:
            target_version = version_entry.version

    if not version_entry:
        raise NotFoundError("Version not found in catalog")
    _require_deployable_version(version_entry, operation="upgrade")

    new_version_string = f"{connector_type}#{target_version}"
    if new_version_string == deployed_version:
        raise BadRequestError(f"Already at {new_version_string}")

    fn_name = connector.get("lambda_function_name")
    if not fn_name:
        return error_response(
            409,
            "CONNECTOR_NOT_PROVISIONED",
            "Connector has no Lambda runtime to upgrade",
        )
    # The settings first: a version that cannot take them is refused before anything
    # (role, code, environment) changes.
    try:
        config = settings_for_version(connector, version_entry)
    except SettingsRefused as refused:
        return error_response(refused.status, refused.code, str(refused), details=refused.details)
    # Re-apply the role's current policy first. The role is written once, at
    # creation, so a grant added since (kms:Decrypt for SSE-KMS objects) reaches an
    # existing Worker only this way. Before the code swap, so a refusal leaves the
    # connector exactly as it was and the upgrade can simply be retried.
    try:
        refresh_connector_role_policy(as_deploying(connector, new_version_string, config))
    except ClientError as e:
        logger.error(
            "Role policy refresh failed; upgrade not started",
            extra={"connector_id": connector_id, "error": str(e)},
        )
        return error_response(500, "ROLE_POLICY_REFRESH_FAILED", f"Failed: {e}")
    try:
        function_fields = deploy_connector_version(
            connector, version_entry, new_version_string, config
        )
    except SettingsRefused as refused:
        return error_response(refused.status, refused.code, str(refused), details=refused.details)
    except (ClientError, WaiterError, RuntimeError) as e:
        logger.error("Lambda update failed", extra={"error": str(e)})
        return error_response(500, "LAMBDA_UPDATE_FAILED", f"Failed: {e}")
    changed = {"config": config} if config != config_of(connector) else {}
    # The declared worker functions the deploy built, kept or removed.
    changed.update(function_fields or {})
    if changed:
        repository.update_connector(tenant_id, connector_id, changed, user_id)

    repository.update_connector_version(
        connector_id, new_version_string, user_id, deployed_version, tenant_id
    )
    repository.increment_deployment_count(connector_type, target_version)

    _publish_event(
        "ConnectorVersionUpgraded",
        tenant_id,
        user_id,
        {
            "connectorId": connector_id,
            "previousVersion": deployed_version,
            "newVersion": new_version_string,
        },
    )

    return json_response(
        UpgradeResponse(
            connectorId=connector_id,
            previousVersion=deployed_version,
            newVersion=new_version_string,
            upgradeInitiatedAt=datetime.now(UTC).isoformat(),
        )
    )


@app.post("/connectors/<connector_id>/rollback")
@tracer.capture_method
def rollback_connector(connector_id: str):
    """Rollback connector to previous version."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id
    metrics.add_metric(name="RollbackConnector", unit=MetricUnit.Count, value=1)

    connector = repository.get_connector(connector_id, tenant_id)
    if not connector:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(connector)) is not None:
        return blocked

    deployed_version = connector.get("deployed_version")
    if not deployed_version:
        raise BadRequestError("No deployed version")

    previous_versions = repository.get_previous_versions(connector_id, tenant_id)
    if not previous_versions:
        raise BadRequestError("No previous versions for rollback")

    rollback_to = previous_versions[0]
    try:
        connector_type, target_version, _ = extract_version_info(rollback_to.version)
    except ValueError as e:
        return error_response(500, "INVALID_VERSION_FORMAT", str(e))

    version_entry = repository.get_version_from_catalog(connector_type, target_version)
    if not version_entry:
        raise NotFoundError(f"Version {rollback_to.version} not in catalog")
    _require_deployable_version(version_entry, operation="rollback")

    fn_name = connector.get("lambda_function_name")
    if not fn_name:
        return error_response(
            409,
            "CONNECTOR_NOT_PROVISIONED",
            "Connector has no Lambda runtime to roll back",
        )
    try:
        config = settings_for_version(connector, version_entry)
    except SettingsRefused as refused:
        return error_response(refused.status, refused.code, str(refused), details=refused.details)
    # The role the version rolled back to needs (a version may drop or add
    # grants), before the code swap, as an upgrade does.
    try:
        refresh_connector_role_policy(as_deploying(connector, rollback_to.version, config))
    except ClientError as e:
        logger.error(
            "Role policy refresh failed; rollback not started",
            extra={"connector_id": connector_id, "error": str(e)},
        )
        return error_response(500, "ROLE_POLICY_REFRESH_FAILED", f"Failed: {e}")
    try:
        function_fields = deploy_connector_version(
            connector, version_entry, rollback_to.version, config
        )
    except SettingsRefused as refused:
        return error_response(refused.status, refused.code, str(refused), details=refused.details)
    except (ClientError, WaiterError, RuntimeError) as e:
        logger.error("Rollback failed", extra={"error": str(e)})
        return error_response(500, "LAMBDA_UPDATE_FAILED", f"Failed: {e}")
    changed = {"config": config} if config != config_of(connector) else {}
    # The declared worker functions the deploy built, kept or removed.
    changed.update(function_fields or {})
    if changed:
        repository.update_connector(tenant_id, connector_id, changed, user_id)

    repository.update_connector_version(
        connector_id, rollback_to.version, user_id, deployed_version, tenant_id
    )
    repository.increment_deployment_count(connector_type, target_version)

    _publish_event(
        "ConnectorVersionRolledBack",
        tenant_id,
        user_id,
        {
            "connectorId": connector_id,
            "previousVersion": deployed_version,
            "newVersion": rollback_to.version,
        },
    )

    return json_response(
        RollbackResponse(
            connectorId=connector_id,
            previousVersion=deployed_version,
            newVersion=rollback_to.version,
            rollbackInitiatedAt=datetime.now(UTC).isoformat(),
        )
    )
