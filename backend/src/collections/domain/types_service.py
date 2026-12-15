"""Collection types — pure Python, no AWS imports.

Design: ``openwiki/records/specs/collections-redesign/design.md`` (Types). A type is a thin record:
presentation, item rules, one Schema block and action slots. Collections owns it (R-T1).

* The system ``default`` type is created for a tenant on first use with a conditional put, so two
  first requests cannot both win and neither overwrites an edit.
* A system type is immutable.
* A type is deleted only when no collection that still exists uses it; the check is an
  aggregate on the collections index, never a scan, and a failed check refuses the delete.
* A type's block is bound once: the namespace cannot change and the block cannot be added or
  removed while any collection uses the type. The major may only rise, because collections hold
  the major they were written with (``upgrade-type`` moves one forward).
* Permissions (``collection-types:*``) are enforced by the custom authorizer on the route.
"""

from __future__ import annotations

import re
from typing import Any

from domain.defaults import DEFAULT_TYPE_ID, system_default_type
from domain.errors import (
    CollectionTypeImmutableError,
    CollectionTypeInUseError,
    CollectionTypeNotFoundError,
    CollectionValidationError,
    VersionConflictError,
)
from domain.metadata_validation import MetadataValidator
from domain.models import (
    MAX_ALLOWED_MEDIA_TYPES,
    MAX_DESCRIPTION_LENGTH,
    MAX_NAME_LENGTH,
    MAX_TYPE_ID_LENGTH,
    CollectionType,
    ItemKind,
    Page,
    TypeBlockRef,
)
from domain.ports import BlockSchema, TypeStore, TypeUsage
from domain.type_actions import validate_actions

_TYPE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MEDIA_TYPE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_SHORT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_#-]{0,63}$")

#: Fields a PATCH may carry. ``type_id`` and ``is_system`` never change.
UPDATABLE = frozenset(
    {
        "name",
        "description",
        "icon",
        "color",
        "allowed_item_kinds",
        "allowed_media_types",
        "no_duplicate_assets",
        "versioned",
        "block",
        "actions",
    }
)

DEFAULT_PAGE_SIZE = 100


class TypeCatalog:
    """Reads types for one tenant, seeding ``default`` on first use. Implements ``TypeLookup``."""

    def __init__(self, store: TypeStore, tenant_id: str) -> None:
        self._store = store
        self._tenant_id = tenant_id

    def ensure_default(self) -> CollectionType:
        found = self._store.get(DEFAULT_TYPE_ID)
        if found is not None:
            return found
        self._store.seed(system_default_type(self._tenant_id))
        seeded = self._store.get(DEFAULT_TYPE_ID)
        if (
            seeded is None
        ):  # pragma: no cover - the conditional put just succeeded or lost to a writer
            raise CollectionTypeNotFoundError()
        return seeded

    def get(self, tenant_id: str, type_id: str) -> CollectionType | None:
        if tenant_id != self._tenant_id:
            raise ValueError("type lookup for another tenant")
        if type_id == DEFAULT_TYPE_ID:
            return self.ensure_default()
        return self._store.get(type_id)


def _text(value: Any, field: str, *, max_length: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise CollectionValidationError(f"{field} must be a non-empty string", field=field)
    value = value.strip()
    if len(value) > max_length:
        raise CollectionValidationError(
            f"{field} must be at most {max_length} characters", field=field
        )
    return value


def _short(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _SHORT.match(value):
        raise CollectionValidationError(f"{field} must be a short token", field=field)
    return value


def _kinds(value: Any) -> list[ItemKind]:
    if not isinstance(value, list):
        raise CollectionValidationError(
            "allowed_item_kinds must be a list", field="allowedItemKinds"
        )
    try:
        kinds = [ItemKind(v) for v in value]
    except ValueError:
        raise CollectionValidationError(
            f"allowed_item_kinds must be among {[k.value for k in ItemKind]}",
            field="allowedItemKinds",
        ) from None
    return list(dict.fromkeys(kinds))


def _media_types(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_ALLOWED_MEDIA_TYPES:
        raise CollectionValidationError(
            f"allowed_media_types must be a list of at most {MAX_ALLOWED_MEDIA_TYPES}",
            field="allowedMediaTypes",
        )
    cleaned = []
    for entry in value:
        if not isinstance(entry, str) or not _MEDIA_TYPE.match(entry.strip().lower()):
            raise CollectionValidationError(
                "allowed_media_types holds lower-case media types such as audio",
                field="allowedMediaTypes",
            )
        cleaned.append(entry.strip().lower())
    return list(dict.fromkeys(cleaned))


def _block(value: Any) -> TypeBlockRef | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"namespace", "major"}:
        raise CollectionValidationError("block must be {namespace, major}", field="block")
    namespace, major = value.get("namespace"), value.get("major")
    if not isinstance(namespace, str) or not namespace.strip() or len(namespace) > 128:
        raise CollectionValidationError("block.namespace is required", field="block.namespace")
    if not isinstance(major, int) or isinstance(major, bool) or major < 1:
        raise CollectionValidationError(
            "block.major must be a positive integer", field="block.major"
        )
    return TypeBlockRef(namespace=namespace.strip(), major=major)


def _normalize(changes: dict[str, Any]) -> dict[str, Any]:
    """Validated, storable values of the fields in ``changes`` (snake_case keys)."""
    out: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "name":
            out[key] = _text(value, "name", max_length=MAX_NAME_LENGTH)
        elif key == "description":
            out[key] = _text(
                value, "description", max_length=MAX_DESCRIPTION_LENGTH, allow_empty=True
            )
        elif key in ("icon", "color"):
            out[key] = _short(value, key)
        elif key == "allowed_item_kinds":
            out[key] = [k.value for k in _kinds(value)]
        elif key == "allowed_media_types":
            out[key] = _media_types(value)
        elif key in ("no_duplicate_assets", "versioned"):
            if not isinstance(value, bool):
                raise CollectionValidationError(f"{key} must be a boolean", field=key)
            if key == "versioned" and value:
                raise CollectionValidationError(
                    "versioned is not supported yet", error_code="NOT_SUPPORTED", field="versioned"
                )
            out[key] = value
        elif key == "block":
            block = _block(value)
            out[key] = block.model_dump(mode="json") if block else None
        elif key == "actions":
            out[key] = validate_actions(value).model_dump(mode="json", exclude_none=True)
        else:
            raise CollectionValidationError(f"{key} cannot be changed", field=key)
    return out


class TypesService:
    """Type commands and reads for one tenant."""

    def __init__(
        self,
        store: TypeStore,
        *,
        tenant_id: str,
        usage: TypeUsage,
        validator: MetadataValidator,
    ) -> None:
        self._store = store
        self._tenant_id = tenant_id
        self._usage = usage
        self._validator = validator
        self._catalog = TypeCatalog(store, tenant_id)

    # --- reads ---

    def list(
        self, *, limit: int = DEFAULT_PAGE_SIZE, token: str | None = None
    ) -> Page[CollectionType]:
        self._catalog.ensure_default()
        return self._store.list(limit=max(1, min(limit, 200)), token=token)

    def get(self, type_id: str) -> CollectionType:
        found = self._catalog.get(self._tenant_id, type_id)
        if found is None:
            raise CollectionTypeNotFoundError()
        return found

    def schema(
        self, type_id: str, major: int | None = None
    ) -> tuple[CollectionType, BlockSchema | None]:
        """The type and the compiled schema of its block (``major`` defaults to the type's own).

        A type with no block answers ``None``: its collections take no metadata.
        """
        found = self.get(type_id)
        if found.block is None:
            return found, None
        wanted = found.block.major if major is None else major
        if wanted < 1 or wanted > found.block.major:
            raise CollectionValidationError(
                f"major must be between 1 and the type's block major ({found.block.major})",
                field="major",
            )
        return found, self._validator.block_schema(self._tenant_id, found.block.namespace, wanted)

    # --- create ---

    def create(
        self,
        user_id: str,
        *,
        type_id: str,
        name: str,
        description: str = "",
        icon: str | None = None,
        color: str | None = None,
        allowed_item_kinds: Any = None,
        allowed_media_types: Any = None,
        no_duplicate_assets: bool = False,
        versioned: bool = False,
        block: Any = None,
        actions: Any = None,
    ) -> CollectionType:
        if (
            not isinstance(type_id, str)
            or not _TYPE_ID.match(type_id)
            or len(type_id) > MAX_TYPE_ID_LENGTH
        ):
            raise CollectionValidationError(
                f"typeId must be 1 to {MAX_TYPE_ID_LENGTH} letters, digits, '.', '_' or '-'",
                field="typeId",
            )
        if type_id == DEFAULT_TYPE_ID:
            raise CollectionTypeImmutableError(
                "The default type is a system type and exists already"
            )
        fields = _normalize(
            {
                "name": name,
                "description": description,
                "icon": icon,
                "color": color,
                "allowed_item_kinds": allowed_item_kinds or [],
                "allowed_media_types": allowed_media_types or [],
                "no_duplicate_assets": no_duplicate_assets,
                "versioned": versioned,
                "block": block,
                "actions": actions,
            }
        )
        if fields["block"] is not None:
            self._validator.check_block(
                self._tenant_id, fields["block"]["namespace"], fields["block"]["major"]
            )
        collection_type = CollectionType(
            tenant_id=self._tenant_id,
            type_id=type_id,
            created_by=user_id,
            updated_by=user_id,
            **{k: v for k, v in fields.items() if v is not None},
        )
        return self._store.create(collection_type)

    # --- update ---

    def update(
        self, user_id: str, type_id: str, *, expected_version: int, changes: dict[str, Any]
    ) -> CollectionType:
        """Change fields of a user type if it is still at ``expected_version``."""
        unknown = set(changes) - UPDATABLE
        if unknown:
            raise CollectionValidationError(f"{sorted(unknown)} cannot be changed")
        if not changes:
            raise CollectionValidationError("Nothing to change")
        current = self.get(type_id)
        if current.is_system:
            raise CollectionTypeImmutableError()
        if current.version != expected_version:
            raise VersionConflictError("Collection type was modified by another request")
        fields = _normalize(changes)
        if "block" in fields:
            self._check_block_change(current, fields["block"])
        return self._store.update(
            type_id, expected_version=expected_version, changes=fields, updated_by=user_id
        )

    def _check_block_change(self, current: CollectionType, new: dict[str, Any] | None) -> None:
        old = current.block
        if new is None and old is None:
            return
        if new is not None:
            self._validator.check_block(self._tenant_id, new["namespace"], new["major"])
        same_namespace = old is not None and new is not None and old.namespace == new["namespace"]
        if same_namespace and old is not None and new is not None:
            if new["major"] < old.major:
                raise CollectionValidationError(
                    "block.major can only rise; collections move forward with upgrade-type",
                    error_code="TYPE_BLOCK_MAJOR_LOWERED",
                    field="block.major",
                )
            return
        # Binding, replacing or removing a block rewrites what every existing collection means.
        if self._usage.count(self._tenant_id, current.type_id) > 0:
            raise CollectionTypeInUseError(
                "The block of a type that collections use cannot be bound, replaced or removed"
            )

    # --- delete ---

    def delete(self, type_id: str, *, expected_version: int | None = None) -> None:
        current = self.get(type_id)
        if current.is_system:
            raise CollectionTypeImmutableError()
        if self._usage.count(self._tenant_id, type_id) > 0:
            raise CollectionTypeInUseError()
        self._store.delete(type_id, expected_version=expected_version)
