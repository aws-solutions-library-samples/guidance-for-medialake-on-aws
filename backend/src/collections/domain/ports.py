"""Interfaces the collection service depends on — pure Python, no AWS imports.

The service is written against these. ``infra/`` supplies the DynamoDB and OpenSearch
implementations, and later tickets supply the ones that are stubbed here (types, purge
schedules, counts).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from domain.models import (
    Collection,
    CollectionType,
    Grant,
    GranteeKind,
    ItemLocation,
    ItemRef,
    ItemWriteResult,
    Owner,
    Page,
)


class CollectionStore(Protocol):
    """The part of ``infra.repositories.CollectionRepository`` the service uses."""

    def get(self, collection_id: str, *, consistent: bool = True) -> Collection | None: ...

    def get_many(self, collection_ids: list[str]) -> dict[str, Collection]: ...

    def list_children(
        self,
        parent_id: str | None,
        *,
        limit: int = 100,
        token: str | None = None,
        include_deleted: bool = False,
    ) -> Page[Collection]: ...

    def create(self, collection: Collection) -> Collection: ...

    def update(
        self,
        collection_id: str,
        *,
        expected_version: int,
        changes: dict[str, Any],
        updated_by: str,
    ) -> Collection: ...

    def move(
        self,
        collection_id: str,
        *,
        expected_version: int,
        parent_id: str | None,
        path: list[str],
        updated_by: str,
        guards: dict[str, int] | None = None,
    ) -> Collection: ...

    def soft_delete(self, collection_id: str, *, deleted_by: str) -> Collection: ...

    def recover(self, collection_id: str, *, recovered_by: str) -> Collection: ...

    def set_grant(self, collection_id: str, grant: Grant, *, updated_by: str) -> None: ...

    def remove_grant(
        self,
        collection_id: str,
        kind: GranteeKind,
        grantee_id: str,
        *,
        updated_by: str,
        reason: str | None = None,
    ) -> bool: ...
    def list_by_owner(
        self, owner: Owner, *, limit: int = 100, token: str | None = None
    ) -> Page[str]: ...

    def change_owner(
        self,
        collection_id: str,
        new_owner: Owner,
        *,
        updated_by: str,
        expected_version: int | None = None,
        expected_owner: Owner | None = None,
        reason: str | None = None,
    ) -> Collection: ...


class TypeLookup(Protocol):
    """Reads a collection type (``domain.types_service.TypeCatalog`` is the real one)."""

    def get(self, tenant_id: str, type_id: str) -> CollectionType | None: ...


class TypeStore(Protocol):
    """The part of ``infra.aux_repositories.TypeRepository`` the type service uses (one tenant)."""

    def get(self, type_id: str) -> CollectionType | None: ...

    def create(self, collection_type: CollectionType) -> CollectionType: ...

    def seed(self, collection_type: CollectionType) -> bool: ...

    def update(
        self, type_id: str, *, expected_version: int, changes: dict[str, Any], updated_by: str
    ) -> CollectionType: ...

    def delete(self, type_id: str, *, expected_version: int | None = None) -> bool: ...

    def list(self, *, limit: int = 100, token: str | None = None) -> Page[CollectionType]: ...


class TypeUsage(Protocol):
    """How many collections use a type, from an aggregate on the collections index."""

    def count(self, tenant_id: str, type_id: str) -> int:
        """Collections that still exist (active, or deleted and not yet purged) with this type.

        Raises when the index cannot answer: a type is never deleted on a guess.
        """
        ...


@dataclass(frozen=True)
class BlockSchema:
    """The newest live major of a Schema block as a validator uses it."""

    namespace: str
    major: int
    #: Identifies the compiled schema; equal hashes are equal schemas.
    content_hash: str
    schema: dict[str, Any]
    #: The full ``MAJOR.MINOR.PATCH`` of the artifact, stored beside the metadata it checked.
    version: str = ""


class BlockSchemaSource(Protocol):
    """Schema's compiled artifact for a collection block (a signed call to the Schema service)."""

    def block_schema(self, tenant_id: str, namespace: str) -> BlockSchema:
        """The compiled schema of the newest live major of ``namespace``.

        Raises ``CollectionValidationError`` (``TYPE_BLOCK_INVALID``) when the block does not
        exist, is not of scope ``collection``, or has no live major, and a 503 error when the
        Schema service cannot answer.
        """
        ...


class MediaTypeResolver(Protocol):
    """Media types of assets, from the Assets batch resolve route."""

    def media_types(self, tenant_id: str, asset_ids: Sequence[str]) -> dict[str, str | None]:
        """Lower-case media type per asset id; ``None`` for an asset that does not resolve.

        Raises when Assets cannot answer: an add is never allowed on a guess.
        """
        ...


