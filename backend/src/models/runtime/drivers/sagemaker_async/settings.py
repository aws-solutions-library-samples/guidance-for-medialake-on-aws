"""Deployment-wide settings the ``sagemaker-async`` driver needs.

One driver instance serves one location: its account, region, ``{prefix}-{env}``, the
shared execution role, the isolated model subnets and security group, the shared async
SNS topics and the I/O bucket with its KMS key. In home they come from the deploy
worker's environment (``ModelRuntimeStack._create_deploy_model_worker``); a target agent
builds them from its location record.

Pure: no AWS.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

from ...errors import DriverError, ErrorCode

__all__ = [
    "ENV",
    "RESOURCE_OWNER_VALUE",
    "TAG_DEPLOYMENT",
    "TAG_LOCATION",
    "TAG_RESOURCE_OWNER",
    "SageMakerAsyncSettings",
]

# Ownership tags (infra/constants/_services/model_runtime.py ``ModelRuntime.TAG_*``; the
# backend cannot import infra). The worker's Create*/AddTags IAM requires the first two
# values and allows ONLY these three keys, so no other tag may ever be sent.
TAG_DEPLOYMENT = "medialake:deployment"
TAG_RESOURCE_OWNER = "medialake:resource-owner"
TAG_LOCATION = "medialake:location"
RESOURCE_OWNER_VALUE = "runtime-models"


class ENV:
    """Worker environment variable names (``ModelRuntimeStack``)."""

    EXEC_ROLE_ARN = "MODELCTL_EXEC_ROLE_ARN"
    SUBNET_IDS = "MODEL_SUBNET_IDS"
    SECURITY_GROUP_ID = "MODEL_SECURITY_GROUP_ID"
    SUCCESS_TOPIC_ARN = "MODELCTL_ASYNC_SUCCESS_TOPIC_ARN"
    FAILURE_TOPIC_ARN = "MODELCTL_ASYNC_FAILURE_TOPIC_ARN"
    RESOURCE_PREFIX = "RESOURCE_PREFIX"
    ENVIRONMENT = "ENVIRONMENT"
    REGION = "AWS_REGION"
    #: Not yet set by ``ModelRuntimeStack`` (follow-up pending): the pipeline-data
    #: bucket that holds the ``audio-models/<id>/async-*`` prefixes, and its KMS key
    #: (``AsyncInferenceConfig.OutputConfig.KmsKeyId``).
    IO_BUCKET = "MODELCTL_IO_BUCKET"
    KMS_KEY_ARN = "MODELCTL_KMS_KEY_ARN"


_ROLE_ARN = re.compile(r"^arn:(?P<partition>[a-z-]+):iam::(?P<account>\d{12}):role/.+$")


@dataclass(frozen=True)
class SageMakerAsyncSettings:
    resource_prefix: str
    environment: str
    region: str
    execution_role_arn: str
    subnet_ids: tuple[str, ...]
    security_group_ids: tuple[str, ...]
    success_topic_arn: str
    failure_topic_arn: str
    io_bucket: str
    kms_key_arn: str
    location_id: str = "home"
    #: ``audio-models`` keeps the contract for audio packages.
    io_root: str = "audio-models"
    #: ``SageMakerModel``'s ``max_concurrent_invocations_per_instance``.
    max_concurrent_invocations_per_instance: int = 2

    def __post_init__(self) -> None:
        if not _ROLE_ARN.match(self.execution_role_arn):
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID,
                f"execution role {self.execution_role_arn!r} is not an IAM role ARN",
            )
        if not self.subnet_ids or not self.security_group_ids:
            # A model without the isolated VpcConfig is never created.
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID, "the isolated model subnets and SG are required"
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
        """``medialake:deployment`` = ``{prefix}-{env}``, as the worker's IAM requires."""
        return f"{self.resource_prefix}-{self.environment}"

    def tags(self) -> dict[str, str]:
        return {
            TAG_DEPLOYMENT: self.deployment_tag,
            TAG_RESOURCE_OWNER: RESOURCE_OWNER_VALUE,
            TAG_LOCATION: self.location_id,
        }

    def tag_list(self) -> list[dict[str, str]]:
        return [{"Key": k, "Value": v} for k, v in self.tags().items()]

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> SageMakerAsyncSettings:
        env = os.environ if environ is None else environ
        missing = [
            name
            for name in (
                ENV.EXEC_ROLE_ARN,
                ENV.SUBNET_IDS,
                ENV.SECURITY_GROUP_ID,
                ENV.SUCCESS_TOPIC_ARN,
                ENV.FAILURE_TOPIC_ARN,
                ENV.RESOURCE_PREFIX,
                ENV.ENVIRONMENT,
                ENV.REGION,
                ENV.IO_BUCKET,
                ENV.KMS_KEY_ARN,
            )
            if not env.get(name)
        ]
        if missing:
            raise DriverError(
                ErrorCode.DRIVER_CONFIG_INVALID,
                "sagemaker-async settings missing from the environment: " + ", ".join(missing),
            )
        return cls(
            resource_prefix=env[ENV.RESOURCE_PREFIX],
            environment=env[ENV.ENVIRONMENT],
            region=env[ENV.REGION],
            execution_role_arn=env[ENV.EXEC_ROLE_ARN],
            subnet_ids=tuple(s for s in env[ENV.SUBNET_IDS].split(",") if s),
            security_group_ids=(env[ENV.SECURITY_GROUP_ID],),
            success_topic_arn=env[ENV.SUCCESS_TOPIC_ARN],
            failure_topic_arn=env[ENV.FAILURE_TOPIC_ARN],
            io_bucket=env[ENV.IO_BUCKET],
            kms_key_arn=env[ENV.KMS_KEY_ARN],
        )
