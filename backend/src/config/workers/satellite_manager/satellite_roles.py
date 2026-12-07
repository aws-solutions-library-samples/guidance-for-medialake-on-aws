"""Permissions boundary and teardown registration for satellite runtime roles.

The satellite region manager creates one IAM role in its own account: the
redrive role (``{prefix}-{env}-satellite-redrive-role``), shared by every
same-account satellite region. IAM lets the manager create that role, or write a
policy onto it, only when the role carries the stack-owned boundary whose ARN
arrives in ``SATELLITE_ROLE_BOUNDARY_ARN`` (the boundary document is
``role_boundary.json`` beside this file; CDK renders it at synth).

A role that carries a CloudFormation-owned boundary pins that policy, so it is
registered for teardown: an unregistered one would block deleting the stack.
Cross-account satellites are unaffected — their roles live in the satellite
account and are capped by that account's own template boundary.

Same-account satellite Lambdas, queues and rules are registered the same way, with
their own region, so the teardown sweeper deletes them where they were created.
"""

from __future__ import annotations

import os
import re
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

BOUNDARY_ENV = "SATELLITE_ROLE_BOUNDARY_ARN"
#: The redrive role serves every tenant's satellites, so it is owned by the platform.
PLATFORM_TENANT = "platform"

_BOUNDARY_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:policy/[\w+=,.@/-]+$")


class SatelliteRoleBoundaryError(RuntimeError):
    """``SATELLITE_ROLE_BOUNDARY_ARN`` is unset or not a managed-policy ARN."""


def boundary_arn() -> str:
    """The boundary every same-account satellite role must carry.

    Raises:
        SatelliteRoleBoundaryError: before any IAM call, when the variable is
            unset or malformed (IAM would refuse the role anyway).
    """
    arn = os.environ.get(BOUNDARY_ENV, "").strip()
    if not _BOUNDARY_ARN.match(arn):
        raise SatelliteRoleBoundaryError(
            f"{BOUNDARY_ENV} must be set to the satellite role boundary policy ARN "
            f"(got {arn!r}); refusing to create or update a satellite role without it"
        )
    return arn


def ensure_boundary(iam: Any, role_name: str, arn: str) -> None:
    """Set the boundary on an existing role. Re-setting the same boundary is a no-op in IAM."""
    iam.put_role_permissions_boundary(RoleName=role_name, PermissionsBoundary=arn)


def register_role(role_name: str, role_arn: str, boundary: str, account_id: str = "") -> None:
    """Record the role for the teardown sweeper. Best-effort: never fails the provision."""
    try:
        from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

        RuntimeResourceRegistry(table_name=os.environ.get("CONFIG_TABLE_NAME", "")).register(
            tenant_id=PLATFORM_TENANT,
            service="config",
            resource_type=ResourceType.IAM_ROLE,
            physical_id=role_name,
            arn=role_arn,
            account_id=account_id,
            permissions_boundary_arn=boundary,
        )
    except Exception as exc:  # noqa: BLE001 — registration is best-effort, as everywhere
        logger.warning(
            "Failed to register satellite role for teardown",
            extra={"role_name": role_name, "error": str(exc)},
        )


def register_resource(
    resource_type: str,
    physical_id: str,
    arn: str,
    region: str,
    account_id: str,
    extra: dict[str, Any] | None = None,
) -> None:
    """Record a same-account satellite resource for the teardown sweeper. Best-effort."""
    try:
        from shared_utilities.runtime_registry import RuntimeResourceRegistry

        RuntimeResourceRegistry(table_name=os.environ.get("CONFIG_TABLE_NAME", "")).register(
            tenant_id=PLATFORM_TENANT,
            service="config",
            resource_type=resource_type,
            physical_id=physical_id,
            arn=arn,
            region=region,
            account_id=account_id,
            extra=extra,
        )
    except Exception as exc:  # noqa: BLE001 — registration is best-effort, as everywhere
        logger.warning(
            "Failed to register satellite resource for teardown",
            extra={"resource_type": resource_type, "physical_id": physical_id, "error": str(exc)},
        )


def deregister_resource(resource_type: str, physical_id: str) -> None:
    """Drop the teardown row of a deleted satellite resource. Best-effort."""
    try:
        from shared_utilities.runtime_registry import RuntimeResourceRegistry

        RuntimeResourceRegistry(table_name=os.environ.get("CONFIG_TABLE_NAME", "")).deregister(
            tenant_id=PLATFORM_TENANT,
            service="config",
            resource_type=resource_type,
            physical_id=physical_id,
        )
    except Exception as exc:  # noqa: BLE001 — deregistration is best-effort
        logger.warning(
            "Failed to deregister satellite resource",
            extra={"resource_type": resource_type, "physical_id": physical_id, "error": str(exc)},
        )