#: A referenced asset or entity exists in the caller's tenant.
REF_FOUND = "found"
#: No such asset or entity in the caller's tenant (an id of another tenant answers the same).
REF_NOT_FOUND = "not_found"
#: The owning service could not say. Retryable; nothing is stored on a guess.
REF_UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class RefCheck:
    """What the owning service said about one reference."""

    status: str
    #: Lower-case media type of an asset that was found; ``None`` otherwise.
    media_type: str | None = None


class ReferenceChecker(Protocol):
    """Whether references exist in a tenant, from the Assets and Entities batch routes."""

    def check(self, tenant_id: str, refs: Sequence[ItemRef]) -> dict[str, RefCheck]:
        """One answer per ref key (a segment is checked through its asset). Never raises:
        a service that cannot answer gives ``REF_UNAVAILABLE`` for the refs it owns."""
        ...


@dataclass(frozen=True)
class ListQuery:
    """The filters of ``GET /collections``. ``ids`` restricts to those collections (favorites).

    ``include_deleted`` adds deleted collections and everything under a deleted one to the
    candidates. Who sees them is still the access rule's answer, not the index's.
    """

    parent_id: str | None = None
    root_only: bool = False
    owner_id: str | None = None
    type_id: str | None = None
    search: str | None = None
    ids: tuple[str, ...] | None = None
    sort: str = "-updatedAt"
    include_deleted: bool = False


@dataclass(frozen=True)
class Hit:
    """One candidate from the index. ``sort`` is the resume position after this hit."""

    collection_id: str
    sort: tuple[Any, ...]


class CollectionSearcher(Protocol):
    """Candidate ids from the collections index. Never an authorization decision."""

    def search(
        self,
        tenant_id: str,
        query: ListQuery,
        *,
        size: int,
        after: Sequence[Any] | None = None,
    ) -> list[Hit]:
        """Up to ``size`` hits after the position ``after``, in the order of ``query.sort``."""
        ...


class SubtreeDepth(Protocol):
    """Depth of a moved subtree, read from the collections index."""

    def max_path_length(self, tenant_id: str, collection_id: str) -> int | None:
        """The longest ``path`` among the collection and its descendants, or ``None`` when none is indexed."""
        ...


class CollectionCounter(Protocol):
    """How many collections a tenant holds (for the soft per-tenant quota)."""

    def count(self, tenant_id: str) -> int | None:
        """Collections in the tenant's index, or ``None`` when that cannot be told."""
        ...


class PurgeScheduler(Protocol):
    """One-shot purge schedules. Both calls are idempotent."""

    def schedule(self, tenant_id: str, collection_id: str, run_at: datetime) -> None: ...

    def cancel(self, tenant_id: str, collection_id: str) -> None: ...


@dataclass(frozen=True)
class Counts:
    """Aggregates from the indexes. ``None`` means unavailable, not zero."""

    item_count: int | None = None
    sub_collection_count: int | None = None
    subtree_item_count: int | None = None
    subtree_collection_count: int | None = None
    #: When the aggregate was read; the counts lag the table by about a second.
    as_of: str | None = None


class CountsProvider(Protocol):
    def counts(self, tenant_id: str, collection_ids: Sequence[str]) -> dict[str, Counts]: ...


class FavoriteLookup(Protocol):
    """The caller's favorite collection ids, for the ``favorite`` list filter."""

    def collection_ids(self, tenant_id: str, user_id: str) -> list[str]: ...


class TeamRoles(Protocol):
    """The caller's role in each of their teams, read from the Teams service."""

    def roles(self, tenant_id: str, user_id: str, team_ids: Sequence[str]) -> Mapping[str, str]:
        """Role (``owner``, ``admin``, ``member`` or ``viewer``) for the teams it could resolve.

        A team it could not resolve is absent. The caller treats an absent team as ``member``.
        """
        ...


# --- Cover ---


@dataclass(frozen=True)
class ImageInfo:
    """What the image check found in a candidate upload (read from the bytes, not the request)."""

    content_type: str
    width: int
    height: int
    size_bytes: int
    sha256: str


class AssetChecker(Protocol):
    """Whether an asset exists in the tenant (Assets ``POST /assets/resolve``, signed)."""

    def exists(self, tenant_id: str, asset_id: str) -> bool:
        """``False`` when Assets answers that it does not resolve.

        Raises when Assets cannot answer: an outage is never read as "does not exist".
        """
        ...


class TenantSettings(Protocol):
    """Tenant-level switches Collections obeys."""

    def tenant_wide_grants_allowed(self, tenant_id: str) -> bool:
        """Whether a tenant-wide grant may be made and counts."""
        ...

    def max_collections(self, tenant_id: str) -> int:
        """The soft quota on collections in the tenant (``collections.max_per_tenant``)."""
        ...


