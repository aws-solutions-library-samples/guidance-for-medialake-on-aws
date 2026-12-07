"""Installations and installed resources — the tenant's standing state. Pure Python.

Two aggregates replace the per-entry claim (``CLAIM#``) and the per-entry badge
aggregate (``IMPORTEDENTRY#``):

* :class:`Installation` — one per tenant per catalog entry. Which version of the entry is
  installed and which shared resources it consumes. The address of upgrade and
  uninstall, and what the catalog's "installed" badge reads.
* :class:`InstalledResourceRecord` — one per tenant per catalog resource (per private
  instance). The single copy every installation that references the resource shares:
  its runtime id, version, and **consumers** with their declared ranges, which is what
  the resolver (:mod:`domain.resolution`) negotiates upgrades against.

Jobs remain the operations that move these aggregates; neither aggregate is a job.

Keys, on the imports table (``PK = TENANT#{tenant}``)::

    Installation        SK = INSTALL#{plane}:{entry_id}
    InstalledResource   SK = IRES#{kind}:{resource_ref}[#{instance}]

"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from domain.resolution import Consumer, InstalledResource, ResourceScope, ResourceState
from domain.sharing import installation_key
from pydantic import Field, computed_field

from shared_utilities.models import InternalModel

__all__ = [
    "INSTALLATION_SK_PREFIX",
    "INSTALLED_RESOURCE_SK_PREFIX",
    "ConsumerRecord",
    "Installation",
    "InstallationState",
    "InstalledResourceRecord",
    "RenderContext",
    "installation_sk",
    "installed_resource_sk",
]

INSTALLATION_SK_PREFIX = "INSTALL#"
INSTALLED_RESOURCE_SK_PREFIX = "IRES#"


def installation_sk(plane: str, entry_id: str) -> str:
    return f"{INSTALLATION_SK_PREFIX}{installation_key(plane, entry_id)}"


def installed_resource_sk(resource_key: str) -> str:
    return f"{INSTALLED_RESOURCE_SK_PREFIX}{resource_key}"


class InstallationState(StrEnum):
    #: The first install is running.
    INSTALLING = "installing"
    #: At least one resource is consumed, and no operation is running.
    INSTALLED = "installed"
    #: An upgrade is running.
    UPGRADING = "upgrading"
    #: An uninstall is running.
    UNINSTALLING = "uninstalling"
    #: The last install finished without landing every resource.
    PARTIAL = "partial"


class ConsumerRecord(InternalModel):
    """One installation's use of a shared resource, as stored."""

    logical_id: str
    declared_range: str
    pinned_version: str


class RenderContext(InternalModel):
    """The exact inputs the resource's current body was rendered with.

    An upgrade reconstructs the *base* — what actually shipped — by re-rendering the
    installed version with these inputs. Stored on the resource rather than referenced
    through a job because a shared resource may have been created by another
    installation's job, and because jobs expire: an upgrade must not depend on either.
    """

    job_id: str
    logical_id: str
    variables: dict[str, Any] = Field(default_factory=dict)
    declared_variables: list[dict[str, Any]] = Field(default_factory=list)
    plan_bindings: list[dict[str, Any]] = Field(default_factory=list)
    binding_choices: dict[str, Any] = Field(default_factory=dict)
    sibling_runtime_ids: dict[str, str] = Field(default_factory=dict)


