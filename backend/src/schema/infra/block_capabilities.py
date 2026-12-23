"""The capabilities document's inputs, read from block records on every request.

``GET /schemas/capabilities`` serves a document that is a pure function of the tenant's
blocks, both already readable here. So the route builds it per request through this adapter
(:class:`domain.capabilities.SchemaCapabilitiesPort`); nothing is stored, so nothing goes
stale.

Which blocks feed which family is each block's ``applies_to`` setting
(:mod:`domain.applies_to`):

* **Entity types** are the ``scope=entity`` blocks visible to the tenant (its own and the
  system catalog's) that define a type, i.e. whose ``applies_to`` is empty. Each type's keys
  are the capability tuples of its resolvable major **plus** those of every extension block
  (an entity block with a non-empty ``applies_to``) that names the type.
* **Asset fields** come from the asset-scope, asset-plane blocks, filtered by media type when
  the caller names one. Segment-plane blocks are never asset fields: they are spans.
* **Representation fields** come from the representation-scope blocks (the embedded EXIF,
  IPTC, XMP and ID3 facets), filtered by media type and purpose when named. They are a
  separate family because they describe a rendition: an ID3 ``title`` is read-only and would
  otherwise shadow the asset's editable one.

One adapter per request: blocks, configs and versions read for one family are reused by the
next.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.applies_to import applies_to_media_type, is_extension
from domain.block_compiler import resolve_block_major
from domain.capabilities import CapabilityField
from domain.errors import ZeroResolvedFieldsError
from domain.live_version import live_major
from domain.records import Block, BlockConfig, BlockVersion
from domain.vocabulary import BlockStatus, Origin, Plane, Scope
from infra.constants import SYSTEM_TENANT_ID
from infra.record_repository import RecordRepository

logger = Logger(child=True)

_ENTITY_PREFIX = "entity."


def _type_id(namespace: str) -> str:
    """The bare type id the mention grammar and the Entity Service use (``person``)."""
    return namespace[len(_ENTITY_PREFIX) :] if namespace.startswith(_ENTITY_PREFIX) else namespace


class BlockCapabilitiesPort:
    """:class:`domain.capabilities.SchemaCapabilitiesPort` over the block records."""

    def __init__(self, repository: RecordRepository) -> None:
        self._repository = repository
        self._blocks: dict[str, Block] = {}
        self._versions: dict[tuple[str, int], BlockVersion | None] = {}
        self._loaded_for: str | None = None
        self._statuses: dict[str, list[tuple[int, str]]] = {}
        self._configs: dict[str, BlockConfig] = {}

    # -- reads, memoised for the request --------------------------------------------------

    def _load(self, tenant_id: str) -> None:
        """Read every visible block, its config and its version statuses once."""
        if self._loaded_for == tenant_id:
            return
        self._statuses = self._repository.list_block_version_statuses(tenant_id)
        self._configs = self._repository.list_block_configs(tenant_id)
        for block in self._repository.list_blocks(tenant_id):
            self._blocks[block.block_id] = block
        self._loaded_for = tenant_id

    def _applies_to(self, block: Block) -> list[str]:
        config = self._configs.get(block.block_id)
        return list(config.applies_to) if config else []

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

    def _live_blocks(self, tenant_id: str) -> list[Block]:
        self._load(tenant_id)
        return sorted(
            (b for b in self._blocks.values() if b.status is not BlockStatus.ARCHIVED),
            key=lambda b: b.block_id,
        )

    # -- entity types -------------------------------------------------------------------------

    def list_active_entity_types(self, tenant_id: str) -> list[dict[str, Any]]:
        definitions: list[dict[str, Any]] = []
        for block in self._live_blocks(tenant_id):
            if block.scope is not Scope.ENTITY or is_extension(
                block.scope, self._applies_to(block)
            ):
                continue
            major = live_major(self._statuses.get(block.block_id, []))
            version = self._version(tenant_id, block.block_id, major) if major else None
            definitions.append(
                {
                    "schema_id": block.block_id,
                    "name": _type_id(block.namespace),
                    "display_name": block.display_name,
                    "schema_status": str(block.status),
                    "active_majors": [major] if major and version is not None else [],
                    "presentation": block.presentation.event_dict(),
                    "default_key_policy": list(version.key_policy) if version else [],
                    "tenant_id": SYSTEM_TENANT_ID if block.origin is Origin.SYSTEM else tenant_id,
                }
            )
        return definitions

    def resolve_fields(self, schema_id: str, major: int, tenant_id: str) -> list[CapabilityField]:
        """The capability tuples of one entity block major, in member order, plus extensions.

        ``tenant_id`` is the block's owner (``SYSTEM`` for a catalog block); the repository
        falls back to the system partition, so either works for the read. The fields of every
        extension block naming the type follow the type's own, and a name the type already has
        is not repeated.
        """
        block = self._block(tenant_id, schema_id)
        version = self._version(tenant_id, schema_id, major)
        if block is None or version is None:
            raise LookupError(f"{schema_id}@{major} is not readable")
        fields = [self._capability_field(f) for f in resolve_block_major(block, version)]
        seen = {f.name for f in fields}
        type_id = _type_id(block.namespace)
        for extension in self._extensions_of(tenant_id, type_id):
            for field in self._block_fields(tenant_id, extension):
                if field.name not in seen:
                    seen.add(field.name)
                    fields.append(field)
        return fields

    def _extensions_of(self, tenant_id: str, type_id: str) -> list[Block]:
        """The live extension blocks that name ``type_id``, in block-id order."""
        self._load(tenant_id)
        return [
            b
            for b in self._live_blocks(tenant_id)
            if b.scope is Scope.ENTITY and type_id in self._applies_to(b)
        ]

    # -- the asset and representation families -----------------------------------------------

    def resolve_asset_fields(
        self, tenant_id: str, media_type: str | None = None
    ) -> list[CapabilityField]:
        """Every field an asset itself can carry: asset-scope, asset-plane blocks.

        The ``technical.*`` per-file blocks follow, because the source file's values are the
        asset's global view and are indexed on the asset. A name an asset-scope block already
        declares is not repeated.
        """
        fields = {f.name: f for f in self._family_fields(tenant_id, Scope.ASSET, media_type, None)}
        for field in self._family_fields(
            tenant_id, Scope.REPRESENTATION, media_type, None, namespace_prefix="technical."
        ):
            fields.setdefault(field.name, field)
        return [fields[name] for name in sorted(fields)]

    def resolve_representation_fields(
        self, tenant_id: str, media_type: str | None = None, purpose: str | None = None
    ) -> list[CapabilityField]:
        """Every field a rendition can carry: the representation-scope blocks."""
        return self._family_fields(tenant_id, Scope.REPRESENTATION, media_type, purpose)

    def _family_fields(
        self,
        tenant_id: str,
        scope: Scope,
        media_type: str | None,
        purpose: str | None,
        namespace_prefix: str = "",
    ) -> list[CapabilityField]:
        """The fields of ``scope`` blocks that apply to a media type and purpose, once per name.

        Only asset-plane blocks count: segment lanes are spans, not fields of the asset or of
        a rendition. A block that resolves to nothing contributes nothing; any other failure
        is logged and that block skipped, so one broken block does not hide every other field.
        """
        fields: dict[str, CapabilityField] = {}
        for block in self._live_blocks(tenant_id):
            if block.plane is not Plane.ASSET or block.scope is not scope:
                continue
            if namespace_prefix and not block.namespace.startswith(namespace_prefix):
                continue
            if not applies_to_media_type(self._applies_to(block), media_type, purpose):
                continue
            for field in self._block_fields(tenant_id, block):
                fields.setdefault(field.name, field)
        return [fields[name] for name in sorted(fields)]

    def _block_fields(self, tenant_id: str, block: Block) -> list[CapabilityField]:
        """The capability tuples of a block's resolvable major; empty when it has none."""
        major = live_major(self._statuses.get(block.block_id, []))
        if major is None:
            return []
        version = self._version(tenant_id, block.block_id, major)
        if version is None:
            return []
        try:
            resolved = resolve_block_major(block, version)
        except ZeroResolvedFieldsError:
            return []
        except Exception:
            logger.warning(
                "Block did not resolve; its fields are missing from capabilities",
                extra={"tenant_id": tenant_id, "block_id": block.block_id},
                exc_info=True,
            )
            return []
        return [self._capability_field(f) for f in resolved]

    @staticmethod
    def _capability_field(field: Any) -> CapabilityField:
        return CapabilityField(
            name=field.name,
            field_type=field.field_type,
            editable=field.capability.editable,
            searchable=field.capability.searchable,
            filterable=field.capability.filterable,
            sortable=field.capability.sortable,
            match_strategies=tuple(sorted(field.capability.match_strategies)),
        )
