"""Deployment-wide settings the ``lambda-container`` driver needs.

One driver instance serves one location: its region, ``{prefix}-{env}``, the shared
function execution role, the isolated model subnets and security group and the log
retention. In home they come from the deploy worker's environment
(``ModelRuntimeStack._create_deploy_model_worker``).

Pure: no AWS.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

from ...errors import DriverError, ErrorCode
from ..sagemaker_async.settings import (
    RESOURCE_OWNER_VALUE,
    TAG_DEPLOYMENT,
    TAG_LOCATION,
    TAG_RESOURCE_OWNER,
)

__all__ = ["ENV", "LambdaContainerSettings"]

#: CloudWatch Logs accepts only these retention values.
_RETENTION_DAYS = frozenset(
    {1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557,
     2922, 3288, 3653}
)  # fmt: skip
_ROLE_ARN = re.compile(r"^arn:(?P<partition>[a-z-]+):iam::(?P<account>\d{12}):role/.+$")


class ENV:
    """Worker environment variable names (``ModelRuntimeStack``)."""

    EXEC_ROLE_ARN = "MODELCTL_LAMBDA_EXEC_ROLE_ARN"
    SUBNET_IDS = "MODEL_SUBNET_IDS"
    SECURITY_GROUP_ID = "MODEL_SECURITY_GROUP_ID"
    LOG_RETENTION_DAYS = "MODELCTL_LAMBDA_LOG_RETENTION_DAYS"
    RESOURCE_PREFIX = "RESOURCE_PREFIX"
    ENVIRONMENT = "ENVIRONMENT"
    REGION = "AWS_REGION"


@dataclass(frozen=True)
class LambdaContainerSettings:
    resource_prefix: str
    environment: str
    region: str
    execution_role_arn: str
    subnet_ids: tuple[str, ...]
    security_group_ids: tuple[str, ...]
    log_retention_days: int = 30
    location_id: str = "home"

    def __post_init__(self) -> None:
        if not _ROLE_ARN.match(self.execution_role_arn):
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID,
                f"execution role {self.execution_role_arn!r} is not an IAM role ARN",
            )
        if not self.subnet_ids or not self.security_group_ids:
            # A function outside the isolated model subnets is never created.
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID, "the isolated model subnets and SG are required"
            )
        if self.log_retention_days not in _RETENTION_DAYS:
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID,
                f"log retention {self.log_retention_days} is not a CloudWatch Logs value",
            )

    @property
    def account_id(self) -> str:
        match = _ROLE_ARN.match(self.execution_role_arn)
        assert match is not None  # checked in __post_init__
        return match.group("account")

    @property
    def partition(self) -> str:
        match = _ROLE_ARN.match(self.execution_role_arn)
        assert match is not None
        return match.group("partition")

    @property
    def deployment_tag(self) -> str:
        return f"{self.resource_prefix}-{self.environment}"

    def tags(self) -> dict[str, str]:
        """The three ownership tags; the worker's IAM allows no other key."""
        return {
            TAG_DEPLOYMENT: self.deployment_tag,
            TAG_RESOURCE_OWNER: RESOURCE_OWNER_VALUE,
            TAG_LOCATION: self.location_id,
        }

    def function_arn(self, name: str, qualifier: str | None = None) -> str:
        arn = f"arn:{self.partition}:lambda:{self.region}:{self.account_id}:function:{name}"
        return f"{arn}:{qualifier}" if qualifier else arn

    def log_group_arn(self, name: str) -> str:
        return f"arn:{self.partition}:logs:{self.region}:{self.account_id}:log-group:{name}"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> LambdaContainerSettings:
        env = os.environ if environ is None else environ
        required = (
            ENV.EXEC_ROLE_ARN,
            ENV.SUBNET_IDS,
            ENV.SECURITY_GROUP_ID,
            ENV.RESOURCE_PREFIX,
            ENV.ENVIRONMENT,
            ENV.REGION,
        )
        missing = [name for name in required if not env.get(name)]
        if missing:
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID,
                "lambda-container settings missing from the environment: " + ", ".join(missing),
            )
        retention = env.get(ENV.LOG_RETENTION_DAYS) or "30"
        if not retention.isdigit():
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID, f"{ENV.LOG_RETENTION_DAYS}={retention!r}"
            )
        return cls(
            resource_prefix=env[ENV.RESOURCE_PREFIX],
            environment=env[ENV.ENVIRONMENT],
            region=env[ENV.REGION],
            execution_role_arn=env[ENV.EXEC_ROLE_ARN],
            subnet_ids=tuple(s for s in env[ENV.SUBNET_IDS].split(",") if s),
            security_group_ids=(env[ENV.SECURITY_GROUP_ID],),
            log_retention_days=int(retention),
        )
