"""The capabilities document's inputs, read from block records on every request.

``GET /schemas/capabilities`` used to serve a stored per-tenant projection that a worker
rebuilt on schema events, with a staleness stamp for the system catalog and an S3 spill for
large documents. Nothing in that chain was needed: the document is a pure function of the
tenant's blocks and profiles, both already readable here. So the route builds it per request
through this adapter (:class:`domain.capabilities.SchemaCapabilitiesPort`).

* **Entity types** are the ``scope=entity`` blocks visible to the tenant (its own and the
  system catalog's), so a type imported from a template package is listed like a seeded one.
  Each type's keys are the capability tuples of its resolvable major.
* **Asset fields** come from compiling each of the tenant's asset profiles with
  :func:`domain.block_compiler.compile_composition` and reading the artifact's
  ``x-medialake-capabilities``, restricted to asset-scope, asset-plane blocks. Segment lanes
  are not asset fields.
* **Representation fields** come from the same compilation, restricted to
  representation-scope blocks (the embedded EXIF/IPTC/XMP/ID3 facets). They are a separate
  family because they describe a rendition: an ID3 ``title`` is read-only and would
  otherwise shadow the asset's editable one.

One adapter per request: blocks and versions read for the entity types are reused when the
same block is mounted on a profile.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.block_compiler import compile_composition, resolve_block_major
from domain.capabilities import CapabilityField
from domain.errors import ZeroResolvedFieldsError
from domain.mount_table import effective_mount_table
from domain.records import Block, BlockVersion
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus
from infra.constants import SYSTEM_TENANT_ID
from infra.record_repository import RecordRepository

logger = Logger(child=True)

_ENTITY_PREFIX = "entity."


def _type_id(namespace: str) -> str:
    """The bare type id the mention grammar and the Entity Service use (``person``)."""
    return namespace[len(_ENTITY_PREFIX) :] if namespace.startswith(_ENTITY_PREFIX) else namespace


def _resolvable_major(majors: list[tuple[int, str]]) -> int | None:
    """Highest ``active`` major, else highest ``deprecated``; the blocks route's rule."""
    for wanted in (str(VersionStatus.ACTIVE), str(VersionStatus.DEPRECATED)):
        candidates = [major for major, status in majors if status == wanted]
        if candidates:
            return max(candidates)
    return None


class BlockCapabilitiesPort:
    """:class:`domain.capabilities.SchemaCapabilitiesPort` over the block records."""

    def __init__(self, repository: RecordRepository) -> None:
        self._repository = repository
        self._blocks: dict[str, Block] = {}
        self._versions: dict[tuple[str, int], BlockVersion | None] = {}

    # -- reads, memoised for the request --------------------------------------------------

    def _block(self, tenant_id: str, block_id: str) -> Block | None:
        if block_id not in self._blocks:
            block = self._repository.get_block(tenant_id, block_id)
            if block is None:
                return None
            self._blocks[block_id] = block
        return self._blocks[block_id]

    def _version(self, tenant_id: str, block_id: str, major: int) -> BlockVersion | None:
        key = (block_id, major)
        if key not in self._versions:
            self._versions[key] = self._repository.get_block_version(tenant_id, block_id, major)
        return self._versions[key]

    # -- entity types -------------------------------------------------------------------------

    def list_active_entity_types(self, tenant_id: str) -> list[dict[str, Any]]:
        statuses = self._repository.list_block_version_statuses(tenant_id)
        definitions: list[dict[str, Any]] = []
        for block in self._repository.list_blocks(tenant_id):
            if block.scope is not Scope.ENTITY or block.status is BlockStatus.ARCHIVED:
                continue
            self._blocks[block.block_id] = block
            major = _resolvable_major(statuses.get(block.block_id, []))
            version = self._version(tenant_id, block.block_id, major) if major else None
            definitions.append(
                {
                    "schema_id": block.block_id,
                    "name": _type_id(block.namespace),
                    "display_name": block.display_name,
                    "schema_status": str(block.status),
                    "active_majors": [major] if major and version is not None else [],
                    "presentation": block.presentation.model_dump(mode="json"),
                    "default_key_policy": list(version.key_policy) if version else [],
                    "tenant_id": SYSTEM_TENANT_ID if block.origin is Origin.SYSTEM else tenant_id,
                }
            )
        return definitions

    def resolve_fields(self, schema_id: str, major: int, tenant_id: str) -> list[CapabilityField]:
        """The capability tuples of one entity block major, in member order.

        ``tenant_id`` is the block's owner (``SYSTEM`` for a catalog block); the repository
        falls back to the system partition, so either works for the read.
        """
        block = self._block(tenant_id, schema_id)
        version = self._version(tenant_id, schema_id, major)
        if block is None or version is None:
            raise LookupError(f"{schema_id}@{major} is not readable")
        return [
            CapabilityField(
                name=field.name,
                field_type=field.field_type,
                editable=field.capability.editable,
                searchable=field.capability.searchable,
                filterable=field.capability.filterable,
                sortable=field.capability.sortable,
                match_strategies=tuple(sorted(field.capability.match_strategies)),
            )
            for field in resolve_block_major(block, version)
        ]

    # -- the asset family ---------------------------------------------------------------------

    def resolve_asset_fields(self, tenant_id: str) -> list[CapabilityField]:
        """Every field an asset itself can carry: asset-scope, asset-plane blocks."""
        return self._profile_fields(tenant_id, Scope.ASSET)

    def resolve_representation_fields(self, tenant_id: str) -> list[CapabilityField]:
        """Every field a rendition can carry: the representation-scope blocks asset profiles mount."""
        return self._profile_fields(tenant_id, Scope.REPRESENTATION)

    def _profile_fields(self, tenant_id: str, block_scope: Scope) -> list[CapabilityField]:
        """The fields of ``block_scope`` blocks the tenant's asset profiles compose, once per name.

        Profiles are compiled one at a time: the question is "which fields can this carry",
        not "what does one instance resolve to", so no profile set is joined. A profile that
        compiles to nothing contributes nothing; any other failure is logged and that profile
        is skipped, so one broken profile does not hide every other field. Segment lanes are
        never included: they are spans, not fields of the asset or of a rendition.
        """
        fields: dict[str, CapabilityField] = {}
        profiles = sorted(
            (p for p in self._repository.list_profiles(tenant_id) if p.scope is Scope.ASSET),
            key=lambda p: p.profile_id,
        )
        for profile in profiles:
            try:
                artifact = self._compile(tenant_id, profile)
            except ZeroResolvedFieldsError:
                continue
            except Exception:
                logger.warning(
                    "Asset profile did not compile; its fields are missing from capabilities",
                    extra={"tenant_id": tenant_id, "profile_id": profile.profile_id},
                    exc_info=True,
                )
                continue
            for entry in (artifact.get("x-medialake-capabilities") or {}).values():
                block = self._blocks.get(str(entry.get("blockId")))
                if (
                    block is None
                    or block.plane is not Plane.ASSET
                    or block.scope is not block_scope
                ):
                    continue
                name = str(entry.get("name") or "")
                if not name or name in fields:
                    continue
                fields[name] = CapabilityField(
                    name=name,
                    field_type=str(entry.get("fieldType") or "string"),
                    editable=bool(entry.get("editable")),
                    searchable=bool(entry.get("searchable")),
                    filterable=bool(entry.get("filterable")),
                    sortable=bool(entry.get("sortable")),
                    match_strategies=tuple(entry.get("matchStrategies") or ()),
                )
        return [fields[name] for name in sorted(fields)]

    def _compile(self, tenant_id: str, profile: Any) -> dict[str, Any]:
        blocks: dict[str, Block] = {}
        versions: dict[str, BlockVersion] = {}
        for mount in profile.mounts:
            block = self._block(tenant_id, mount.block_id)
            version = self._version(tenant_id, mount.block_id, mount.major)
            if block is None or version is None:
                raise LookupError(f"mount {mount.mount_id} pins {mount.block_id}@{mount.major}")
            blocks[mount.block_id] = block
            versions[f"{mount.block_id}@{mount.major}"] = version
        return compile_composition(
            effective_mount_table([profile]),
            blocks=blocks,
            versions=versions,
            composition_id=f"capabilities:{profile.profile_id}",
        )
