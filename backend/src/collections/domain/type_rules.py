"""A collection type's item rules on add — pure Python, no AWS imports.

Implements :class:`domain.items_service.TypeRules`. Three rules, each answered per reference so
one refused item never fails the call (design: Items, Types; R-I9):

* ``allowedItemKinds``: the reference's kind must be listed (an empty list allows every kind);
* ``allowedMediaTypes``: the asset's media type must be listed. The type is read from the Assets
  batch resolve route, once per distinct asset (an empty list allows every type, and entities
  have no media type);
* ``noDuplicateAssets``: an asset appears once per collection, as the asset itself or as one of
  its segments. Within one request the first reference wins.

Re-adding the very item a collection already holds is not a duplicate: that is the idempotent
``ALREADY_A_MEMBER`` skip the add path reports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from domain import keys
from domain.errors import CollectionNotFoundError, CollectionTypeNotFoundError
from domain.items_service import TypeRuleViolation
from domain.models import Collection, ItemKind, ItemRef
from domain.ports import MediaTypeResolver, TypeLookup

KIND_NOT_ALLOWED = "ITEM_KIND_NOT_ALLOWED"
MEDIA_TYPE_NOT_ALLOWED = "MEDIA_TYPE_NOT_ALLOWED"
ASSET_NOT_RESOLVED = "ASSET_NOT_RESOLVED"
DUPLICATE_ASSET = "DUPLICATE_ASSET"


class CollectionRows(Protocol):
    def get(self, collection_id: str, *, consistent: bool = True) -> Collection | None: ...


class OwnerRefs(Protocol):
    def present_refs_of_owner(self, collection_id: str, ref_key: str) -> list[str]:
        """Ref keys of present items of ``collection_id`` that belong to the same asset as ``ref_key``."""
        ...


def _asset_id(ref: ItemRef) -> str:
    return keys.owning_ref(ref.ref_key).removeprefix("ASSET#")


class CollectionTypeRules:
    """The item rules of the type of whichever collection an add targets."""

    def __init__(
        self,
        *,
        tenant_id: str,
        collections: CollectionRows,
        types: TypeLookup,
        media: MediaTypeResolver,
        owner_refs: OwnerRefs,
    ) -> None:
        self._tenant_id = tenant_id
        self._collections = collections
        self._types = types
        self._media = media
        self._owner_refs = owner_refs

    def check_add(
        self,
        collection_id: str,
        refs: Sequence[ItemRef],
        known_media: Mapping[str, str] | None = None,
    ) -> dict[str, TypeRuleViolation]:
        collection = self._collections.get(collection_id)
        if collection is None:
            raise CollectionNotFoundError()
        collection_type = self._types.get(self._tenant_id, collection.type_id)
        if collection_type is None:
            raise CollectionTypeNotFoundError()

        violations: dict[str, TypeRuleViolation] = {}
        remaining = list(refs)

        if collection_type.allowed_item_kinds:
            allowed = set(collection_type.allowed_item_kinds)
            kept = []
            for ref in remaining:
                if ref.kind in allowed:
                    kept.append(ref)
                else:
                    listed = ", ".join(sorted(k.value for k in allowed))
                    violations[ref.ref_key] = TypeRuleViolation(
                        KIND_NOT_ALLOWED,
                        f"Type {collection_type.type_id!r} accepts only: {listed}",
                    )
            remaining = kept

        if collection_type.allowed_media_types:
            allowed_types = set(collection_type.allowed_media_types)
            assets = [r for r in remaining if r.kind is not ItemKind.ENTITY]
            wanted = list(dict.fromkeys(_asset_id(r) for r in assets))
            # Media types the caller's existence check already read are not asked for again.
            media = dict(known_media or {})
            missing = [asset_id for asset_id in wanted if asset_id not in media]
            if missing:
                media.update(self._media.media_types(self._tenant_id, missing))
            refused = set()
            for ref in assets:
                found = media.get(_asset_id(ref))
                if found is None:
                    violations[ref.ref_key] = TypeRuleViolation(
                        ASSET_NOT_RESOLVED,
                        "The asset's media type could not be read, so it cannot be checked",
                    )
                    refused.add(ref.ref_key)
                elif found not in allowed_types:
                    listed = ", ".join(sorted(allowed_types))
                    violations[ref.ref_key] = TypeRuleViolation(
                        MEDIA_TYPE_NOT_ALLOWED,
                        f"Media type {found!r} is not allowed; the type accepts: {listed}",
                    )
                    refused.add(ref.ref_key)
            remaining = [r for r in remaining if r.ref_key not in refused]

        if collection_type.no_duplicate_assets:
            taken: dict[str, str] = {}
            for ref in remaining:
                if ref.kind is ItemKind.ENTITY:
                    continue
                owner = keys.owning_ref(ref.ref_key)
                first = taken.setdefault(owner, ref.ref_key)
                if first != ref.ref_key:
                    violations[ref.ref_key] = TypeRuleViolation(
                        DUPLICATE_ASSET,
                        "The asset is already in this request; an asset may appear once per collection",
                    )
                    continue
                held = [
                    held_key
                    for held_key in self._owner_refs.present_refs_of_owner(
                        collection_id, ref.ref_key
                    )
                    if held_key != ref.ref_key
                ]
                if held:
                    violations[ref.ref_key] = TypeRuleViolation(
                        DUPLICATE_ASSET,
                        "The asset is already in this collection; the type allows it once",
                    )
        return violations