class InstalledResourceRecord(InternalModel):
    """The tenant's one copy of a catalog resource."""

    resource_key: str
    kind: str
    resource_ref: str
    instance: str | None = None
    destination: str
    #: The destination partition it lives in (``tenant`` or ``platform``).
    scope: str = ResourceScope.TENANT.value
    #: The authored ``scope`` selector the destination was addressed with, if any.
    destination_scope: str | None = None
    runtime_resource_id: str = ""
    version: str = ""
    state: str = ResourceState.PENDING.value
    #: ``installation_key -> consumer``.
    consumers: dict[str, ConsumerRecord] = Field(default_factory=dict)
    render: RenderContext | None = None
    created_by_job: str = ""
    lease_job_id: str | None = None
    lease_expires_at: str | None = None
    #: Why a ``removed`` marker was removed (a ``domain.lineage`` reason). Decides whether a
    #: reinstall may bring an identity-retaining resource back (see ``resolution``).
    removed_reason: str = ""
    #: Set while an upgrade lease revives a ``removed`` marker, so giving the lease up
    #: puts the marker back instead of declaring a resource live that never landed.
    lease_revive: bool = False
    created_at: str = ""
    updated_at: str = ""
    revision: int = 0

    def to_resolution(self) -> InstalledResource:
        """The view the resolver reasons over."""
        return InstalledResource(
            kind=self.kind,
            resource_ref=self.resource_ref,
            version=self.version,
            state=ResourceState(self.state),
            scope=ResourceScope(self.scope),
            consumers=tuple(
                Consumer(key, c.logical_id, c.declared_range, c.pinned_version)
                for key, c in sorted(self.consumers.items())
            ),
            instance=self.instance,
            lease_job_id=self.lease_job_id,
            removed_reason=self.removed_reason,
        )

    def to_api_response(self) -> dict[str, Any]:
        return {
            "resource_key": self.resource_key,
            "kind": self.kind,
            "resource_ref": self.resource_ref,
            "instance": self.instance,
            "destination": self.destination,
            "scope": self.scope,
            "runtime_resource_id": self.runtime_resource_id,
            "version": self.version,
            "state": self.state,
            "consumers": [
                {"installation": key, **c.model_dump(mode="json")}
                for key, c in sorted(self.consumers.items())
            ],
            "busy": bool(self.lease_job_id),
            "updated_at": self.updated_at,
        }


class Installation(InternalModel):
    """One tenant's installation of one catalog entry."""

    plane: str
    entry_id: str
    owner_tenant_id: str | None = None
    version: str = ""
    state: str = InstallationState.INSTALLING.value
    #: ``logical_id -> resource_key`` for every resource the installed release references.
    resources: dict[str, str] = Field(default_factory=dict)
    #: ``logical_id -> runtime id`` as last known, for display and sibling rebinding.
    runtime_ids: dict[str, str] = Field(default_factory=dict)
    #: ``logical_id -> destination``.
    destinations: dict[str, str] = Field(default_factory=dict)
    variables: dict[str, Any] = Field(default_factory=dict)
    bindings: dict[str, Any] = Field(default_factory=dict)
    #: The self-hosted models the installed release requires, and what the last install
    #: or upgrade did about each (``met``, ``install``, ``upgrade``, ``pending``, ``failed``
    #: …), as the Models Service answered (runtime-models).
    models: list[dict[str, Any]] = Field(default_factory=list)
    last_job_id: str = ""
    #: The job of the last operation that rendered resources (install or upgrade); the
    #: render source for anything this installation created.
    installed_by: str = ""
    #: Installed by the deploy installer (hydration). Uninstall needs ``templates:admin``.
    system_installed: bool = False
    first_installed_at: str = ""
    installed_at: str = ""
    upgraded_from: str = ""
    upgraded_by_job: str = ""
    updated_at: str = ""
    revision: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def key(self) -> str:
        return installation_key(self.plane, self.entry_id)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def installed(self) -> bool:
        return bool(self.runtime_ids)

    def to_badge(self) -> dict[str, Any]:
        """What a catalog row renders: no runtime ids, which a page of 100 rows would
        otherwise multiply by up to 100 each for one badge."""
        full = self.to_api_response()
        full.pop("resources")
        return full

    def to_api_response(self) -> dict[str, Any]:
        """The installation's own view; also what a catalog row's badge renders.

        The badge fields keep the names the catalog has always served (``imported``,
        ``last_job_id``, ``last_version``, ``template_updated_from``) so a catalog row
        renders the same whether it was installed before or after shared installations.
        """
        return {
            "installation": self.key,
            "plane": self.plane,
            "entry_id": self.entry_id,
            "version": self.version,
            "state": self.state,
            "imported": self.installed,
            "installed": self.installed,
            "live_resource_count": len(self.runtime_ids),
            "resources": [
                {
                    "logical_id": logical_id,
                    "resource_key": key,
                    "runtime_resource_id": self.runtime_ids.get(logical_id),
                    "destination": self.destinations.get(logical_id),
                }
                for logical_id, key in sorted(self.resources.items())
            ],
            "destinations": sorted(set(self.destinations.values())),
            "models": [dict(m) for m in self.models],
            "system_installed": self.system_installed,
            "last_job_id": self.last_job_id,
            "last_version": self.version,
            "last_imported_at": self.installed_at,
            "first_imported_at": self.first_installed_at,
            "template_updated_from": self.upgraded_from,
            "template_updated_by_job": self.upgraded_by_job,
            "updated_at": self.updated_at,
        }
