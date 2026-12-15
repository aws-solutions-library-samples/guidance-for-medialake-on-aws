"""Where a copying connector writes the files it copies, and what that target must allow.

A connector type that copies files from another system into a bucket (Box) declares
``copy_target: {connector, prefix}`` in its template: two immutable top-level settings
naming the S3 connector whose bucket receives the bytes and the path under it. The
target connector then registers what lands there like any other object.

Rules, checked when the copying connector is created:

* the target is a live connector of the tenant, of a type in :data:`TARGET_TYPES`, on a
  bucket of this account (no assumed role, no satellite): the copier's own role writes;
* the path is a relative key prefix ending in ``/``, inside the prefix the target
  watches (otherwise nothing would register the copies);
* in a managed bucket (the intake bucket) the path starts ``shared/{tenantId}/``, the
  tenant's shared area;
* two copying connectors may not write overlapping paths of one target.

And while a copying connector exists, its target cannot be deleted. The repository keeps
the copying connectors of a target on the target's ``COPY_TARGETS`` row, so create,
delete and the overlap check serialize on one item.

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .storage_identity import prefixes_overlap

__all__ = [
    "RECORD_CONNECTOR_FIELD",
    "RECORD_PREFIX_FIELD",
    "TARGET_TYPES",
    "CopyTarget",
    "CopyTargetGone",
    "CopyTargetOverlap",
    "CopyTargetRefused",
    "ConnectorTargeted",
    "check_target",
    "find_copy_overlap",
]

#: Connector types a copying connector may write into.
TARGET_TYPES = frozenset({"s3"})

#: Top-level record fields a copying connector keeps its target in (set at create).
RECORD_CONNECTOR_FIELD = "copy_target_connector_id"
RECORD_PREFIX_FIELD = "copy_target_prefix"

_MAX_PREFIX = 512


@dataclass(frozen=True)
class CopyTarget:
    """The two settings a copying type names its target with."""

    connector_parameter: str
    prefix_parameter: str

    def of(self, config: Mapping[str, Any]) -> tuple[str, str]:
        """``(target connector id, path)`` from a connector's settings (``""`` if unset)."""
        connector = config.get(self.connector_parameter)
        prefix = config.get(self.prefix_parameter)
        return (
            connector.strip() if isinstance(connector, str) else "",
            prefix if isinstance(prefix, str) else "",
        )


class CopyTargetRefused(Exception):
    """A copy target the create refuses: ``status`` 400/404, a code, the setting."""

    def __init__(self, status: int, code: str, message: str, field: str) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.field = field
        super().__init__(message)


class CopyTargetOverlap(Exception):
    """Another copying connector already writes an overlapping path of the target."""

    def __init__(self, *, target_id: str, prefix: str, existing_id: str, existing: str) -> None:
        self.target_id = target_id
        self.prefix = prefix
        self.existing_id = existing_id
        self.existing = existing
        super().__init__(
            f"{prefix!r} overlaps {existing!r}, which connector {existing_id} already "
            f"copies into on connector {target_id}"
        )


class CopyTargetGone(Exception):
    """The target was deleted while the copying connector was being created."""


class ConnectorTargeted(Exception):
    """A connector other connectors copy into: it cannot be deleted before them."""

    def __init__(self, connector_id: str, copier_ids: list[str]) -> None:
        self.connector_id = connector_id
        self.copier_ids = sorted(copier_ids)
        super().__init__(
            f"Connector {connector_id} receives copies from {', '.join(self.copier_ids)}; "
            "delete those connectors first"
        )


def _prefix_problem(prefix: str) -> str | None:
    if not prefix:
        return "must not be empty: a copying connector writes under its own path"
    if len(prefix) > _MAX_PREFIX:
        return f"must be at most {_MAX_PREFIX} characters"
    if not prefix.endswith("/"):
        return "must end with '/'"
    if prefix.startswith("/") or "//" in prefix:
        return "must be a relative path without empty parts"
    if any(part in (".", "..") for part in prefix.split("/")):
        return "must not contain '.' or '..' parts"
    return None


def check_target(
    *,
    tenant_id: str,
    target_id: str,
    prefix: str,
    target: Mapping[str, Any] | None,
    field: str,
    prefix_field: str,
) -> None:
    """Refuse a copy target the rules above do not allow (:class:`CopyTargetRefused`).

    ``target`` is the target's record as read for the tenant (``None`` when it does not
    exist or is deleted).
    """
    if not target_id:
        raise CopyTargetRefused(400, "COPY_TARGET_REQUIRED", "Choose a target connector", field)
    if target is None or target.get("status") == "deleted":
        raise CopyTargetRefused(
            404, "COPY_TARGET_NOT_FOUND", f"Connector {target_id} not found", field
        )
    if target.get("connector_type") not in TARGET_TYPES:
        raise CopyTargetRefused(
            400,
            "COPY_TARGET_TYPE",
            f"A copy target must be a connector of type {', '.join(sorted(TARGET_TYPES))}",
            field,
        )
    config = target.get("config") if isinstance(target.get("config"), Mapping) else {}
    if config.get("iamRoleArn") or target.get("satellite_id"):
        raise CopyTargetRefused(
            400,
            "COPY_TARGET_ACCOUNT",
            "A copy target must be a bucket in this account, reached without an assumed role",
            field,
        )
    problem = _prefix_problem(prefix)
    if problem:
        raise CopyTargetRefused(400, "COPY_TARGET_PREFIX", f"The path {problem}", prefix_field)
    watched = str(config.get("prefix") or target.get("prefix") or "")
    if not prefix.startswith(watched):
        raise CopyTargetRefused(
            400,
            "COPY_TARGET_OUTSIDE_SCOPE",
            f"The path must be inside {watched!r}, the prefix the target connector watches",
            prefix_field,
        )
    shared = f"shared/{tenant_id}/"
    if target.get("ownership") == "managed" and not prefix.startswith(shared):
        raise CopyTargetRefused(
            400,
            "COPY_TARGET_OUTSIDE_SCOPE",
            f"In a bucket Media Lake manages the path must start with {shared!r}",
            prefix_field,
        )


def find_copy_overlap(
    *, target_id: str, prefix: str, registered: Mapping[str, str]
) -> CopyTargetOverlap | None:
    """The first copying connector (``id -> path``) whose path overlaps ``prefix``."""
    for existing_id, existing in sorted(registered.items()):
        if prefixes_overlap(prefix, existing):
            return CopyTargetOverlap(
                target_id=target_id, prefix=prefix, existing_id=existing_id, existing=existing
            )
    return None
