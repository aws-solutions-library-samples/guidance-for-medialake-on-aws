"""Nodes domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar

#: Tenant id carried by events about content that ships with the codebase — the
#: deploy-time catalog seed of nodes and their system presets. There is no
#: request tenant to attribute them to, and ``tenant_id`` is a required envelope
#: field (``shared_utilities.events.REQUIRED_EVENT_FIELDS``): an empty value is
#: dead-lettered by the audit worker. ``SYSTEM`` is the platform-wide name for
#: shipped provenance (``templates.domain.partitions``) and is reserved at tenant
#: creation, so no real tenant can hold it.
SYSTEM_TENANT_ID = "SYSTEM"


@dataclass
class NodeCreated:
    """Published when a new node is created in the catalog."""

    node_id: str = ""
    version: str = ""
    category: str = ""
    tenant_id: str = ""
    #: Whether ``version`` was written by this publish (a release) or merely
    #: re-announced by a seed that found the row already present. Consumers that
    #: react to *releases* (automatic patch adoption) skip re-announcements.
    version_written: bool = True
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodeCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "node",
        "resource_id": "node_id",
    }


@dataclass
class NodeUpdated:
    """Published when node metadata is updated."""

    node_id: str = ""
    version: str = ""
    category: str = ""
    tenant_id: str = ""
    #: Whether ``version`` was written by this publish (a release) or merely
    #: re-announced by a seed that found the row already present. Consumers that
    #: react to *releases* (automatic patch adoption) skip re-announcements.
    version_written: bool = True
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodeUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "node",
        "resource_id": "node_id",
    }


@dataclass
class NodePresetCreated:
    """Published when a node preset is created."""

    preset_id: str = ""
    node_id: str = ""
    origin: str = ""
    name: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodePresetCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "node_preset",
        "resource_id": "preset_id",
        "resource_label": "name",
    }


@dataclass
class NodePresetUpdated:
    """Published when a mutable tenant preset (or preset metadata) is updated."""

    preset_id: str = ""
    node_id: str = ""
    origin: str = ""
    revision: int = 0
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodePresetUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "node_preset",
        "resource_id": "preset_id",
    }


@dataclass
class NodePresetVersionPublished:
    """Published when an immutable system/platform preset version is published."""

    preset_id: str = ""
    node_id: str = ""
    origin: str = ""
    version: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodePresetVersionPublished", init=False)
    activity: ClassVar[dict] = {
        "action": "published",
        "resource_type": "node_preset",
        "resource_id": "preset_id",
    }


@dataclass
class NodePresetDeprecated:
    """Published when a preset is marked deprecated."""

    preset_id: str = ""
    node_id: str = ""
    origin: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodePresetDeprecated", init=False)
    activity: ClassVar[dict] = {
        "action": "deprecated",
        "resource_type": "node_preset",
        "resource_id": "preset_id",
    }


@dataclass
class NodePresetDeleted:
    """Published when a tenant preset is deleted."""

    preset_id: str = ""
    node_id: str = ""
    origin: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodePresetDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "node_preset",
        "resource_id": "preset_id",
    }


@dataclass
class NodeDeleted:
    """Published when a node is deleted from the catalog.

    Carries the deleted versions and force-delete flag for audit.
    """

    node_id: str = ""
    category: str = ""
    force: bool = False
    deleted_versions: list[str] = field(default_factory=list)
    deleted_by: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodeDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "node",
        "resource_id": "node_id",
        "actor_id": "deleted_by",
    }


@dataclass
class BlockCreated:
    """Published when a tenant saves a selection as a block."""

    block_id: str = ""
    origin: str = ""
    name: str = ""
    member_count: int = 0
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="BlockCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "block",
        "resource_id": "block_id",
        "resource_label": "name",
    }


@dataclass
class BlockDeleted:
    """Published when a tenant block is tombstoned."""

    block_id: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="BlockDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "block",
        "resource_id": "block_id",
    }
