"""Templates domain events — pure Python dataclasses (no AWS imports).

Published to the ``media-lake.templates`` EventBridge source via
``shared_utilities.publish_event`` (which serializes the dataclass fields into
the event ``Detail`` and injects the standard envelope — ``event_id``,
``timestamp``, ``tenant_id``, ``correlation_id``, ``performed_by``). Detail keys
are snake_case. ``source``/``detail_type`` are routing fields (not part of the
detail).

Import-lifecycle events (``ImportStarted`` etc.) are added with the import engine.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar

_SOURCE = "media-lake.templates"


@dataclass
class PackagePublished:
    """Published when an external package release is published/seeded."""

    package_id: str = ""
    package_release_version: str = ""
    publication_state: str = "published"
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="PackagePublished", init=False)
    activity: ClassVar[dict] = {
        "action": "published",
        "resource_type": "package",
        "resource_id": "package_id",
    }


@dataclass
class StandaloneResourcePublished:
    """Published when an external standalone resource release is published/seeded."""

    standalone_resource_id: str = ""
    resource_version: str = ""
    kind: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="StandaloneResourcePublished", init=False)
    activity: ClassVar[dict] = {
        "action": "published",
        "resource_type": "standalone_resource",
        "resource_id": "standalone_resource_id",
    }


@dataclass
class TemplatePublished:
    """Published when an internal template version is published."""

    template_id: str = ""
    version: str = ""
    tenant_id: str = ""
    domain: str = ""
    is_breaking: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="TemplatePublished", init=False)
    activity: ClassVar[dict] = {
        "action": "published",
        "resource_type": "template",
        "resource_id": "template_id",
    }


@dataclass
class TenantDataErased:
    """Erasure-completion ack for the tenant cascade delete.

    Published by the templates deprovision worker after it erases a deleted tenant's
    partition of the imports table — installations, installed resources, import jobs,
    lineage and the import-control row. ``domain`` + the count let the audit domain's
    verification confirm this subscriber completed against the contract version.
    """

    tenant_id: str = ""
    domain: str = "templates"
    items_deleted: int = 0
    erasure_contract_version: str = "1"
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }
