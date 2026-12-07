"""Deterministic physical names of one ``lambda-container`` Deployment.

* the function: ``{prefix}-{env}-model-<slug>-<sha256(installationId, sourceKey,
  deploymentId)[:10]>``, at most 64 characters (Lambda's limit);
* its log group: the same name plus ``-logs``, set as the function's
  ``LoggingConfig.LogGroup`` so retention and tags are this driver's, not Lambda's
  default ``/aws/lambda/<name>`` group;
* the alias: always ``live``; consumers invoke ``<function ARN>:live`` only.

A package with a closed ``platform_binding`` (the search intent router) gets the
singleton ``{prefix}-{env}-model-{binding}`` instead, so CDK can grant its consumer that one
alias ARN before it exists.

A published version's ``Description`` is ``"<package version> <content hash>"``: it is
how ``observe`` reads which version the alias serves without a table read, and how a
resumed ``provision`` or ``upgrade`` finds a version it already published.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..base import LAMBDA_NAME_MAX, endpoint_base_name, platform_binding_name

__all__ = [
    "ALIAS",
    "FunctionNames",
    "PhysicalName",
    "content_hash",
    "function_names",
    "version_description",
    "version_of_description",
]

ALIAS = "live"
_HASH_LEN = 12


class PhysicalName:
    """Keys of ``Deployment.physical_names`` this driver writes (camelCase)."""

    FUNCTION = "functionName"
    LOG_GROUP = "logGroupName"


@dataclass(frozen=True)
class FunctionNames:
    function: str
    log_group: str

    def physical_names(self) -> dict[str, str]:
        return {PhysicalName.FUNCTION: self.function, PhysicalName.LOG_GROUP: self.log_group}

    @classmethod
    def from_physical_names(cls, names: Mapping[str, str]) -> FunctionNames:
        return cls(function=names[PhysicalName.FUNCTION], log_group=names[PhysicalName.LOG_GROUP])


def function_names(
    *,
    resource_prefix: str,
    environment: str,
    display_slug: str,
    installation_id: str,
    source_key: str,
    deployment_id: str,
    platform_binding: str | None = None,
) -> FunctionNames:
    if platform_binding is not None:
        # A closed singleton: consumers are granted exactly this name's alias.
        function = platform_binding_name(
            resource_prefix=resource_prefix, environment=environment, binding=platform_binding
        )
        return FunctionNames(function=function, log_group=f"{function}-logs")
    common = {
        "resource_prefix": resource_prefix,
        "environment": environment,
        "display_slug": display_slug,
        "installation_id": installation_id,
        "source_key": source_key,
        "deployment_id": deployment_id,
        "max_length": LAMBDA_NAME_MAX,
    }
    return FunctionNames(
        function=endpoint_base_name(**common),
        log_group=endpoint_base_name(**common, content_hash="logs"),
    )


def content_hash(material: Mapping[str, Any]) -> str:
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:_HASH_LEN]


def version_description(version: str, digest: str) -> str:
    return f"{version} {digest}"


def version_of_description(description: str | None) -> str | None:
    """The package version a published version's description names, if it is ours."""
    if not description:
        return None
    head, sep, tail = description.partition(" ")
    return head if sep and len(tail) == _HASH_LEN else None
