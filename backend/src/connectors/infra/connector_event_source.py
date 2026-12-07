"""Toggle a connector's ingest event-source-mapping Enabled state.

Pausing the ESM (Enabled=False) lets messages accumulate on the connector's
ingestion SQS queue; re-enabling drains the backlog.  This is the connector
counterpart of ``pipelines.infra.event_source_toggle``.

Cross-account support
---------------------
A connector's ingest Lambda (and therefore its ESM) may live in:

  Mode A — same account, same region:
      No ``deployment_account_id`` on the item (or it equals the main account).
      Use a main-account Lambda client in the default region.

  Mode B — same account, different region:
      ``deployment_region`` is set, account == main account.
      Use a main-account Lambda client in ``deployment_region``.

  Mode C — cross-account satellite:
      ``deployment_account_id`` != main account.
      AssumeRole into the satellite's ``provisioning_role_arn`` (with
      ``external_id`` from the Config table), then build a Lambda client in
      ``deployment_region``.

The stored ``event_source_mapping_uuid`` is used directly so no
``ListEventSourceMappings`` call is needed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from typing import Any

import boto3
from aws_lambda_powertools import Logger

from infra import satellite_directory
from infra.cross_account_connector import assume_role

logger = Logger(child=True)

_TRANSITIONAL = {"Enabling", "Disabling", "Creating", "Updating"}


class ConnectorToggleStatus(str, Enum):
    UPDATED = "updated"  # Enabled state changed
    NO_OP = "no_op"  # already in desired state
    NOT_FOUND = "not_found"  # no event_source_mapping_uuid on the connector
    PENDING = (
        "pending"  # ESM mid-transition (Enabling/Disabling/Creating/Updating) — caller retries
    )


@dataclass(frozen=True)
class ConnectorToggleResult:
    status: ConnectorToggleStatus
    uuid: str | None = None


# ---------------------------------------------------------------------------
# Default Lambda client resolver
# ---------------------------------------------------------------------------


def lambda_client_for(connector_item: dict[str, Any]) -> Any:
    """Return a boto3 Lambda client appropriate for this connector's deployment.

    Implements Mode A / B / C as described in the module docstring. Also used to push
    a worker's settings (:mod:`infra.worker_config`).
    """
    main_account = os.environ.get("AWS_ACCOUNT_ID", "")
    main_region = os.environ.get("AWS_REGION", "us-east-1")

    deployment_account = connector_item.get("deployment_account_id") or ""
    config = connector_item.get("config") if isinstance(connector_item.get("config"), dict) else {}
    deployment_region = (
        connector_item.get("deployment_region") or config.get("bucketRegion") or main_region
    )

    is_cross_account = bool(deployment_account) and deployment_account != main_account

    if is_cross_account:
        # Mode C — assume the satellite provisioning role, use its Lambda client
        tenant_id = connector_item.get("tenant_id", "")
        sat = satellite_directory.satellite_for_account(tenant_id, deployment_account)
        role_arn = (sat or {}).get("provisioningRoleArn") or ""
        ext_id = (sat or {}).get("externalId") or ""

        if role_arn and ext_id:
            creds = assume_role(
                role_arn=role_arn,
                external_id=ext_id,
                session_name="ml-connector-esm-toggle",
                region=deployment_region,
            )
            return boto3.client("lambda", region_name=deployment_region, **creds)

        logger.warning(
            "Could not resolve satellite credentials; falling back to primary-account client",
            extra={
                "deployment_account": deployment_account,
                "deployment_region": deployment_region,
            },
        )
        # Fall through to primary-account client as a graceful degradation
        return boto3.client("lambda", region_name=deployment_region)

    elif deployment_region != main_region:
        # Mode B — same account, different region
        return boto3.client("lambda", region_name=deployment_region)

    else:
        # Mode A — same account, same region
        return boto3.client("lambda", region_name=main_region)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def set_connector_event_source_enabled(
    connector_item: dict[str, Any],
    *,
    enabled: bool,
    lambda_client_resolver=None,
) -> ConnectorToggleResult:
    """Toggle a connector's ingest ESM Enabled state.

    Args:
        connector_item: DynamoDB item for the connector.  Must carry
            ``event_source_mapping_uuid`` for a non-NOT_FOUND result.
        enabled: Desired Enabled state (True = running, False = paused).
        lambda_client_resolver: Optional callable ``(connector_item) -> client``
            used instead of the default resolver.  Inject a mock in tests.

    Returns:
        ConnectorToggleResult with status and (when found) the ESM UUID.
    """
    uuid = connector_item.get("event_source_mapping_uuid")
    if not uuid:
        return ConnectorToggleResult(ConnectorToggleStatus.NOT_FOUND)

    resolver = lambda_client_resolver if lambda_client_resolver is not None else lambda_client_for
    client = resolver(connector_item)

    mapping = client.get_event_source_mapping(UUID=uuid)
    state = mapping.get("State", "")

    if state in _TRANSITIONAL:
        return ConnectorToggleResult(ConnectorToggleStatus.PENDING, uuid)

    if (state == "Enabled") == enabled:
        return ConnectorToggleResult(ConnectorToggleStatus.NO_OP, uuid)

    client.update_event_source_mapping(UUID=uuid, Enabled=enabled)
    return ConnectorToggleResult(ConnectorToggleStatus.UPDATED, uuid)
