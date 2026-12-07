"""Nodes domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field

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


@dataclass
class NodeDeprecated:
    """Published when a node is marked as deprecated."""

    node_id: str = ""
    deprecation_message: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodeDeprecated", init=False)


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


@dataclass
class NodePresetDeprecated:
    """Published when a preset is marked deprecated."""

    preset_id: str = ""
    node_id: str = ""
    origin: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodePresetDeprecated", init=False)


@dataclass
class NodePresetDeleted:
    """Published when a tenant preset is deleted."""

    preset_id: str = ""
    node_id: str = ""
    origin: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="NodePresetDeleted", init=False)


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


@dataclass
class BlockDeleted:
    """Published when a tenant block is tombstoned."""

    block_id: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.nodes", init=False)
    detail_type: str = field(default="BlockDeleted", init=False)