class PrincipalDirectory(Protocol):
    """Users and teams a collection can be shared with (the people picker)."""

    def users(self, tenant_id: str) -> tuple[list[dict[str, str]], bool]:
        """``({id, name, email}, truncated)`` for up to 500 users."""
        ...

    def teams(self, tenant_id: str) -> tuple[list[dict[str, str]], bool]:
        """``({id, name}, truncated)`` for up to 500 teams."""
        ...

    def has_user(self, tenant_id: str, user_id: str) -> bool | None:
        """Whether the user belongs to the tenant; ``None`` when the directory cannot say."""
        ...

    def has_team(self, tenant_id: str, team_id: str) -> bool | None:
        """Whether the team belongs to the tenant; ``None`` when the directory cannot say."""
        ...


class CoverImageStore(Protocol):
    """Upload covers in the Display bucket, content-addressed."""

    def inspect(self, data: bytes) -> ImageInfo:
        """Validate the bytes (magic bytes, size, dimensions). Stores nothing. Raises a
        validation error for an image that is not acceptable."""
        ...

    def put(self, tenant_id: str, collection_id: str, data: bytes, info: ImageInfo) -> str:
        """Store ``data`` under ``tenant/<tenant>/collections/<id>/cover/<sha256>`` and return
        the key. Storing the same bytes again writes the same object."""
        ...

    #: How long a URL from :meth:`presign` works, in seconds.
    presign_seconds: int

    def presign(self, key: str) -> str:
        """A short-lived URL that downloads the object."""
        ...


class CoverReclaimer(Protocol):
    """Marks upload cover objects for reclamation (the Display bucket's lifecycle rule deletes
    what is tagged). Best effort; it never raises for a missing object.

    The purge worker uses the same port for the covers of a purged collection.
    """

    def reclaim(self, tenant_id: str, keys: Sequence[str]) -> None: ...


class AutoCoverSource(Protocol):
    """The head of a collection's items, from the items index."""

    def head(self, tenant_id: str, collection_id: str, limit: int) -> list[tuple[str, str]]:
        """Up to ``limit`` ``(order_key, ref_key)`` of present items, in order."""
        ...


class AutoCoverStore(Protocol):
    def get_auto_cover(self, collection_id: str) -> list[str] | None: ...

    def set_auto_cover(self, collection_id: str, refs: list[str]) -> bool: ...


class AutoCoverRefresher(Protocol):
    """Called by the items service after a write that may change the first items."""

    def refresh(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        upserted: Sequence[tuple[str, str]] = (),
        removed: Sequence[str] = (),
    ) -> None:
        """``upserted`` are ``(order_key, ref_key)`` of items now present at that position,
        ``removed`` the ref keys that left. Never raises."""
        ...


class FavoriteStore(Protocol):
    """A user's favorite rows."""

    def add(self, user_id: str, collection_id: str) -> Any: ...

    def remove(self, user_id: str, collection_id: str) -> None: ...

    def list(self, user_id: str, *, limit: int = 100, token: str | None = None) -> Page[Any]: ...


# --- lifecycle consumers ---


class LifecycleItems(Protocol):
    """The item repository, as the lifecycle consumer uses it."""

    def list_by_ref(
        self, ref_key: str, *, exact: bool = False, limit: int = 100, token: str | None = None
    ) -> Page[ItemLocation]: ...

    def purge(self, collection_id: str, ref_key: str) -> ItemWriteResult: ...

    def merge_item(
        self, collection_id: str, from_ref_key: str, to_ref: ItemRef, *, actor: str
    ) -> bool: ...


class LifecycleCollections(Protocol):
    """The collection repository, as the lifecycle consumer uses it. All writes are conditional."""

    def list_by_owner(
        self, owner: Owner, *, limit: int = 100, token: str | None = None
    ) -> Page[str]: ...

    def list_by_grantee(
        self, grantee_id: str, *, limit: int = 100, token: str | None = None
    ) -> Page[str]: ...

    def change_owner(
        self,
        collection_id: str,
        new_owner: Owner,
        *,
        updated_by: str,
        expected_version: int | None = None,
        expected_owner: Owner | None = None,
        reason: str = "transfer",
    ) -> Collection: ...

    def remove_grant(
        self,
        collection_id: str,
        kind: GranteeKind,
        grantee_id: str,
        *,
        updated_by: str,
        reason: str | None = None,
    ) -> bool: ...

    def remove_grantee_row(self, collection_id: str, grantee_id: str) -> None: ...


class CoverFallback(Protocol):
    """Puts a collection's cover back to ``auto`` when the asset it shows is deleted."""

    def asset_removed(self, collection_id: str, asset_id: str, *, actor: str) -> list[str]:
        """The slots that were reset. Idempotent: a replay resets nothing."""
        ...


class FavoriteCleaner(Protocol):
    def delete_all(self, user_id: str) -> int: ...
