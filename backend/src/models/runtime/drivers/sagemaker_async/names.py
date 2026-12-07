"""Deterministic physical names of one ``sagemaker-async`` Deployment.

Every name is built by :func:`~models.runtime.drivers.base.endpoint_base_name`, so each
one is ``{prefix}-{env}-model-<slug≤22>-<sha256(installationId, sourceKey, deploymentId)[:10]>``
plus, for everything but the endpoint, a suffix from ``[a-z0-9]``: a content hash for
the SageMaker model (``m…``) and endpoint config (``c…``), and a fixed role word for the
scaling target, policies and alarms. The helper truncates the readable slug first, so
every name is at most 63 characters from ``[a-zA-Z0-9-]`` and lives in the worker's
``{prefix}-{env}-model-*`` IAM and sweeper namespace.

Names are written to the Deployment's ``physicalNames`` before anything is created and
read back from there: nothing parses a name back into an ID or a version.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..base import SAGEMAKER_NAME_MAX, endpoint_base_name

__all__ = [
    "CONTENT_HASH_LEN",
    "SCALABLE_DIMENSION",
    "SERVICE_NAMESPACE",
    "VARIANT_NAME",
    "DeploymentNames",
    "IoPaths",
    "PhysicalName",
    "content_hash",
    "deployment_names",
    "io_paths",
]

#: The single production variant (``SageMakerModel.VARIANT_NAME``).
VARIANT_NAME = "AllTraffic"
SERVICE_NAMESPACE = "sagemaker"
SCALABLE_DIMENSION = "sagemaker:variant:DesiredInstanceCount"
#: Hex characters of a model / endpoint-config content hash.
CONTENT_HASH_LEN = 10

_IO_ID = re.compile(r"^[A-Za-z0-9._-]+$")


class PhysicalName:
    """Keys of ``Deployment.physical_names`` this driver writes (camelCase)."""

    ENDPOINT = "endpointName"  # read by runtime_table for endpoint-index
    MODEL = "modelName"
    ENDPOINT_CONFIG = "endpointConfigName"
    SCALABLE_TARGET = "scalableTargetName"
    BACKLOG_POLICY = "backlogPolicyName"
    WAKE_POLICY = "wakePolicyName"
    IDLE_POLICY = "idlePolicyName"
    WAKE_ALARM = "wakeAlarmName"
    IDLE_ALARM = "idleAlarmName"


def content_hash(kind: str, material: Mapping[str, Any]) -> str:
    """``kind`` + the first :data:`CONTENT_HASH_LEN` hex of SHA-256 over canonical JSON."""
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return kind + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:CONTENT_HASH_LEN]


@dataclass(frozen=True)
class DeploymentNames:
    endpoint: str
    model: str
    endpoint_config: str
    scalable_target: str
    backlog_policy: str
    wake_policy: str
    idle_policy: str
    wake_alarm: str
    idle_alarm: str

    @property
    def resource_id(self) -> str:
        """The Application Auto Scaling resource ID of the endpoint's variant."""
        return f"endpoint/{self.endpoint}/variant/{VARIANT_NAME}"

    @property
    def policies(self) -> tuple[str, str, str]:
        return (self.backlog_policy, self.wake_policy, self.idle_policy)

    @property
    def alarms(self) -> tuple[str, str]:
        return (self.wake_alarm, self.idle_alarm)

    def physical_names(self) -> dict[str, str]:
        return {
            PhysicalName.ENDPOINT: self.endpoint,
            PhysicalName.MODEL: self.model,
            PhysicalName.ENDPOINT_CONFIG: self.endpoint_config,
            PhysicalName.SCALABLE_TARGET: self.scalable_target,
            PhysicalName.BACKLOG_POLICY: self.backlog_policy,
            PhysicalName.WAKE_POLICY: self.wake_policy,
            PhysicalName.IDLE_POLICY: self.idle_policy,
            PhysicalName.WAKE_ALARM: self.wake_alarm,
            PhysicalName.IDLE_ALARM: self.idle_alarm,
        }

    @classmethod
    def from_physical_names(cls, names: Mapping[str, str]) -> DeploymentNames:
        """The names recorded on a Deployment (read, never re-derived)."""
        return cls(
            endpoint=names[PhysicalName.ENDPOINT],
            model=names[PhysicalName.MODEL],
            endpoint_config=names[PhysicalName.ENDPOINT_CONFIG],
            scalable_target=names[PhysicalName.SCALABLE_TARGET],
            backlog_policy=names[PhysicalName.BACKLOG_POLICY],
            wake_policy=names[PhysicalName.WAKE_POLICY],
            idle_policy=names[PhysicalName.IDLE_POLICY],
            wake_alarm=names[PhysicalName.WAKE_ALARM],
            idle_alarm=names[PhysicalName.IDLE_ALARM],
        )


def deployment_names(
    *,
    resource_prefix: str,
    environment: str,
    display_slug: str,
    installation_id: str,
    source_key: str,
    deployment_id: str,
    model_hash: str,
    config_hash: str,
) -> DeploymentNames:
    """Every physical name of one Deployment; ``NamingError`` if one cannot fit."""
    common = {
        "resource_prefix": resource_prefix,
        "environment": environment,
        "display_slug": display_slug,
        "installation_id": installation_id,
        "source_key": source_key,
        "deployment_id": deployment_id,
        "max_length": SAGEMAKER_NAME_MAX,
    }

    def name(suffix: str | None = None) -> str:
        return endpoint_base_name(**common, content_hash=suffix)  # type: ignore[arg-type]

    return DeploymentNames(
        endpoint=name(),
        model=name(model_hash),
        endpoint_config=name(config_hash),
        scalable_target=name("scaling"),
        backlog_policy=name("backlog"),
        wake_policy=name("wake"),
        idle_policy=name("idle"),
        wake_alarm=name("wakealarm"),
        idle_alarm=name("idlealarm"),
    )


@dataclass(frozen=True)
class IoPaths:
    """The async I/O contract of a home Deployment."""

    bucket: str
    input_prefix: str
    output_prefix: str
    failure_prefix: str

    @property
    def s3_output_path(self) -> str:
        return f"s3://{self.bucket}/{self.output_prefix}/"

    @property
    def s3_failure_path(self) -> str:
        return f"s3://{self.bucket}/{self.failure_prefix}/"

    def descriptor(self) -> dict[str, str]:
        return {
            "bucket": self.bucket,
            "inputPrefix": self.input_prefix,
            "outputPrefix": self.output_prefix,
            "failurePrefix": self.failure_prefix,
        }


def io_paths(*, bucket: str, io_root: str, model_id: str) -> IoPaths:
    """``<io_root>/<model_id>/async-{input,output,failure}`` (``SageMakerModel``'s contract).

    The ``<id>`` is the package ``model_id``, exactly as ``SageMakerModel`` and the
    pipeline nodes build it today; an ID outside ``[A-Za-z0-9._-]`` (an HF repository
    with ``/``) is replaced by a SHA-256 prefix rather than silently re-pathed.
    """
    io_id = (
        model_id
        if _IO_ID.match(model_id)
        else "h" + hashlib.sha256(model_id.encode("utf-8")).hexdigest()[:20]
    )
    root = f"{io_root.strip('/')}/{io_id}"
    return IoPaths(
        bucket=bucket,
        input_prefix=f"{root}/async-input",
        output_prefix=f"{root}/async-output",
        failure_prefix=f"{root}/async-failure",
    )
