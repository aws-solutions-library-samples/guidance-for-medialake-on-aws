"""What a verified service role is allowed to act as (signed service identity).

The identity proof tells the authorizer WHICH role signed. This module turns that
role into the principal it may act as, from the role's own IAM tags — the one
statement about a role that its owner (CloudFormation, or the platform's
provisioners) writes and a caller cannot:

========================================  ====================================
Role                                      Acts as
========================================  ====================================
``ManagedBy=PipelineProvisioner``         ``pipeline-node`` in tenant
(per-pipeline node role)                  ``TenantId``, pipeline ``PipelineId``
``ManagedBy=PipelineProvisioner``         ``pipeline-trigger`` in tenant
+ ``ResourceType=tenant-trigger-role``    ``TenantId`` (asset reads only)
(the tenant's shared trigger role)
``ManagedBy=PipelineProvisioner``         ``pipeline-node`` and
+ ``ResourceType=live-source-pipeline-``  ``live-source-node`` in tenant
``role`` (a node role whose pipeline      ``TenantId``, pipeline ``PipelineId``
holds a live-source node)
``ManagedBy=medialake-connector-service`` ``connector-worker`` in tenant
(per-connector role)                      ``TenantId``, with its ``ConnectorId``
                                          and ``ConnectorType``
any other role of this deployment         the service ids in
                                          ``medialake:service-ids``
a role in a SATELLITE account a tenant    ``connector-worker`` in that tenant,
onboarded, named like a connector role    by the satellite record (see
                                          :meth:`CallerBindingResolver.resolve_satellite`)
========================================  ====================================

Every role must also carry this deployment's ``media_lake_resource_prefix`` and
``media_lake_env`` tags — several deployments can share one account, and a role
of another deployment acts as nothing here. A role with no binding is refused:
being able to call the API is not an identity.

A pipeline role's ``medialake:service-ids`` tag is ignored even if present — a
tenant-scoped role is only ever its tenant's ``pipeline-node`` (or, for the
trigger role, ``pipeline-trigger``; for a live-source pipeline role, also
``live-source-node``), so nothing a provisioner (or a custom-tag
misconfiguration) writes can lift it to a platform service. A live-source role
that names no ``X-Source-Service`` acts as ``pipeline-node``, as every pipeline
role did before (:attr:`CallerBinding.default_service_id`).

Tags are read with ``iam:ListRoleTags`` and cached per container for
:data:`CACHE_TTL_S` (a refused role for :data:`NEGATIVE_TTL_S`), and shared across
containers through the auth table so a deploy fanning out to many new pipeline
roles does not fan out IAM reads per container.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.config import Config
from botocore.exceptions import ClientError

from identity_proof import VerifiedCaller
from models import InvalidSignatureError

logger = Logger(child=True)

__all__ = [
    "CACHE_TTL_S",
    "CONNECTOR_WORKER_SERVICE_ID",
    "LIVE_SOURCE_NODE_SERVICE_ID",
    "PIPELINE_NODE_SERVICE_ID",
    "PIPELINE_TRIGGER_SERVICE_ID",
    "SERVICE_IDS_TAG",
    "CallerBinding",
    "CallerBindingResolver",
    "binding_from_tags",
]

SERVICE_IDS_TAG = "medialake:service-ids"
TENANT_TAG = "TenantId"
PIPELINE_TAG = "PipelineId"
CONNECTOR_TAG = "ConnectorId"
CONNECTOR_TYPE_TAG = "ConnectorType"
MANAGED_BY_TAG = "ManagedBy"
RESOURCE_TYPE_TAG = "ResourceType"
DEPLOYMENT_PREFIX_TAG = "media_lake_resource_prefix"
DEPLOYMENT_ENV_TAG = "media_lake_env"

PIPELINE_MANAGER = "PipelineProvisioner"
CONNECTOR_MANAGER = "medialake-connector-service"
PIPELINE_NODE_SERVICE_ID = "pipeline-node"
PIPELINE_TRIGGER_SERVICE_ID = "pipeline-trigger"
CONNECTOR_WORKER_SERVICE_ID = "connector-worker"
LIVE_SOURCE_NODE_SERVICE_ID = "live-source-node"
#: ``ResourceType`` the pipeline provisioner writes on a node role whose pipeline
#: holds a node declaring ``service_identity: live-source-node``.
LIVE_SOURCE_ROLE_TYPE = "live-source-pipeline-role"
#: ``ResourceType`` tags the pipeline provisioner writes on trigger roles: the
#: tenant's shared trigger role, and the per-pipeline role it replaced (removed
#: on the pipeline's next deploy).
TRIGGER_ROLE_TYPES = frozenset({"tenant-trigger-role", "trigger-role"})

CACHE_TTL_S = 600
NEGATIVE_TTL_S = 60


@dataclass(frozen=True)
class CallerBinding:
    """The principal a verified role may act as."""

    role_name: str
    service_ids: tuple[str, ...]
    #: Set for tenant-scoped roles (pipeline, connector): the ONLY tenant they act in.
    tenant_id: str | None = None
    pipeline_id: str | None = None
    connector_id: str | None = None
    #: The connector's type (its role's ``ConnectorType`` tag), e.g. ``tams``.
    connector_type: str | None = None
    #: The service id a call that names none acts as, for a role bound to several
    #: (a live-source pipeline role acts as ``pipeline-node`` unless it asks).
    default_service_id: str | None = None

    @property
    def tenant_scoped(self) -> bool:
        return self.tenant_id is not None


class UnboundRoleError(InvalidSignatureError):
    """The signed role exists but is bound to no principal of this deployment."""


def binding_from_tags(
    role_name: str, tags: dict[str, str], *, resource_prefix: str, environment: str
) -> CallerBinding:
    """Pure: the binding ``tags`` grant ``role_name``, or raise :class:`UnboundRoleError`."""
    if (
        not resource_prefix
        or not environment
        or tags.get(DEPLOYMENT_PREFIX_TAG) != resource_prefix
        or tags.get(DEPLOYMENT_ENV_TAG) != environment
    ):
        raise UnboundRoleError(f"role {role_name} does not belong to this deployment")

    manager = tags.get(MANAGED_BY_TAG, "")
    if manager == PIPELINE_MANAGER:
        tenant_id = (tags.get(TENANT_TAG) or "").strip()
        if tags.get(RESOURCE_TYPE_TAG) in TRIGGER_ROLE_TYPES:
            # The trigger reads the asset that fired it to evaluate its conditions —
            # its tenant's pipeline-trigger and nothing else (never pipeline-node).
            if not tenant_id:
                raise UnboundRoleError(f"pipeline trigger role {role_name} carries no tenant")
            return CallerBinding(
                role_name=role_name,
                service_ids=(PIPELINE_TRIGGER_SERVICE_ID,),
                tenant_id=tenant_id,
            )
        pipeline_id = (tags.get(PIPELINE_TAG) or "").strip()
        if not pipeline_id or not tenant_id:
            raise UnboundRoleError(f"pipeline role {role_name} carries no tenant or pipeline")
        if tags.get(RESOURCE_TYPE_TAG) == LIVE_SOURCE_ROLE_TYPE:
            # Its pipeline holds a live-source node: the same role also acts as
            # live-source-node, in the same tenant and pipeline and nowhere else.
            return CallerBinding(
                role_name=role_name,
                service_ids=(PIPELINE_NODE_SERVICE_ID, LIVE_SOURCE_NODE_SERVICE_ID),
                tenant_id=tenant_id,
                pipeline_id=pipeline_id,
                default_service_id=PIPELINE_NODE_SERVICE_ID,
            )
        return CallerBinding(
            role_name=role_name,
            service_ids=(PIPELINE_NODE_SERVICE_ID,),
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
        )
    if manager == CONNECTOR_MANAGER:
        tenant_id = (tags.get(TENANT_TAG) or "").strip()
        if not tenant_id:
            raise UnboundRoleError(f"connector role {role_name} carries no tenant")
        return CallerBinding(
            role_name=role_name,
            service_ids=(CONNECTOR_WORKER_SERVICE_ID,),
            tenant_id=tenant_id,
            connector_id=(tags.get(CONNECTOR_TAG) or "").strip() or None,
            connector_type=(tags.get(CONNECTOR_TYPE_TAG) or "").strip() or None,
        )

    service_ids = tuple(sorted({s for s in (tags.get(SERVICE_IDS_TAG) or "").split() if s}))
    if not service_ids:
        raise UnboundRoleError(f"role {role_name} carries no service identity")
    return CallerBinding(role_name=role_name, service_ids=service_ids)


class CallerBindingResolver:
    """Role tags → :class:`CallerBinding`, cached in memory and in the auth table."""

    _CACHE_PK = "ROLEBINDING#{role}"
    _CACHE_SK = "TAGS"

    def __init__(
        self,
        *,
        iam_client: Any = None,
        auth_table: Any = None,
        resource_prefix: str | None = None,
        environment: str | None = None,
        config_table: Any = None,
        config_table_name: str | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._iam = iam_client
        self._table = auth_table
        self._resource_prefix = (
            resource_prefix
            if resource_prefix is not None
            else os.environ.get("RESOURCE_PREFIX", "")
        )
        self._environment = (
            environment if environment is not None else os.environ.get("ENVIRONMENT", "")
        )
        self._clock = clock
        self._memory: dict[str, tuple[dict[str, str] | None, float]] = {}
        self._satellites: dict[str, tuple[bool, float]] = {}
        self._config_table = config_table
        self._config_table_name = (
            config_table_name
            if config_table_name is not None
            else os.environ.get("CONFIG_TABLE_NAME", "")
        )
        self._lock = threading.Lock()

    def resolve_satellite(self, caller: VerifiedCaller, *, tenant_id: str) -> CallerBinding:
        """A caller in ANOTHER account: a connector Worker a tenant runs in its satellite.

        A cross-account connector (``ConnectorProvisioner.for_satellite``) runs its
        Worker under a role in the customer's satellite account, which this
        deployment cannot read the tags of. The binding comes from the platform's
        own record instead: the claimed tenant must have onboarded that account as
        an ACTIVE satellite (``TENANT#{tenant}`` / ``SATELLITE#…`` in the config
        table), and the role must carry this deployment's connector role name
        (``{prefix}-{env}-connector-…-role``, as the provisioner names it there).
        The result is that tenant's ``connector-worker`` — never another tenant's,
        and never any other service.
        """
        tenant_id = (tenant_id or "").strip()
        if not tenant_id:
            raise UnboundRoleError("a caller from another account must name its tenant")
        stem = f"{self._resource_prefix}-{self._environment}-connector-"
        if not (
            self._resource_prefix
            and self._environment
            and caller.role_name.startswith(stem)
            and caller.role_name.endswith("-role")
        ):
            raise UnboundRoleError(
                f"role {caller.role_name} in account {caller.account_id} is not a connector role"
            )
        if not self._is_active_satellite(tenant_id, caller.account_id):
            raise UnboundRoleError(
                f"account {caller.account_id} is not an active satellite of the tenant"
            )
        return CallerBinding(
            role_name=caller.role_name,
            service_ids=(CONNECTOR_WORKER_SERVICE_ID,),
            tenant_id=tenant_id,
        )

    def _is_active_satellite(self, tenant_id: str, account_id: str) -> bool:
        key = f"{tenant_id}|{account_id}"
        now = self._clock()
        with self._lock:
            hit = self._satellites.get(key)
        if hit is not None and hit[1] > now:
            return hit[0]
        active = False
        table_name = self._config_table_name
        if table_name:
            try:
                table = self._config_table or boto3.resource("dynamodb").Table(table_name)
                self._config_table = table
                kwargs: dict[str, Any] = {
                    "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
                    "ExpressionAttributeValues": {
                        ":pk": f"TENANT#{tenant_id}",
                        ":sk": "SATELLITE#",
                    },
                }
                while True:
                    page = table.query(**kwargs)
                    for item in page.get("Items", []):
                        if (
                            str(item.get("status", "")) == "active"
                            and str(item.get("account_id", "")) == account_id
                        ):
                            active = True
                            break
                    if active or "LastEvaluatedKey" not in page:
                        break
                    kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
            except ClientError as exc:
                logger.error(
                    "could not read the tenant's satellites",
                    extra={"error_code": exc.response.get("Error", {}).get("Code", "")},
                )
                raise InvalidSignatureError("caller identity could not be resolved") from exc
        ttl = CACHE_TTL_S if active else NEGATIVE_TTL_S
        with self._lock:
            if len(self._satellites) > 2048:
                self._satellites.clear()
            self._satellites[key] = (active, now + ttl)
        return active

    def resolve(self, caller: VerifiedCaller) -> CallerBinding:
        tags = self._tags(caller.role_name)
        if tags is None:
            raise UnboundRoleError(f"role {caller.role_name} could not be resolved")
        return binding_from_tags(
            caller.role_name,
            tags,
            resource_prefix=self._resource_prefix,
            environment=self._environment,
        )

    # ------------------------------------------------------------------ #

    def _tags(self, role_name: str) -> dict[str, str] | None:
        now = self._clock()
        with self._lock:
            hit = self._memory.get(role_name)
        if hit is not None and hit[1] > now:
            return hit[0]
        tags = self._from_table(role_name, now)
        if tags is None:
            tags = self._from_iam(role_name)
            if tags is not None:
                self._to_table(role_name, tags, now)
        ttl = CACHE_TTL_S if tags is not None else NEGATIVE_TTL_S
        with self._lock:
            if len(self._memory) > 2048:
                self._memory.clear()
            self._memory[role_name] = (tags, now + ttl)
        return tags

    def _iam_client(self) -> Any:
        if self._iam is None:
            self._iam = boto3.client(
                "iam", config=Config(retries={"max_attempts": 8, "mode": "adaptive"})
            )
        return self._iam

    def _from_iam(self, role_name: str) -> dict[str, str] | None:
        tags: dict[str, str] = {}
        try:
            paginator = self._iam_client().get_paginator("list_role_tags")
            for page in paginator.paginate(RoleName=role_name):
                for tag in page.get("Tags", []):
                    tags[str(tag["Key"])] = str(tag["Value"])
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchEntity", "NoSuchEntityException"):
                logger.warning("signed role does not exist", extra={"role_name": role_name})
                return None
            logger.error(
                "could not read the signed role's tags",
                extra={"role_name": role_name, "error_code": code},
            )
            raise InvalidSignatureError("caller identity could not be resolved") from exc
        return tags

    def _from_table(self, role_name: str, now: float) -> dict[str, str] | None:
        if self._table is None:
            return None
        try:
            item = self._table.get_item(
                Key={"PK": self._CACHE_PK.format(role=role_name), "SK": self._CACHE_SK}
            ).get("Item")
        except ClientError:
            return None
        if not item or float(item.get("expiresAt", 0)) <= now:
            return None
        tags = item.get("tags")
        return {str(k): str(v) for k, v in tags.items()} if isinstance(tags, dict) else None

    def _to_table(self, role_name: str, tags: dict[str, str], now: float) -> None:
        if self._table is None:
            return
        try:
            self._table.put_item(
                Item={
                    "PK": self._CACHE_PK.format(role=role_name),
                    "SK": self._CACHE_SK,
                    "tags": tags,
                    "expiresAt": int(now + CACHE_TTL_S),
                    "ttl": int(now + CACHE_TTL_S + 3600),
                }
            )
        except ClientError:  # a cache write is never worth failing a request over
            logger.warning("role binding cache write failed", extra={"role_name": role_name})
